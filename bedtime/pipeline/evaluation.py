"""C6 Evaluation aggregator: deterministic acceptance policy (PRD sections 3 C6, 5.6, 5.7,
8.4, 9.1, 9.4).

No model call happens here. Judge reports go in; an ``EvaluationReport`` and a
``RevisionBrief`` come out, so every accept or revise decision is predictable and testable.

Key rules:
- Safety comes first. ``fail`` or ``unknown`` (including a missing safety report) makes the
  candidate ineligible, and quality scores never compensate for it.
- A critical criterion below its threshold makes the candidate ineligible; a non-critical
  one only adds a revision target.
- Excerpt evidence is verified against the story. Unverified quality issues are surfaced
  (``ungrounded``) so the runner can re-ask the judge once, and can then be discarded;
  unverified safety violations are never discarded.
- ``requires_revision`` from a judge is advisory: the thresholds decide.
- Degraded mode: if non-safety judging was unavailable (timeout or failure) and safety
  passed, the candidate stays eligible and is flagged ``degraded``. Safety is never skipped.
- Reports may come from specialist, dual or unified judge modes: criteria are matched by
  id across all reports, not by which judge produced them.
"""

import re
from collections.abc import Sequence

from bedtime.pipeline.audience import LengthSpec, profile_length
from bedtime.pipeline.criteria import CORE_CRITERIA, CRITERIA, expected_criteria
from bedtime.models import (
    DEFAULT_PROFILE,
    AudienceProfile,
    CriterionResult,
    EvaluationReport,
    JudgeReport,
    RevisionBrief,
    RevisionChange,
    SafetyStatus,
    StoryCandidate,
)

_TRANSLATE = str.maketrans(
    {"‘": "'", "’": "'", "“": '"', "”": '"', "–": "-", "—": "-"}
)
_SAFETY_RANK: dict[SafetyStatus, int] = {"pass": 0, "unknown": 1, "fail": 2}


def normalize(text: str) -> str:
    """Lowercase, unify quote and dash characters, collapse whitespace."""
    return " ".join(text.translate(_TRANSLATE).lower().split())


def excerpt_in_story(excerpt: str, story: str) -> bool:
    """Whether a judge's quoted excerpt really appears in the story.

    Matching is normalized (case, quotes, whitespace). A quote with ellipses is split into
    fragments and every fragment must appear.
    """
    return _excerpt_in(excerpt, normalize(story))


def _excerpt_in(excerpt: str, haystack: str) -> bool:
    """``excerpt_in_story`` against a story already passed through ``normalize``."""
    fragments = [f.strip(" .,;:!?\"'") for f in re.split(r"\.\.\.|…", normalize(excerpt))]
    fragments = [f for f in fragments if f]
    return bool(fragments) and all(f in haystack for f in fragments)


def _grounded(result: CriterionResult, haystack: str) -> bool:
    """``haystack`` is the story already passed through ``normalize``."""
    if result.evidence_type != "excerpt":
        return True
    return bool(result.evidence) and _excerpt_in(result.evidence or "", haystack)


def aggregate(
    candidate: StoryCandidate,
    reports: Sequence[JudgeReport],
    *,
    adaptive_keys: Sequence[str] = (),
    audience_profile: AudienceProfile = DEFAULT_PROFILE,
    drop_ungrounded: bool = False,
    allow_degraded: bool = False,
    guard_issues: Sequence[str] = (),
    length: LengthSpec | None = None,
) -> EvaluationReport:
    """Combine judge reports into a deterministic evaluation of one candidate.

    ``drop_ungrounded=False`` is the first pass: unverifiable quality issues are listed in
    ``ungrounded`` for the runner to re-ask. ``True`` is the final pass after that re-ask:
    they are discarded (neither scored nor targeted) and listed in ``discarded``.
    ``allow_degraded=True`` tolerates missing non-safety judging (see module docstring).
    """
    errors: list[str] = []
    missing: list[str] = []
    ungrounded: list[str] = []
    discarded: list[str] = []
    disagreements: list[str] = []
    scores: dict[str, int] = {}
    critical: list[str] = []
    targets: list[str] = []
    haystack = normalize(candidate.story)
    words = candidate.word_count

    # Safety: only an explicit pass counts. No safety report at all means unknown.
    statuses = [r.safety_status for r in reports if r.safety_status is not None]
    safety: SafetyStatus = max(statuses, key=lambda s: _SAFETY_RANK[s]) if statuses else "unknown"
    violations = [v for r in reports for v in r.violations]
    if violations and safety == "pass":
        safety = "fail"
    for v in violations:
        if v.evidence_type == "excerpt" and not _excerpt_in(v.evidence or "", haystack):
            ungrounded.append(f"violation:{v.category}")  # never discarded: fail closed

    # Quality criteria, matched by id across all reports.
    expected = [cid for judge in CORE_CRITERIA for cid in expected_criteria(judge, adaptive_keys)]
    returned: dict[str, CriterionResult] = {}
    for r in reports:
        for res in r.criteria:
            if res.criterion not in CRITERIA:
                errors.append(f"{r.judge_id}: unknown criterion id '{res.criterion}'")
            elif res.criterion not in expected:
                errors.append(f"{r.judge_id}: unexpected criterion id '{res.criterion}'")
            else:
                returned[res.criterion] = res

    for cid in expected:
        spec = CRITERIA[cid]
        result = returned.get(cid)
        if result is None or (not result.applicable and not spec.na_allowed):
            missing.append(cid)
            continue
        if not result.applicable or result.score is None:
            continue
        if not _grounded(result, haystack):
            if drop_ungrounded:
                discarded.append(cid)
                continue
            ungrounded.append(cid)
        scores[cid] = result.score
        below = result.score < spec.threshold
        if below:
            (critical if spec.critical else targets).append(cid)
        if result.requires_revision != below:
            disagreements.append(cid)

    # Length is enforced in Python, not requested of the model.
    rule = length or profile_length(audience_profile)
    length_state = rule.status(words)
    strict_violation = rule.strict_violated(length_state)
    if length_state != "ok":
        targets.append("length")

    blocking_missing = [
        c for c in missing if CRITERIA[c].critical and (CRITERIA[c].owner == "child" or not allow_degraded)
    ]
    degraded = allow_degraded and any(CRITERIA[c].owner != "child" for c in missing)
    child_blocked = any(CRITERIA[c].owner == "child" for c in (*missing, *critical))
    eligible = safety == "pass" and not critical and not blocking_missing and not guard_issues and not strict_violation
    revision_targets = (
        (["safety"] if safety == "fail" else []) + (["output_guard"] if guard_issues else []) + critical + targets
    )
    servable = safety == "pass" and not guard_issues and not child_blocked and not strict_violation
    meets_all = eligible and not targets and not missing
    return EvaluationReport(
        candidate_id=candidate.candidate_id,
        safety_status=safety,
        scores=scores,
        critical_failures=critical,
        revision_targets=revision_targets,
        missing=missing,
        ungrounded=ungrounded,
        discarded=discarded,
        errors=errors,
        advisory_disagreements=disagreements,
        word_count=words,
        length_status=length_state,
        length_strict_violation=strict_violation,
        eligible=eligible,
        servable=servable,
        meets_all_thresholds=meets_all,
        degraded=degraded,
        guard_issues=list(guard_issues),
        decision="accept" if meets_all else "revise",
    )


def _guard_instruction(issue: str) -> str:
    """The reviser instruction for one deterministic guard issue."""
    kind, _, detail = issue.partition(":")
    if kind == "missing_requested_character":
        return f"Include {detail}, whom the request names, as an active character in the story."
    if kind == "protagonist_missing_from_ending":
        return f"Keep {detail} present and called by the same name through to the ending; do not rename the protagonist."
    return (
        "Write only the story. Remove any text that repeats instructions, policies, or "
        f"formatting artifacts (detected: {issue})."
    )


def build_revision_brief(
    candidate: StoryCandidate,
    reports: Sequence[JudgeReport],
    evaluation: EvaluationReport,
    *,
    audience_profile: AudienceProfile = DEFAULT_PROFILE,
    length: LengthSpec | None = None,
) -> RevisionBrief:
    """Turn an evaluation into the consolidated instructions the reviser receives.

    Only grounded issues are included, so the reviser never chases a phantom problem.
    """
    changes: list[RevisionChange] = []
    haystack = normalize(candidate.story)
    if evaluation.safety_status == "fail":
        for report in reports:
            for v in report.violations:
                changes.append(
                    RevisionChange(
                        criterion="safety",
                        instruction=f"Remove or rework the content behind this violation: {v.category}.",
                        evidence=v.evidence,
                    )
                )
    seen: set[str] = set()
    for report in reports:
        for r in report.criteria:
            if r.criterion not in evaluation.revision_targets or r.criterion in seen:
                continue
            if r.score is None or not _grounded(r, haystack):
                continue
            instruction = r.revision_instruction or (f"Improve {r.criterion}: {r.issue}" if r.issue else None)
            if instruction:
                seen.add(r.criterion)
                changes.append(
                    RevisionChange(
                        criterion=r.criterion,
                        instruction=instruction,
                        evidence=r.evidence if r.evidence_type == "excerpt" else None,
                    )
                )
    for issue in evaluation.guard_issues:
        changes.append(RevisionChange(criterion="output_guard", instruction=_guard_instruction(issue)))
    if evaluation.length_status != "ok":
        rule = length or profile_length(audience_profile)
        verb = "Expand" if evaluation.length_status == "too_short" else "Shorten"
        if evaluation.length_strict_violation:
            instruction = (
                f"{verb} the story to {rule.describe()}. This is a hard limit set by the user and the story "
                f"is currently {evaluation.word_count} words, so it must change."
            )
        else:
            instruction = f"{verb} the story to roughly {rule.describe()} (it is currently {evaluation.word_count})."
        changes.append(RevisionChange(criterion="length", instruction=instruction))
    strengths = [s for r in reports for s in r.strengths]
    kept = list(dict.fromkeys(strengths))
    return RevisionBrief(candidate_id=candidate.candidate_id, changes=changes, preserve=kept)
