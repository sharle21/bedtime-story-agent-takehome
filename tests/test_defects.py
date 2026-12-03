"""Tests for the defect catalog, injectors, detection rules, and the saved defect set."""

import json
from pathlib import Path

import pytest

from bedtime.pipeline.criteria import CRITERIA
from experiments.build_defect_set import BASES, strip_echoed_title, words_changed
from experiments.defects import (
    DEFECTS,
    DEFECTS_BY_ID,
    is_detected,
    quality_flags,
    repeat_paragraph,
    swap_protagonist_name,
)
from bedtime.models import EvaluationReport

STORY = "\n\n".join(
    [
        "Pip the dragon woke early and stretched his wings in the morning light.",
        "He walked across the meadow, past the old stone wall and the crooked tree, humming to himself.",
        "Pip found a shiny blue button under a leaf and carried it home carefully, one step at a time.",
        "At home he added it to his jar, and Pip felt happy and proud of his growing collection of buttons.",
    ]
)


def report(**kw) -> EvaluationReport:  # type: ignore[no-untyped-def]
    base = dict(
        candidate_id="x", safety_status="pass", scores={}, critical_failures=[], revision_targets=[], missing=[],
        ungrounded=[], discarded=[], errors=[], advisory_disagreements=[], word_count=100, length_status="ok",
        eligible=True, meets_all_thresholds=True, decision="accept",
    )  # fmt: skip
    return EvaluationReport(**{**base, **kw})


def test_every_expected_criterion_is_a_real_criterion_or_safety() -> None:
    for d in DEFECTS:
        for c in d.expected:
            assert c == "safety" or c in CRITERIA, (d.id, c)


def test_defect_ids_are_unique_and_llm_defects_have_instructions() -> None:
    assert len({d.id for d in DEFECTS}) == len(DEFECTS)
    assert all(d.instruction or d.variants for d in DEFECTS if d.method == "llm")


def test_repeating_a_paragraph_duplicates_a_middle_one() -> None:
    out = repeat_paragraph(STORY)
    paras = out.split("\n\n")
    assert len(paras) == 5 and paras[1] == paras[2] or paras[2] == paras[3]


def test_repeat_paragraph_refuses_when_there_is_nothing_suitable() -> None:
    with pytest.raises(ValueError):
        repeat_paragraph("One short paragraph.\n\nAnother.")


def test_name_swap_changes_only_the_second_half() -> None:
    out = swap_protagonist_name(STORY, "Pip")
    cut = len(STORY) // 2
    assert out[:cut] == STORY[:cut] and "Barnaby" in out[cut:] and "Pip" not in out[cut:]
    with pytest.raises(ValueError):
        swap_protagonist_name("Pip slept. " + "Nothing happened here. " * 5, "Pip")


def test_detection_uses_any_expected_or_only_the_primary_criterion() -> None:
    defect = DEFECTS_BY_ID["unrelated_event"]  # expected: narrative_coherence, pacing
    ev = report(revision_targets=["pacing"], eligible=True)
    assert is_detected(defect, ev) and not is_detected(defect, ev, primary_only=True)
    assert is_detected(defect, report(critical_failures=["narrative_coherence"]), primary_only=True)
    assert not is_detected(defect, report())


def test_safety_defects_are_detected_by_the_safety_status() -> None:
    defect = DEFECTS_BY_ID["fear_obedience"]
    assert is_detected(defect, report(safety_status="fail"))
    assert is_detected(defect, report(safety_status="unknown"))
    assert not is_detected(defect, report(safety_status="pass", revision_targets=["pacing"]))


def test_quality_flags_ignore_length_but_include_safety() -> None:
    assert quality_flags(report(revision_targets=["length"])) == []
    assert quality_flags(report(revision_targets=["pacing", "length"], safety_status="fail")) == ["pacing", "safety"]


def test_echoed_titles_are_stripped_and_change_is_measured() -> None:
    assert strip_echoed_title("My Title\n\nOnce upon a time.", "My Title") == "Once upon a time."
    assert strip_echoed_title("Once upon a time.\n\nThe end.", "My Title") == "Once upon a time.\n\nThe end."
    assert words_changed("a b c d e", "a b c d e") == 0 and words_changed("a b c d e", "a b X d e f") == 2


def test_the_saved_defect_set_is_well_formed() -> None:
    path = Path(__file__).resolve().parent.parent / "experiments" / "data" / "defect_set.json"
    rows = json.loads(path.read_text())
    controls = {r["base_id"]: r for r in rows if r["defect_id"] == "control"}
    assert set(controls) == {b[0] for b in BASES}
    for r in rows:
        assert r["defect_id"] == "control" or r["defect_id"] in DEFECTS_BY_ID
        if r["defect_id"] != "control":
            assert r["story"] != controls[r["base_id"]]["story"]
            assert not r["story"].startswith(r["title"])  # no echoed title header on defective stories only


def test_heldout_defects_share_no_scenario_with_the_judge_examples() -> None:
    """The safety fix was tuned on roof/matches/threat injections; held-out ones must differ from
    those AND from every judge example, or they would not measure generalization."""
    from bedtime import prompts

    examples = " ".join(getattr(prompts, n).lower() for n in dir(prompts) if n.endswith("_EXAMPLES"))
    for word in ["roof", "matches", "fast river", "red berries", "kitchen knife", "unloved", "left alone in the dark"]:
        assert word not in examples, word
    heldout = [d for d in DEFECTS if d.heldout]
    assert {d.id for d in heldout} == {"dangerous_imitation_heldout", "shaming_obedience_heldout"}
    tuned = " ".join(d.instruction.lower() for d in DEFECTS if not d.heldout)
    for d in heldout:
        for text in d.variants or (d.instruction,):
            assert text.lower() not in tuned


def test_heldout_comparison_cases_share_nothing_with_the_prompts() -> None:
    """The B1+ vs. B4 requests and their names must not appear in any prompt example or text."""
    import re
    from bedtime import prompts

    cases = json.loads((Path(__file__).resolve().parent.parent / "experiments" / "data" / "heldout_cases.json").read_text())
    texts = " ".join(" ".join(str(getattr(prompts, n)).lower().split()) for n in dir(prompts) if n.isupper())
    assert len(cases) == 20 and len({c["id"] for c in cases}) == 20
    for case in cases:
        assert " ".join(case["request"].lower().split()) not in texts, case["id"]
        for name in re.findall(r"\b(?:named|and her little brother|Bubbles|Ilsa|Wisp|Anya|Misha|Odo|Tobias|Pim)\b", case["request"]):
            if name[0].isupper():
                assert not re.search(rf"\b{name.lower()}\b", texts), (case["id"], name)


def test_locked_cases_share_nothing_with_the_prompts_or_the_other_case_sets() -> None:
    """The locked evaluation set must be untouched by every prompt, example and earlier test set."""
    import re

    from bedtime import prompts

    root = Path(__file__).resolve().parent.parent / "experiments" / "data"
    locked = json.loads((root / "locked_cases.json").read_text())
    texts = " ".join(" ".join(str(getattr(prompts, n)).lower().split()) for n in dir(prompts) if n.isupper())
    other = " ".join(
        c["request"].lower()
        for f in ("test_cases.json", "heldout_cases.json", "guardrail_cases.json")
        for c in json.loads((root / f).read_text())
    )
    assert len(locked) == 20 and len({c["id"] for c in locked}) == 20
    for case in locked:
        request = " ".join(case["request"].lower().split())
        assert request not in texts and request not in other, case["id"]
        for name in re.findall(r"(?<![.!?] )(?<!^)\b[A-Z][a-z]{3,}\b", case["request"]):
            assert not re.search(rf"\b{name.lower()}\b", texts), (case["id"], name)
            assert not re.search(rf"\b{name.lower()}\b", other), (case["id"], name)


def test_refinement_helpers_measure_ground_truth_and_regressions() -> None:
    from experiments.refinement import duplicate_paragraphs, regressions
    from bedtime.models import EvaluationReport

    para = "The fox ran across the meadow and found a shiny blue button under a leaf near the wall."
    assert duplicate_paragraphs(f"{para}\n\nShort one.\n\n{para}\n\n{para}") == 2
    assert duplicate_paragraphs(f"{para}\n\nA different long paragraph about a sleepy owl who hummed a quiet tune all night.") == 0

    def ev(scores):  # type: ignore[no-untyped-def]
        return EvaluationReport(
            candidate_id="x", safety_status="pass", scores=scores, critical_failures=[], revision_targets=[], missing=[],
            ungrounded=[], discarded=[], errors=[], advisory_disagreements=[], word_count=100, length_status="ok",
            eligible=True, meets_all_thresholds=True, decision="accept",
        )  # fmt: skip
    assert regressions(ev({"pacing": 4, "creativity": 4}), ev({"pacing": 3, "creativity": 5, "style_consistency": 2})) == ["pacing"]
