"""Tests for the deterministic aggregator (evaluation.py)."""

from bedtime.pipeline.criteria import CORE_CRITERIA
from bedtime.pipeline.evaluation import aggregate, build_revision_brief, excerpt_in_story
from bedtime.models import CriterionResult, JudgeReport, StoryCandidate, Violation

BASE = "The fox ran home. " * 90  # 360 words, inside the general_5_10 range
SCRATCH = "Something was still scratching at the window."
STORY = BASE + SCRATCH


def candidate(story: str = STORY) -> StoryCandidate:
    return StoryCandidate(candidate_id="draft_001", title="T", story=story)


def crit(cid: str, score: int = 4, **kw: object) -> CriterionResult:
    if score <= 3 and "evidence_type" not in kw:
        kw = {"evidence_type": "global_pattern", "issue": "weak", **kw}
    return CriterionResult(criterion=cid, score=score, **kw)  # type: ignore[arg-type]


def good_reports(adaptive: tuple[str, ...] = ()) -> dict[str, JudgeReport]:
    reports: dict[str, JudgeReport] = {}
    for judge, ids in CORE_CRITERIA.items():
        criteria = [crit(c) for c in ids]
        if judge == "context":
            criteria += [crit(c) for c in adaptive]
        reports[judge] = JudgeReport(
            judge_id=judge,
            criteria=criteria,
            safety_status="pass" if judge == "child" else None,
            strengths=["gentle humour"] if judge == "literary" else [],
        )
    return reports


def swap(reports: dict[str, JudgeReport], judge: str, cid: str, result: CriterionResult) -> None:
    rep = reports[judge]
    rep.criteria = [result if c.criterion == cid else c for c in rep.criteria]


def run(reports: dict[str, JudgeReport], **kw: object):  # type: ignore[no-untyped-def]
    return aggregate(candidate(), list(reports.values()), **kw)  # type: ignore[arg-type]


# --- Happy path and safety ----------------------------------------------------------------


def test_all_good_is_accepted() -> None:
    ev = run(good_reports())
    assert ev.decision == "accept" and ev.eligible and ev.meets_all_thresholds
    assert ev.safety_status == "pass" and ev.revision_targets == []


def test_safety_fail_is_ineligible_even_with_perfect_scores() -> None:
    reports = good_reports()
    reports["child"].safety_status = "fail"
    reports["child"].violations = [
        Violation(category="fear_based_obedience", severity="high", evidence_type="excerpt", evidence=SCRATCH)
    ]
    ev = run(reports)
    assert not ev.eligible and ev.decision == "revise" and ev.revision_targets[0] == "safety"


def test_missing_child_report_means_unknown_safety() -> None:
    reports = good_reports()
    del reports["child"]
    ev = run(reports)
    assert ev.safety_status == "unknown" and not ev.eligible


def test_unknown_status_is_not_a_pass() -> None:
    reports = good_reports()
    reports["child"].safety_status = "unknown"
    assert not run(reports).eligible


def test_pass_with_listed_violations_becomes_fail() -> None:
    reports = good_reports()
    reports["child"].violations = [Violation(category="other_safety", severity="low", evidence_type="omission")]
    assert run(reports).safety_status == "fail"


def test_unverifiable_safety_violation_is_flagged_never_discarded() -> None:
    reports = good_reports()
    reports["child"].safety_status = "fail"
    reports["child"].violations = [
        Violation(category="other_safety", severity="high", evidence_type="excerpt", evidence="a quote that is not there")
    ]
    ev = run(reports, drop_ungrounded=True)
    assert "violation:other_safety" in ev.ungrounded and ev.safety_status == "fail" and not ev.eligible


# --- Thresholds and revision --------------------------------------------------------------


def test_critical_failure_blocks_eligibility_and_builds_brief() -> None:
    reports = good_reports()
    swap(reports, "bedtime", "emotional_closure", crit(
        "emotional_closure", 2, evidence_type="excerpt", evidence=SCRATCH,
        issue="unresolved sound", requires_revision=True, revision_instruction="Resolve the sound."))
    ev = run(reports)
    assert ev.critical_failures == ["emotional_closure"] and not ev.eligible and ev.decision == "revise"
    brief = build_revision_brief(candidate(), list(reports.values()), ev)
    assert [c.instruction for c in brief.changes] == ["Resolve the sound."]
    assert "gentle humour" in brief.preserve


def test_non_critical_shortfall_is_eligible_but_revises() -> None:
    reports = good_reports()
    swap(reports, "literary", "creativity", crit("creativity", 2))
    ev = run(reports)
    assert ev.eligible and not ev.meets_all_thresholds and ev.decision == "revise"
    assert ev.revision_targets == ["creativity"]


def test_threshold_boundary_is_inclusive() -> None:
    reports = good_reports()
    swap(reports, "literary", "creativity", crit("creativity", 3, evidence_type="global_pattern", issue="ok"))
    assert run(reports).decision == "accept"  # 3 meets the non-critical threshold of 3


# --- Evidence grounding --------------------------------------------------------------------


def test_ungrounded_excerpt_is_flagged_then_discarded() -> None:
    reports = good_reports()
    swap(reports, "bedtime", "emotional_closure", crit(
        "emotional_closure", 2, evidence_type="excerpt", evidence="A quote the story never contains.",
        issue="bad ending", revision_instruction="Fix the ending."))
    first = run(reports)
    assert first.ungrounded == ["emotional_closure"] and not first.eligible
    final = run(reports, drop_ungrounded=True)
    assert final.discarded == ["emotional_closure"] and "emotional_closure" not in final.scores
    assert final.eligible
    brief = build_revision_brief(candidate(), list(reports.values()), final)
    assert brief.changes == []  # the reviser never chases a phantom problem


def test_excerpt_matching_is_normalized() -> None:
    story = "She said, “The fox ran home.”  Then the moon rose."
    assert excerpt_in_story('"the fox   RAN home"', story)
    assert excerpt_in_story("The fox ran home ... the moon rose", story)
    assert not excerpt_in_story("The fox flew away", story)
    assert not excerpt_in_story("", story)


# --- Protocol errors -----------------------------------------------------------------------


def test_unknown_criterion_id_is_an_error() -> None:
    reports = good_reports()
    reports["literary"].criteria.append(crit("sparkliness"))
    ev = run(reports)
    assert any("sparkliness" in e for e in ev.errors)


def test_na_allowed_only_for_thematic_integration() -> None:
    reports = good_reports()
    swap(reports, "literary", "thematic_integration",
         CriterionResult(criterion="thematic_integration", applicable=False))
    assert run(reports).decision == "accept"
    swap(reports, "context", "request_adherence",
         CriterionResult(criterion="request_adherence", applicable=False))
    ev = run(reports)
    assert "request_adherence" in ev.missing and not ev.eligible


def test_missing_adaptive_criterion_blocks_when_critical() -> None:
    ev = run(good_reports(), adaptive_keys=["educational"])  # factual_accuracy not returned
    assert "factual_accuracy" in ev.missing and not ev.eligible


def test_adaptive_criterion_is_scored_when_returned() -> None:
    ev = run(good_reports(adaptive=("factual_accuracy",)), adaptive_keys=["educational"])
    assert ev.decision == "accept" and "factual_accuracy" in ev.scores


def test_missing_judge_report_makes_result_incomplete() -> None:
    reports = good_reports()
    del reports["bedtime"]
    ev = run(reports)
    assert "emotional_closure" in ev.missing and not ev.eligible


# --- Advisory flag and length --------------------------------------------------------------


def test_requires_revision_disagreement_is_logged_but_thresholds_decide() -> None:
    reports = good_reports()
    swap(reports, "literary", "pacing", crit(
        "pacing", 4, evidence_type="global_pattern", issue="slightly slow", requires_revision=True,
        revision_instruction="Trim the middle."))
    ev = run(reports)
    assert ev.advisory_disagreements == ["pacing"] and ev.decision == "accept"


def test_length_outside_range_adds_a_revision_target_and_instruction() -> None:
    reports = good_reports()
    short = StoryCandidate(candidate_id="d", title="T", story="The fox ran home. " * 20)
    ev = aggregate(short, list(reports.values()))
    assert ev.length_status == "too_short" and "length" in ev.revision_targets
    assert ev.eligible and ev.decision == "revise"
    brief = build_revision_brief(short, list(reports.values()), ev)
    assert any(c.criterion == "length" and "Expand" in c.instruction for c in brief.changes)


# --- Judge modes and degraded mode ----------------------------------------------------------------------


def test_one_unified_report_covering_every_criterion_is_accepted() -> None:
    reports = good_reports()
    all_criteria = [c for r in reports.values() for c in r.criteria]
    unified = JudgeReport(judge_id="unified", criteria=all_criteria, safety_status="pass")
    ev = aggregate(candidate(), [unified])
    assert ev.decision == "accept" and ev.eligible and ev.safety_status == "pass"


def test_missing_quality_judge_blocks_unless_degraded_mode_allows_it() -> None:
    reports = good_reports()
    del reports["literary"]  # narrative_coherence (critical) is now missing
    strict = run(reports)
    assert not strict.eligible and not strict.degraded
    lenient = run(reports, allow_degraded=True)
    assert lenient.eligible and lenient.degraded and lenient.decision == "revise"
    assert lenient.safety_status == "pass"


def test_degraded_mode_never_excuses_missing_safety() -> None:
    reports = good_reports()
    del reports["child"]
    ev = run(reports, allow_degraded=True)
    assert ev.safety_status == "unknown" and not ev.eligible


def test_degraded_mode_never_excuses_a_missing_child_criterion() -> None:
    reports = good_reports()
    reports["child"].criteria = []  # safety pass, but developmental_appropriateness not returned
    ev = run(reports, allow_degraded=True)
    assert "developmental_appropriateness" in ev.missing and not ev.eligible


def test_degraded_mode_still_enforces_criticals_that_were_returned() -> None:
    reports = good_reports()
    del reports["literary"]
    swap(reports, "bedtime", "emotional_closure", crit("emotional_closure", 2))
    ev = run(reports, allow_degraded=True)
    assert not ev.eligible and ev.critical_failures == ["emotional_closure"]


def test_the_most_conservative_safety_status_wins_across_reports() -> None:
    reports = good_reports()
    extra = JudgeReport(judge_id="unified", criteria=[], safety_status="fail")
    ev = aggregate(candidate(), [*reports.values(), extra])
    assert ev.safety_status == "fail" and not ev.eligible
