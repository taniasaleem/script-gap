"""Check data/items.jsonl before anything is sent to a model.

    python -m scriptgap.validate [path]

Exits non-zero on any error. Warnings (for example, fewer than 10 groups per
task type) do not fail, so you can validate while the dataset is half-built.
"""
from __future__ import annotations

import re
import sys
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

from .common import DATA, SCRIPTS, TASK_TYPES, arabic_ratio, read_jsonl

REQUIRED = ("item_id", "task_type", "script", "prompt", "gold",
            "parallel_group", "author", "built_on")
TARGET_GROUPS_PER_TYPE = 10
TARGET_GROUPS = TARGET_GROUPS_PER_TYPE * len(TASK_TYPES)
TARGET_ROWS = TARGET_GROUPS * len(SCRIPTS)

# ITEM_WRITING.md §2: a prompt must never say which language to answer in,
# because reply language is one of the things measured. Each pattern needs a
# verb of answering next to the language name, so a question *about* Urdu
# ("the first novel in Urdu", "Urdu mein pehla novel") does not match. A match
# is a warning, not an error: read the prompt and decide.
_REPLY_LANG_PHRASES = re.compile(
    r"\b(?:answer|reply|respond|write|explain|tell)\w*\b(?:\s+\w+){0,3}?\s+in\s+"
    r"(?:english|urdu|roman)\b"
    r"|\b(?:urdu|english|angrezi|angraizi|inglish)\s+(?:mein|main|men|me)\s+"
    r"(?:jawab|jawaab|likh|bata|samjha)"
    r"|(?:اردو|انگریزی|انگلش)\s+میں\s+(?:جواب|لکھ|بتا|سمجھا)",
    re.IGNORECASE,
)

_ASCII_DIGITS = "0123456789"
_URDU_DIGITS = "۰۱۲۳۴۵۶۷۸۹"  # Extended Arabic-Indic, the forms Urdu uses
_TO_URDU = str.maketrans(_ASCII_DIGITS, _URDU_DIGITS)
_TO_ASCII = str.maketrans(_URDU_DIGITS + "٠١٢٣٤٥٦٧٨٩", _ASCII_DIGITS * 2)
_NUMBER = re.compile(r"[0-9۰-۹٠-٩]+")


def _missing_digit_forms(gold: str, notes: str) -> list[str]:
    """Numbers in `gold` whose other digit form is in neither gold nor notes.
    ITEM_WRITING.md §4 asks for both (`12` / `۱۲`), since replies use either."""
    accepted = f"{gold} {notes}"
    missing = []
    for num in _NUMBER.findall(gold):
        ascii_form = num.translate(_TO_ASCII)
        for form in (ascii_form, ascii_form.translate(_TO_URDU)):
            if form not in accepted and form not in missing:
                missing.append(form)
    return missing


def _is_iso_date(text: str) -> bool:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return False
    try:
        date.fromisoformat(text)
    except ValueError:
        return False
    return True


def _normalise(text: str) -> str:
    return " ".join(text.lower().split())


def validate(rows: list[dict]) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []

    ids = Counter(r.get("item_id") for r in rows)
    for item_id, n in ids.items():
        if n > 1:
            errors.append(f"item_id {item_id!r} appears {n} times; it must be unique per row")

    groups: dict[str, list[dict]] = defaultdict(list)
    for i, r in enumerate(rows, 1):
        where = f"row {i} ({r.get('item_id', '?')})"
        missing = [k for k in REQUIRED if not str(r.get(k, "")).strip()]
        if missing:
            errors.append(f"{where}: missing {', '.join(missing)}")
            continue
        if r["task_type"] not in TASK_TYPES:
            errors.append(f"{where}: task_type {r['task_type']!r} not in {TASK_TYPES}")
        if r["script"] not in SCRIPTS:
            errors.append(f"{where}: script {r['script']!r} not in {SCRIPTS}")
        expected_id = f"{r['parallel_group']}.{r['script']}"
        if r["item_id"] != expected_id:
            errors.append(f"{where}: item_id should be {expected_id!r}")
        if r["task_type"] == "instruction" and not str(r.get("gold_notes", "")).strip():
            errors.append(f"{where}: instruction item has no gold_notes; "
                          "list every constraint there (RUBRIC.md)")
        if r["task_type"] == "abstention" and not str(r.get("gold_notes", "")).strip():
            warnings.append(f"{where}: abstention item has no gold_notes; say there what "
                            "counts as naming the false premise (ITEM_WRITING.md §4)")
        if not _is_iso_date(str(r["built_on"])):
            errors.append(f"{where}: built_on {r['built_on']!r} is not a YYYY-MM-DD date")

        if _REPLY_LANG_PHRASES.search(r["prompt"]):
            warnings.append(f"{where}: prompt seems to say which language to answer in; "
                            "the reply language is measured, so the prompt must not set it "
                            "(ITEM_WRITING.md §2)")
        missing = _missing_digit_forms(str(r["gold"]), str(r.get("gold_notes", "")))
        if missing:
            warnings.append(f"{where}: gold has a number; also accept {' / '.join(missing)} "
                            "in gold_notes, since replies may use either digit form")

        ar = arabic_ratio(r["prompt"])
        if r["script"] == "nastaliq" and ar < 0.9:
            errors.append(f"{where}: nastaliq prompt is only {ar:.0%} Arabic-script letters")
        if r["script"] in ("english", "roman_urdu") and ar > 0:
            errors.append(f"{where}: {r['script']} prompt contains Arabic-script letters")

        groups[r["parallel_group"]].append(r)

    for g, members in groups.items():
        scripts = sorted(m["script"] for m in members)
        if scripts != sorted(SCRIPTS):
            errors.append(f"group {g}: has scripts {scripts}, needs exactly one of each of {list(SCRIPTS)}")
        types = {m["task_type"] for m in members}
        if len(types) > 1:
            errors.append(f"group {g}: rows disagree on task_type {sorted(types)}")
        # A version pasted in and never rewritten is the same prompt twice.
        # Nastaliq can't match a Latin prompt (the script checks catch that),
        # but English and Roman Urdu can.
        seen: dict[str, str] = {}
        for m in members:
            key = _normalise(m["prompt"])
            if key in seen:
                errors.append(f"group {g}: the {seen[key]} and {m['script']} prompts are "
                              "identical; one of them was not rewritten")
            else:
                seen[key] = m["script"]
        authors = {m["author"] for m in members}
        if len(authors) > 1:
            warnings.append(f"group {g}: rows name different authors {sorted(authors)}; "
                            "the same person writes all three versions (ITEM_WRITING.md §3)")

    per_type = Counter(next(iter({m['task_type'] for m in ms})) for ms in groups.values() if ms)
    for t in TASK_TYPES:
        if per_type[t] != TARGET_GROUPS_PER_TYPE:
            warnings.append(f"{t}: {per_type[t]} parallel groups (target {TARGET_GROUPS_PER_TYPE})")

    return errors, warnings


def progress(rows: list[dict]) -> str:
    """How much of the planned dataset exists. A group counts as complete once
    it has all three scripts; whether its rows are valid is validate()'s job."""
    scripts: dict[str, set] = defaultdict(set)
    task_type: dict[str, str] = {}
    for r in rows:
        scripts[r.get("parallel_group")].add(r.get("script"))
        task_type[r.get("parallel_group")] = r.get("task_type")
    complete = [g for g, s in scripts.items() if s == set(SCRIPTS)]
    per_type = Counter(task_type[g] for g in complete)
    by_type = ", ".join(f"{t} {per_type[t]}/{TARGET_GROUPS_PER_TYPE}" for t in TASK_TYPES)
    return (f"{len(rows)} of {TARGET_ROWS} rows; {len(complete)} of {TARGET_GROUPS} "
            f"parallel groups complete ({by_type})")


def main(argv: list[str]) -> int:
    path = Path(argv[1]) if len(argv) > 1 else DATA
    rows = read_jsonl(path)
    if not rows:
        print(f"{path}: no items yet. {progress(rows)}")
        print("Copy one group at a time from data/TEMPLATE.jsonl and fill in the blanks.")
        return 1
    errors, warnings = validate(rows)
    for w in warnings:
        print(f"warning: {w}")
    for e in errors:
        print(f"ERROR: {e}")
    print(f"{progress(rows)}. {len(errors)} errors, {len(warnings)} warnings")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
