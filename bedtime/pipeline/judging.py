"""C5 Specialist evaluation panel: runs the judges and applies the aggregator (PRD section 3).

Judge calls run in parallel threads, so a round costs one hop (the slowest judge). The mode
decides how many calls cover the four logical judges:

- specialist: 4 calls (child, literary, bedtime, context)
- dual: 2 calls (child + bedtime "suitability", literary + context "quality and fit")
- unified: 1 call

If a judge call fails (timeout, invalid or truncated output) its criteria are simply
missing; the aggregator then fails closed on safety but can degrade on quality
(PRD 9.4, 12.1). Judges whose quoted evidence is not in the story are re-asked once.
"""

from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from bedtime import config
from bedtime.config import Component, JudgeMode
from bedtime.pipeline.criteria import CRITERIA
from bedtime.pipeline.audience import LengthSpec
from bedtime.gateway.deadline import Deadline
from bedtime.pipeline.evaluation import aggregate
from bedtime.gateway.llm import Gateway, LLMError
from bedtime.models import (
    EvaluationReport,
    EvidenceFirstJudgeOutput,
    JudgeId,
    JudgeOutput,
    JudgeReport,
    LogicalJudge,
    StoryCandidate,
    StorySpec,
)
from bedtime.prompt_builder import build_judge

JUDGE_GROUPS: dict[JudgeMode, dict[JudgeId, tuple[LogicalJudge, ...]]] = {
    "specialist": {
        "child": ("child",),
        "literary": ("literary",),
        "bedtime": ("bedtime",),
        "context": ("context",),
    },
    "dual": {"dual_a": ("child", "bedtime"), "dual_b": ("literary", "context")},
    "unified": {"unified": ("child", "literary", "bedtime", "context")},
}


def group_for(mode: JudgeMode, judge: LogicalJudge) -> JudgeId:
    """The judge-call id that covers a logical judge in the given mode."""
    for group_id, members in JUDGE_GROUPS[mode].items():
        if judge in members:
            return group_id
    raise KeyError(judge)


def judge_schema(evidence_first: bool) -> type[JudgeOutput] | type[EvidenceFirstJudgeOutput]:
    """The output schema the judges are asked for (both convert to the same JudgeReport)."""
    return EvidenceFirstJudgeOutput if evidence_first else JudgeOutput


def run_judges(
    gateway: Gateway,
    candidate: StoryCandidate,
    spec: StorySpec,
    request_text: str,
    *,
    mode: JudgeMode,
    adaptive_keys: Sequence[str] = (),
    memory: dict[str, Any] | None = None,
    deadline: Deadline | None = None,
    only: Sequence[JudgeId] | None = None,
    problems: dict[JudgeId, str] | None = None,
    few_shot: bool = True,
    evidence_first: bool = config.JUDGE_EVIDENCE_FIRST,
) -> tuple[dict[JudgeId, JudgeReport], dict[JudgeId, str]]:
    """Run the judge calls of ``mode`` in parallel. Returns (reports, failures) by group id."""
    schema = judge_schema(evidence_first)
    groups = {g: m for g, m in JUDGE_GROUPS[mode].items() if only is None or g in only}

    def one(item: tuple[JudgeId, tuple[LogicalJudge, ...]]) -> tuple[JudgeId, JudgeReport | str]:
        group_id, members = item
        pair = build_judge(
            members,
            candidate=candidate,
            spec=spec,
            request_text=request_text,
            adaptive_keys=adaptive_keys,
            memory=memory,
            few_shot=few_shot,
            problems=(problems or {}).get(group_id),
        )
        try:
            out = gateway.call_json(
                Component.JUDGE,
                pair.system,
                pair.user,
                schema,
                deadline=deadline,
                max_tokens=config.JUDGE_MAX_TOKENS[mode],
            )
        except LLMError as exc:
            return group_id, str(exc)
        return group_id, JudgeReport(judge_id=group_id, **out.model_dump())

    with ThreadPoolExecutor(max_workers=max(len(groups), 1)) as pool:
        results = list(pool.map(one, groups.items()))
    reports = {gid: r for gid, r in results if isinstance(r, JudgeReport)}
    failures = {gid: r for gid, r in results if isinstance(r, str)}
    return reports, failures


def evaluate_candidate(
    gateway: Gateway,
    candidate: StoryCandidate,
    spec: StorySpec,
    request_text: str,
    *,
    mode: JudgeMode,
    adaptive_keys: Sequence[str] = (),
    memory: dict[str, Any] | None = None,
    deadline: Deadline | None = None,
    few_shot: bool = True,
    guard_issues: Sequence[str] = (),
    safety_only: bool = False,
    length: LengthSpec | None = None,
    evidence_first: bool = config.JUDGE_EVIDENCE_FIRST,
) -> tuple[EvaluationReport, list[JudgeReport], dict[JudgeId, str]]:
    """Judge a candidate and aggregate. Returns (evaluation, reports, failures).

    Round 1: all judge calls in parallel. If any quoted excerpt is not in the story, only the
    judges involved are re-asked once (round 2), then unverifiable quality issues are
    discarded. A failed judge never blocks the request on its own: the aggregator degrades
    when safety passed, and fails closed when it did not.
    """
    assert spec.audience_profile is not None
    common: dict[str, Any] = dict(
        mode=mode, adaptive_keys=adaptive_keys, memory=memory, deadline=deadline, few_shot=few_shot,
        evidence_first=evidence_first,
    )
    only = [group_for(mode, "child")] if safety_only else None
    reports, failures = run_judges(gateway, candidate, spec, request_text, only=only, **common)
    kwargs: dict[str, Any] = dict(
        adaptive_keys=adaptive_keys, audience_profile=spec.audience_profile, guard_issues=guard_issues,
        length=length,
    )

    def degraded_ok() -> bool:
        return safety_only or bool(failures) or (deadline is not None and deadline.expired())

    evaluation = aggregate(candidate, list(reports.values()), allow_degraded=degraded_ok(), **kwargs)
    if evaluation.ungrounded and not (deadline is not None and deadline.expired()):
        redo: dict[JudgeId, str] = {}
        for item in evaluation.ungrounded:
            owner: LogicalJudge = "child" if item.startswith("violation:") else CRITERIA[item].owner
            redo[group_for(mode, owner)] = (
                "Your previous report quoted text that does not appear in the story "
                f"(item: {item}). Quote exactly from the story, or use omission or global_pattern."
            )
        new_reports, new_failures = run_judges(
            gateway, candidate, spec, request_text, only=list(redo), problems=redo, **common
        )
        reports.update(new_reports)  # a failed re-ask keeps the original report
        failures.update(new_failures)
        evaluation = aggregate(
            candidate, list(reports.values()), drop_ungrounded=True, allow_degraded=degraded_ok(), **kwargs
        )
    return evaluation, list(reports.values()), failures
