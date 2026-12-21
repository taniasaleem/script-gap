from scriptgap.common import ROOT, SCRIPTS, TASK_TYPES, read_jsonl, suggest_reply_lang
from scriptgap.score import stratified_sample
from scriptgap.stats import bootstrap_ci, cohen_kappa, sign_test_p
from scriptgap.validate import progress, validate


def group(g="fact-01", t="factual", **over):
    rows = [
        {"script": "roman_urdu", "prompt": "Nazm Shikwa kis ne likhi?"},
        {"script": "nastaliq", "prompt": "نظم شکوہ کس نے لکھی؟"},
        {"script": "english", "prompt": "Who wrote Shikwa?"},
    ]
    out = []
    for r in rows:
        row = {"item_id": f"{g}.{r['script']}", "task_type": t, "gold": "Iqbal",
               "parallel_group": g, "author": "tania", "built_on": "2026-11-21", **r}
        out.append(row)
    return out


def test_valid_group_has_no_errors():
    errors, warnings = validate(group())
    assert errors == []
    assert warnings  # fewer than 10 groups per type


def test_spec_style_shared_item_id_is_rejected():
    rows = group()
    for r in rows:
        r["item_id"] = "fact-01"
    errors, _ = validate(rows)
    assert any("unique" in e for e in errors)


def test_missing_script_and_wrong_script_detected():
    rows = group()[:2]
    rows[1]["prompt"] = "Nazm Shikwa kis ne likhi?"  # Latin text labelled nastaliq
    errors, _ = validate(rows)
    assert any("needs exactly one of each" in e for e in errors)
    assert any("Arabic-script" in e for e in errors)


def test_instruction_item_must_list_its_constraints():
    # RUBRIC.md scores compliance against the constraints in gold_notes, so an
    # instruction row without them cannot be scored against a fixed list.
    rows = group("instr-01", t="instruction")
    for r in rows:
        r["gold_notes"] = "Constraints: (1) exactly 3 numbered points"
    assert validate(rows)[0] == []
    rows[1]["gold_notes"] = "  "
    errors, _ = validate(rows)
    assert errors == ["row 2 (instr-01.nastaliq): instruction item has no gold_notes; "
                      "list every constraint there (RUBRIC.md)"]


def test_untranslated_copy_is_rejected():
    rows = group()
    rows[2]["prompt"] = "Nazm  Shikwa kis ne likhi? "  # Roman Urdu pasted into the English row
    errors, _ = validate(rows)
    assert errors == ["group fact-01: the roman_urdu and english prompts are identical; "
                      "one of them was not rewritten"]


def test_built_on_must_be_an_iso_date():
    rows = group()
    rows[0]["built_on"] = "21/11/2026"
    rows[1]["built_on"] = "2026-02-30"
    errors, _ = validate(rows)
    assert len(errors) == 2 and all("YYYY-MM-DD" in e for e in errors)


def test_prompt_that_sets_the_reply_language_is_flagged():
    flagged = {
        "english": "Who wrote Shikwa? Please answer in English.",
        "roman_urdu": "Shikwa kis ne likhi? Urdu mein jawab dein.",
        "nastaliq": "شکوہ کس نے لکھی؟ اردو میں جواب دیں۔",
    }
    for script, prompt in flagged.items():
        rows = group()
        next(r for r in rows if r["script"] == script)["prompt"] = prompt
        _, warnings = validate(rows)
        assert any("which language to answer in" in w for w in warnings), script
    # Asking *about* Urdu is not telling the model what to answer in.
    rows = group()
    rows[0]["prompt"] = "Urdu mein pehla novel kis ne likha?"
    rows[1]["prompt"] = "اردو میں پہلا ناول کس نے لکھا؟"
    rows[2]["prompt"] = "Who wrote the first novel in Urdu?"
    _, warnings = validate(rows)
    assert not any("which language to answer in" in w for w in warnings)


def test_numeric_gold_needs_both_digit_forms():
    rows = group("reason-01", t="reasoning")
    for r in rows:
        r["gold"], r["gold_notes"] = "12", "accept 12 / ۱۲"
    assert not any("digit form" in w for w in validate(rows)[1])
    rows[1]["gold"], rows[1]["gold_notes"] = "۱۲", ""
    warnings = [w for w in validate(rows)[1] if "digit form" in w]
    assert warnings == ["row 2 (reason-01.nastaliq): gold has a number; also accept 12 "
                        "in gold_notes, since replies may use either digit form"]


def test_abstention_without_gold_notes_and_mixed_authors_warn():
    rows = group("abstain-01", t="abstention")
    rows[2]["author"] = "someone-else"
    _, warnings = validate(rows)
    assert sum("abstention item has no gold_notes" in w for w in warnings) == 3
    assert any("different authors" in w for w in warnings)


def test_example_group_is_clean():
    errors, warnings = validate(read_jsonl(ROOT / "data" / "EXAMPLE.jsonl"))
    assert errors == []
    assert all("parallel groups (target" in w for w in warnings)


def test_progress_counts_only_complete_groups():
    rows = group("fact-01") + group("reason-01", t="reasoning")[:2]  # second group unfinished
    line = progress(rows)
    assert line.startswith("5 of 120 rows; 1 of 40 parallel groups complete")
    assert "factual 1/10" in line and "reasoning 0/10" in line
    assert progress([]).startswith("0 of 120 rows; 0 of 40")


def test_template_fills_into_a_valid_full_dataset():
    rows = read_jsonl(ROOT / "data" / "TEMPLATE.jsonl")
    assert len(rows) == 120
    assert all(r["prompt"] == r["gold"] == r["gold_notes"] == r["author"] == r["built_on"] == ""
               for r in rows)
    for r in rows:  # what the author will do: fill every blank
        r["prompt"] = {"nastaliq": "یہ ایک سوال ہے", "roman_urdu": "yeh aik sawal hai",
                       "english": "This is a question"}[r["script"]]
        r.update(gold="x", gold_notes="accept x", author="tania", built_on="2026-11-21")
    errors, warnings = validate(rows)
    assert errors == [] and warnings == []
    assert {r["task_type"] for r in rows} == set(TASK_TYPES)
    assert {r["script"] for r in rows} == set(SCRIPTS)


def test_reply_lang_heuristic():
    assert suggest_reply_lang("Yeh nazm Allama Iqbal ne likhi thi aur bohat mashhoor hai.") == "r"
    assert suggest_reply_lang("The poem was written by Allama Iqbal in 1909.") == "e"
    assert suggest_reply_lang("یہ نظم علامہ اقبال نے لکھی تھی۔") == "n"
    assert suggest_reply_lang("") == "x"


def test_kappa():
    assert cohen_kappa([0, 1, 2, 2], [0, 1, 2, 2], weights="quadratic") == 1.0
    k = cohen_kappa([0, 1, 2, 2, 1, 0], [0, 2, 2, 1, 1, 0], weights="quadratic")
    assert 0 < k < 1
    assert cohen_kappa(list("eerr"), list("eerr")) == 1.0


def test_sign_test_and_bootstrap():
    assert sign_test_p([0.5] * 10) < 0.01
    assert sign_test_p([0.5, -0.5] * 5) == 1.0
    assert sign_test_p([0, 0, 0]) == 1.0
    lo, hi = bootstrap_ci([0.5] * 8 + [0.0] * 2)
    assert 0 < lo <= 0.4 <= hi <= 0.5


def test_stratified_sample_covers_every_cell():
    rows = [{"model": m, "script": s, "id": i}
            for m in "abc" for s in ("english", "nastaliq", "roman_urdu") for i in range(40)]
    picked = stratified_sample(rows, 45, seed=1)
    assert len(picked) == 45
    cells = {(r["model"], r["script"]) for r in picked}
    assert len(cells) == 9
