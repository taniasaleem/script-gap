"""Send every item to every model in config.toml and store raw responses.

    python -m scriptgap.run --run-id 2026-11-22 [--only claude] [--workers 4]

Output: results/runs/<run_id>.jsonl, one row per (item, model, sample), each
with the exact prompt sent; and results/runs/<run_id>.manifest.json, which
records the git commit, the sha256 of the items, rubric, analysis plan and
config, and whether each matched its version at the `prereg` tag.

The runner refuses to call any model unless data/items.jsonl is byte-identical
to its version at the `prereg` tag (README: the dataset is frozen before any
model call). --allow-unfrozen overrides this for testing, and the manifest
records that it was used.

Re-running the same command resumes: rows already stored without an error are
skipped, and failed rows are retried. A run whose items changed since it
started cannot be resumed; start a new run id instead.
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone

from .common import CONFIG, DATA, ROOT, RUNS_DIR, append_jsonl, load_config, read_jsonl
from .provenance import PREREG_TAG, environment, freeze_status, sha256_text
from .providers import PROVIDERS
from .validate import validate

ITEMS_KEY = "data/items.jsonl"


def frozen_files() -> dict:
    """The files the pre-registration freezes, by their path in the repo."""
    return {ITEMS_KEY: DATA,
            "RUBRIC.md": ROOT / "RUBRIC.md",
            "ANALYSIS_PLAN.md": ROOT / "ANALYSIS_PLAN.md",
            "config.toml": CONFIG}


def freeze_problem(status: dict) -> str | None:
    """Why this dataset is not frozen, or None if it is."""
    if not status["prereg_commit"]:
        return (f"there is no `{PREREG_TAG}` tag yet. Finish the dataset, then tag the commit "
                f"that freezes it (ITEM_WRITING.md §7) before calling any model")
    if status["files"][ITEMS_KEY]["matches_prereg"] is not True:
        return (f"data/items.jsonl differs from its version at the `{PREREG_TAG}` tag, so these "
                "would not be the pre-registered items")
    return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-id", required=True, help="e.g. the run date, 2026-11-22")
    ap.add_argument("--only", help="run a single model by its config name")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--limit", type=int, help="first N items only (smoke test)")
    ap.add_argument("--allow-unfrozen", action="store_true",
                    help=f"call models even if the items are not frozen under `{PREREG_TAG}` "
                         "(for testing only; recorded in the manifest)")
    args = ap.parse_args(argv)

    cfg = load_config()
    items = read_jsonl(DATA)
    if not items:
        print(f"{DATA} has no items; nothing to run.")
        return 1
    errors, _ = validate(items)
    if errors:
        print("Dataset has errors; run `python -m scriptgap.validate` first.")
        return 1
    status = freeze_status(frozen_files())
    problem = freeze_problem(status)
    if problem and not args.allow_unfrozen:
        print(f"Not calling any model: {problem}. (--allow-unfrozen overrides this for testing.)")
        return 1
    if problem:
        print(f"warning: {problem}. Continuing because of --allow-unfrozen; "
              "the manifest records this.")
    for rel, f in status["files"].items():
        if rel != ITEMS_KEY and f["matches_prereg"] is False:
            print(f"note: {rel} differs from `{PREREG_TAG}`; "
                  "record the change under Deviations in ANALYSIS_PLAN.md")
    if args.limit:
        items = items[: args.limit]

    models = cfg["models"]
    if args.only:
        models = [m for m in models if m["name"] == args.only]
        if not models:
            raise SystemExit(f"no model named {args.only!r} in config.toml")
    for m in models:
        if "FILL_ME" in m["model"]:
            raise SystemExit(f"Set the model ID for {m['name']!r} in config.toml first")
        if m["provider"] not in PROVIDERS:
            raise SystemExit(f"unknown provider {m['provider']!r}")

    samples = int(cfg.get("samples", 1))
    out = RUNS_DIR / f"{args.run_id}.jsonl"
    manifest_path = RUNS_DIR / f"{args.run_id}.manifest.json"
    invocation = {
        "started_at": datetime.now(timezone.utc).isoformat(),
        "argv": list(argv) if argv is not None else sys.argv[1:],
        "allow_unfrozen": args.allow_unfrozen,
        "frozen": problem is None,
        "models": [m["name"] for m in models],
        "limit": args.limit,
        **status,
    }
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        first = manifest["invocations"][0]["files"][ITEMS_KEY]["sha256"]
        if first != status["files"][ITEMS_KEY]["sha256"]:
            print(f"data/items.jsonl has changed since run {args.run_id!r} started, so resuming "
                  "would mix two datasets. Use a new --run-id.")
            return 1
        manifest["invocations"].append(invocation)
    else:
        manifest = {"run_id": args.run_id, "samples": samples, "config_models": cfg["models"],
                    "environment": environment(), "invocations": [invocation]}
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                             encoding="utf-8")
    done = {(r["item_id"], r["model"], r["sample"])
            for r in read_jsonl(out) if not r.get("error")}

    jobs = [(it, m, s) for m in models for it in items for s in range(samples)
            if (it["item_id"], m["name"], s) not in done]
    print(f"{len(jobs)} calls to make ({len(done)} already stored) -> {out}")

    lock = threading.Lock()

    def work(item: dict, model: dict, sample: int) -> str:
        row = {
            "run_id": args.run_id,
            "model": model["name"],
            "provider": model["provider"],
            "model_requested": model["model"],
            "item_id": item["item_id"],
            "parallel_group": item["parallel_group"],
            "task_type": item["task_type"],
            "script": item["script"],
            "sample": sample,
            "prompt": item["prompt"],
            "prompt_sha256": sha256_text(item["prompt"]),
        }
        try:
            row.update(PROVIDERS[model["provider"]](model, item["prompt"]))
        except Exception as e:  # stored, then retried on the next invocation
            row["error"] = f"{type(e).__name__}: {e}"
        row["timestamp"] = datetime.now(timezone.utc).isoformat()
        with lock:
            append_jsonl(out, row)
        return row.get("error") or "ok"

    failures = 0
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = [pool.submit(work, *j) for j in jobs]
        for n, f in enumerate(as_completed(futures), 1):
            status = f.result()
            if status != "ok":
                failures += 1
                print(f"  [{n}/{len(jobs)}] {status}")
            elif n % 20 == 0 or n == len(jobs):
                print(f"  [{n}/{len(jobs)}]")
    print(f"done; {failures} failures" + (" (re-run the same command to retry)" if failures else ""))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
