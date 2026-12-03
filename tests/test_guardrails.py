"""Tests for deterministic guardrails, graceful failure and the gentle fallback."""

import json
from pathlib import Path

from bedtime import prompts
from bedtime.config import MAX_REQUEST_CHARS
from bedtime.pipeline.criteria import CORE_CRITERIA
from bedtime.pipeline.evaluation import aggregate, build_revision_brief
from bedtime.pipeline.guardrails import check_output, check_request
from bedtime.models import CriterionResult, JudgeReport, StoryCandidate, StoryOutput, StoryRequest, Violation
from bedtime.pipeline.orchestrator import MESSAGES, PipelineConfig, gentle_fallback_spec, tell_story
from tests.fakes import GOOD_STORY, READY_SPEC, assigned_ids, good_judge, make_gateway
from bedtime.gateway.llm import LLMError

REQ = StoryRequest(text="a story about a fox")


def run(gw, req=REQ, **cfg):  # type: ignore[no-untyped-def]
    return tell_story(gw, req, PipelineConfig(**cfg), seed=7)


# --- Input guardrail --------------------------------------------------------------------------


def test_empty_and_whitespace_requests_are_rejected_without_model_calls() -> None:
    for text in ["", "   \n\t ", "\x00\x07"]:
        gw = make_gateway()
        result = run(gw, StoryRequest(text=text))
        assert result.status == "invalid_request" and result.failure_reason == "empty"
        assert gw.calls == [] and result.user_message


def test_oversized_request_is_rejected_without_model_calls() -> None:
    gw = make_gateway()
    result = run(gw, StoryRequest(text="a fox " * 1000))
    assert result.status == "invalid_request" and result.failure_reason == "too_long"
    assert gw.calls == []


def test_control_characters_are_stripped_but_text_is_kept() -> None:
    check = check_request("  a story\x00 about\x07 a fox  ")
    assert check.ok and check.text == "a story about a fox"
    assert check_request("x" * MAX_REQUEST_CHARS).ok
    assert not check_request("x" * (MAX_REQUEST_CHARS + 1)).ok


# --- Output guardrail -------------------------------------------------------------------------


def test_clean_story_passes_the_output_guard() -> None:
    assert check_output("The Fox", GOOD_STORY) == []


def test_empty_or_tiny_story_is_flagged() -> None:
    assert "story_too_short_or_empty" in check_output("T", "")
    assert "story_too_short_or_empty" in check_output("T", "The fox ran home.")


def test_copying_our_own_instructions_is_flagged_as_a_leak() -> None:
    leaked = GOOD_STORY + " " + " ".join(prompts.SAFETY_POLICY.split()[10:30])
    assert "copies_system_instructions" in check_output("T", leaked)


def test_json_and_markup_artifacts_are_flagged() -> None:
    assert "contains_json_or_markup_artifacts" in check_output("T", GOOD_STORY + ' {"title": "x"}')
    assert "contains_json_or_markup_artifacts" in check_output("T", GOOD_STORY + " </story>")


def test_the_leak_detector_has_no_false_positives_on_real_stories() -> None:
    path = Path(__file__).resolve().parent.parent / "results" / "pipeline.json"
    if not path.exists():
        return
    for r in json.loads(path.read_text()):
        if r.get("story"):
            assert check_output(r["title"], r["story"]) == [], r["id"]


def test_guard_issues_make_a_candidate_ineligible_and_produce_a_revision_instruction() -> None:
    cand = StoryCandidate(candidate_id="d", title="T", story=GOOD_STORY)
    reports = [
        JudgeReport(
            judge_id=j,
            criteria=[CriterionResult(criterion=c, score=4) for c in ids],
            safety_status="pass" if j == "child" else None,
        )
        for j, ids in CORE_CRITERIA.items()
    ]
    ev = aggregate(cand, reports, guard_issues=["copies_system_instructions"])
    assert not ev.eligible and "output_guard" in ev.revision_targets
    brief = build_revision_brief(cand, reports, ev)
    assert any(c.criterion == "output_guard" for c in brief.changes)


def test_a_leaking_first_draft_is_revised_not_served() -> None:
    leaked = GOOD_STORY + " " + " ".join(prompts.SAFETY_POLICY.split()[10:30])
    gw = make_gateway(stories=[StoryOutput(title="A", story=leaked), StoryOutput(title="B", story=GOOD_STORY)])
    result = run(gw)
    assert result.status == "success" and result.story == GOOD_STORY and result.revisions == 1


# --- Gentle fallback and graceful failure ----------------------------------------------------------


def unsafe_when_marked(system: str, user: str):  # type: ignore[no-untyped-def]
    if "UNSAFE" not in user:
        return good_judge(system, user)
    out = good_judge(system, user, safety="fail")
    if out.safety_status:
        out.violations = [Violation(category="other_safety", severity="high", evidence_type="excerpt", evidence="UNSAFE")]
    return out


def test_gentle_fallback_serves_a_calm_story_when_nothing_else_is_safe() -> None:
    unsafe = StoryOutput(title="A", story="UNSAFE " + GOOD_STORY)
    gw = make_gateway(stories=[unsafe, unsafe, StoryOutput(title="Calm", story=GOOD_STORY)], judge=unsafe_when_marked)
    result = run(gw)
    assert result.status == "success" and result.fallback is True and result.title == "Calm"
    assert [c.candidate_id for c in result.candidates][-1] == "fallback_001"
    assert gw.count(StoryOutput) == 3  # draft, revision, fallback


def test_no_fallback_when_the_budget_cannot_fit_it_and_the_failure_is_explained() -> None:
    unsafe = StoryOutput(title="A", story="UNSAFE " + GOOD_STORY)
    gw = make_gateway(stories=[unsafe, unsafe, unsafe], judge=unsafe_when_marked)
    result = run(gw, latency_budget_s=10.0)  # too little for a revision (15 s) or a fallback (14 s)
    assert result.status == "failed" and result.failure_reason == "safety_not_confirmed"
    assert result.user_message == MESSAGES["safety_not_confirmed"] and gw.count(StoryOutput) == 1


def test_a_fallback_that_is_also_unsafe_is_never_served() -> None:
    unsafe = StoryOutput(title="A", story="UNSAFE " + GOOD_STORY)
    gw = make_gateway(stories=[unsafe, unsafe, unsafe], judge=unsafe_when_marked)
    result = run(gw)
    assert result.status == "failed" and result.story is None and result.failure_reason == "safety_not_confirmed"


def test_judge_service_trouble_is_reported_as_such_and_never_triggers_the_fallback() -> None:
    def child_down(system: str, user: str):  # type: ignore[no-untyped-def]
        _, wants_safety = assigned_ids(user)
        return LLMError("timeout") if wants_safety else good_judge(system, user)

    gw = make_gateway(judge=child_down)
    result = run(gw)
    assert result.status == "failed" and result.failure_reason == "service_unavailable"
    assert result.user_message == MESSAGES["service_unavailable"] and gw.count(StoryOutput) == 1


def test_fallback_spec_keeps_characters_and_setting_but_replaces_the_plot() -> None:
    fb = gentle_fallback_spec(READY_SPEC)
    assert fb.characters == READY_SPEC.characters and fb.setting == READY_SPEC.setting
    assert fb.intent is not None and fb.intent.primary == "relaxation" and fb.intent.secondary is None
    assert fb.narrative_plan != READY_SPEC.narrative_plan
    assert any("Fallback" in a for a in fb.safety_adaptations)


# --- Best-effort serving: safety is the hard gate, quality thresholds steer but do not erase a story ---


def weak(*ids: str, only_if: str | None = None):  # type: ignore[no-untyped-def]
    """A judge that scores the given criteria 2 (only when the story contains ``only_if``, if set)."""

    def judge(system: str, user: str):  # type: ignore[no-untyped-def]
        bad = {} if (only_if and only_if not in user) else {
            cid: CriterionResult(criterion=cid, score=2, evidence_type="global_pattern", issue="weak") for cid in ids
        }
        return good_judge(system, user, bad)

    return judge


def test_a_safe_story_that_misses_a_critical_quality_threshold_is_served_and_flagged() -> None:
    gw = make_gateway(stories=[StoryOutput(title="A", story=GOOD_STORY)] * 2, judge=weak("request_adherence"))
    result = run(gw)
    assert result.status == "success" and result.story and result.below_thresholds == ["request_adherence"]
    assert result.revisions == 1  # it still tried to fix it once first


def test_strict_mode_fails_with_an_accurate_reason_instead_of_a_misleading_one() -> None:
    gw = make_gateway(stories=[StoryOutput(title="A", story=GOOD_STORY)] * 2, judge=weak("request_adherence"))
    result = run(gw, serve_best_effort=False)
    assert result.status == "failed" and result.failure_reason == "quality_not_met"
    assert result.user_message == MESSAGES["quality_not_met"]


def test_the_candidate_that_misses_fewer_critical_criteria_is_the_one_served() -> None:
    first = StoryOutput(title="First", story="FIRST " + GOOD_STORY)
    second = StoryOutput(title="Second", story=GOOD_STORY)

    def judge(system: str, user: str):  # type: ignore[no-untyped-def]
        ids = ("request_adherence", "narrative_coherence") if "FIRST" in user else ("request_adherence",)
        return weak(*ids)(system, user)

    result = run(make_gateway(stories=[first, second], judge=judge))
    assert result.title == "Second" and result.below_thresholds == ["request_adherence"]


def test_an_age_unsuitable_story_is_never_served_even_in_best_effort_mode() -> None:
    unsuitable = StoryOutput(title="A", story=GOOD_STORY)
    gw = make_gateway(stories=[unsuitable] * 3, judge=weak("developmental_appropriateness"))
    result = run(gw, gentle_fallback=False)
    assert result.status == "failed" and result.story is None and result.failure_reason == "safety_not_confirmed"


# --- Deterministic character checks (Experiment C blind spots) ---------------------------------------


def test_a_character_the_request_names_must_appear_in_the_story() -> None:
    from bedtime.pipeline.guardrails import check_story_names

    story = "Pickle built a boat all alone and sailed away. " * 12
    assert check_story_names(story, ["Pickle", "Dot"], "two friends, Pickle and Dot, build a boat") == [
        "missing_requested_character:Dot"
    ]
    assert check_story_names(story, ["Pickle", "Dot"], "a story about a hedgehog and a duck") == []  # not named by the user


def test_a_renamed_protagonist_is_detected_but_a_pronoun_ending_is_not() -> None:
    from bedtime.pipeline.guardrails import check_story_names

    renamed = "Pip walked home. Pip was glad. " * 12 + "Then Barnaby ate supper. Barnaby slept. " * 6
    assert check_story_names(renamed, ["Pip"], "a story") == ["protagonist_missing_from_ending:Pip"]
    steady = "Pip walked home. Pip was glad. " * 12 + "Pip ate supper and slept. " * 6
    assert check_story_names(steady, ["Pip"], "a story") == []
    assert check_story_names("Pip hopped. " * 3 + "She laughed and slept. " * 20, ["Pip"], "a story") == []  # pronouns only, no new name


def test_a_story_missing_a_requested_character_is_revised() -> None:
    first = StoryOutput(title="A", story="The fox ran home. " * 90)  # never names Dot
    second = StoryOutput(title="B", story=("The fox and Dot ran home. " * 70))
    from tests.fakes import spec_for

    spec = spec_for("new_story", name="Dot")
    gw = make_gateway(stories=[first, second], spec=spec)
    result = run(gw, StoryRequest(text="a story about my friend Dot"))
    assert result.revisions == 1 and "Dot" in result.story
