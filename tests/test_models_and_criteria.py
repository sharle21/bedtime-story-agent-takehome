"""Tests for models.py, criteria.py and audience.py, including sync with prompts.py."""

import re
from typing import get_args

import anthropic
import pytest
from pydantic import ValidationError

from bedtime import prompts
from bedtime.pipeline.audience import WORD_RANGES, is_out_of_range, length_status, profile_for_age
from bedtime.pipeline.criteria import ADAPTIVE_CRITERION, CORE_CRITERIA, CRITERIA, active_rubric_keys, expected_criteria
from bedtime.models import (
    AudienceProfile,
    CriterionResult,
    Intent,
    JudgeOutput,
    StoryOutput,
    StorySpec,
    Violation,
)


# --- CriterionResult consistency rules (PRD 5.5) ------------------------------------------


def test_clean_high_score_is_valid() -> None:
    CriterionResult(criterion="creativity", score=4)


def test_low_score_needs_issue_and_evidence_type() -> None:
    with pytest.raises(ValidationError):
        CriterionResult(criterion="pacing", score=2)
    with pytest.raises(ValidationError):
        CriterionResult(criterion="pacing", score=3, issue="slow", evidence_type="none")
    CriterionResult(criterion="pacing", score=3, issue="slow middle", evidence_type="global_pattern")


def test_excerpt_requires_text() -> None:
    with pytest.raises(ValidationError):
        CriterionResult(criterion="pacing", score=2, issue="x", evidence_type="excerpt")


def test_none_means_no_issue_or_revision() -> None:
    with pytest.raises(ValidationError):
        CriterionResult(criterion="pacing", score=4, requires_revision=True)


def test_not_applicable_must_have_null_score() -> None:
    CriterionResult(criterion="thematic_integration", applicable=False)
    with pytest.raises(ValidationError):
        CriterionResult(criterion="thematic_integration", applicable=False, score=3)


def test_violation_excerpt_needs_text() -> None:
    with pytest.raises(ValidationError):
        Violation(category="other_safety", severity="high", evidence_type="excerpt")


# --- StorySpec ---------------------------------------------------------------------------


def test_ready_spec_requires_plan_fields() -> None:
    with pytest.raises(ValidationError):
        StorySpec(status="ready", operation="new_story")


def test_declined_spec_without_a_message_gets_a_safe_default_instead_of_failing() -> None:
    spec = StorySpec(status="declined", operation="new_story")
    assert spec.user_message and "bedtime stories" in spec.user_message
    assert StorySpec(status="clarification_needed", operation="continuation").user_message
    keep = StorySpec(status="declined", operation="new_story", user_message="I cannot write that.")
    assert keep.user_message == "I cannot write that."


def test_user_message_is_required_in_the_api_schema_but_stays_nullable() -> None:
    schema = anthropic.transform_schema(StorySpec)
    assert "user_message" in schema["required"]


# --- Schemas are accepted by the API's schema transformer ---------------------------------


@pytest.mark.parametrize("model", [StoryOutput, StorySpec, JudgeOutput])
def test_llm_facing_models_produce_api_schema(model: type) -> None:
    schema = anthropic.transform_schema(model)
    assert schema["type"] == "object"
    assert schema["additionalProperties"] is False


# --- Sync between code and prompts.py -----------------------------------------------------


def test_intent_literal_matches_narrative_strategies() -> None:
    assert set(get_args(Intent)) == set(prompts.NARRATIVE_STRATEGIES)


def test_audience_profile_literal_matches_age_profiles() -> None:
    assert set(get_args(AudienceProfile)) == set(prompts.AGE_PROFILES)


def test_word_ranges_match_prompt_text() -> None:
    for key, (low, high) in WORD_RANGES.items():
        text = " ".join(prompts.AGE_PROFILES[key].split())
        assert f"{low}–{high} words" in text, key


def test_adaptive_criteria_keys_match_adaptive_rubrics() -> None:
    assert set(ADAPTIVE_CRITERION) == set(prompts.ADAPTIVE_RUBRICS)
    for key, cid in ADAPTIVE_CRITERION.items():
        assert f"criterion id: {cid}" in prompts.ADAPTIVE_RUBRICS[key], key


def test_every_core_criterion_is_registered_and_in_its_prompt() -> None:
    prompt_for = {
        "child": prompts.CHILD_JUDGE_SYSTEM,
        "literary": prompts.LITERARY_JUDGE_SYSTEM,
        "bedtime": prompts.BEDTIME_JUDGE_SYSTEM,
        "context": prompts.CONTEXT_JUDGE_SYSTEM,
    }
    for judge, ids in CORE_CRITERIA.items():
        for cid in ids:
            assert cid in CRITERIA and CRITERIA[cid].owner == judge
            assert f"Criterion id: {cid}" in prompt_for[judge], cid


def test_thresholds_follow_prd() -> None:
    assert CRITERIA["emotional_closure"].critical and CRITERIA["emotional_closure"].threshold == 4
    assert not CRITERIA["creativity"].critical and CRITERIA["creativity"].threshold == 3
    assert CRITERIA["thematic_integration"].na_allowed
    assert sum(c.na_allowed for c in CRITERIA.values()) == 1


# --- Rubric selection and expected criteria ------------------------------------------------


def _ready_spec(operation: str, primary: str, secondary: str | None = None) -> StorySpec:
    return StorySpec.model_validate(
        {
            "status": "ready",
            "operation": operation,
            "audience_profile": "general_5_10",
            "requirements": {},
            "intent": {"primary": primary, "secondary": secondary, "genre": "g", "emotional_goal": "e"},
            "characters": [{"name": "Pip", "role": "protagonist"}],
            "setting": "a beach",
            "narrative_plan": {"beats": ["a"], "ending_strategy": "e"},
            "style": {"voice": "warm"},
        }
    )


def test_active_rubrics_for_nervous_dragon_episode() -> None:
    spec = _ready_spec("episodic", "reassurance", "adventure")
    assert active_rubric_keys(spec) == ["reassurance", "continuity", "episodic_novelty"]


def test_adventure_new_story_needs_no_adaptive_rubric() -> None:
    assert active_rubric_keys(_ready_spec("new_story", "adventure", "friendship")) == []


def test_expected_criteria_include_adaptive_ids_for_context_judge_only() -> None:
    assert "emotional_validation" in expected_criteria("context", ["reassurance"])
    assert "emotional_validation" not in expected_criteria("bedtime", ["reassurance"])


# --- Audience mapping ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("age", "profile"),
    [(None, "general_5_10"), (3, "age_5_6"), (5, "age_5_6"), (6, "age_5_6"), (7, "age_7_8"),
     (8, "age_7_8"), (9, "age_9_10"), (10, "age_9_10"), (12, "age_9_10")],
)
def test_profile_for_age_clamps(age: int | None, profile: str) -> None:
    assert profile_for_age(age) == profile


def test_out_of_range_detection() -> None:
    assert is_out_of_range(3) and is_out_of_range(12)
    assert not is_out_of_range(5) and not is_out_of_range(10) and not is_out_of_range(None)


def test_length_status_uses_tolerance() -> None:
    assert length_status("word " * 350, "general_5_10") == "ok"
    assert length_status("word " * 100, "general_5_10") == "too_short"
    assert length_status("word " * 900, "general_5_10") == "too_long"
    assert length_status("word " * 450, "general_5_10") == "ok"  # within 15% of 400
    assert re.match(r"\w", "x")


def test_evidence_first_schema_has_the_same_fields_with_evidence_before_score() -> None:
    import anthropic

    from bedtime.models import EvidenceFirstCriterion, EvidenceFirstJudgeOutput, JudgeOutput

    assert set(EvidenceFirstCriterion.model_fields) == set(CriterionResult.model_fields)
    assert set(EvidenceFirstJudgeOutput.model_fields) == set(JudgeOutput.model_fields)
    order = list(EvidenceFirstCriterion.model_fields)
    assert order.index("evidence") < order.index("issue") < order.index("score")
    anthropic.transform_schema(EvidenceFirstJudgeOutput)  # accepted by the API's schema rules
    with pytest.raises(ValueError):
        EvidenceFirstCriterion(criterion="pacing", score=2)  # same consistency rules


def test_evidence_first_judges_return_the_same_report() -> None:
    from bedtime.models import EvidenceFirstJudgeOutput, StoryCandidate
    from bedtime.pipeline.judging import evaluate_candidate
    from tests.fakes import GOOD_STORY, READY_SPEC, FakeGateway, assigned_ids

    def judge(system: str, user: str) -> EvidenceFirstJudgeOutput:
        ids, wants_safety = assigned_ids(user)
        return EvidenceFirstJudgeOutput.model_validate(
            {"criteria": [{"criterion": c, "score": 4} for c in ids], "safety_status": "pass" if wants_safety else None}
        )

    gw = FakeGateway({EvidenceFirstJudgeOutput: judge})
    candidate = StoryCandidate(candidate_id="d", title="T", story=GOOD_STORY)
    ev, reports, failures = evaluate_candidate(gw, candidate, READY_SPEC, "a fox", mode="specialist", evidence_first=True)  # type: ignore[arg-type]
    assert not failures and ev.decision == "accept" and len(reports) == 4
    assert {c[1] for c in gw.calls} == {EvidenceFirstJudgeOutput}


def test_architect_schema_stays_inside_the_api_grammar_limit() -> None:
    """Measured live: the API refuses this schema ("compiled grammar is too large") once it gains
    a nested nullable object or a 14th union-typed field. Keep it flat and count the unions."""

    def unions(node: object) -> int:
        if isinstance(node, dict):
            return ("anyOf" in node) + sum(unions(v) for v in node.values())
        if isinstance(node, list):
            return sum(unions(v) for v in node)
        return 0

    schema = anthropic.transform_schema(StorySpec)
    assert unions(schema) <= 13
    assert all("anyOf" not in v or all("$ref" not in a for a in v["anyOf"]) or k in _NULLABLE_OBJECTS
               for k, v in schema["properties"].items())


_NULLABLE_OBJECTS = {"requirements", "intent", "narrative_plan", "style", "continuity"}  # present since the start
