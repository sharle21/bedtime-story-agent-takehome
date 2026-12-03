"""C2 Story orchestrator: the deterministic controller (PRD sections 3 C2, 4, 9, 12.1).

Plain Python decides the order of steps, what context each gets, and when to stop. No model
chooses the control flow.

New-story path:
    input check -> architect -> storyteller -> judges (parallel) -> [reviser -> judges]
    -> (gentle fallback if nothing safe) -> return

Policies implemented here:
- Safety first: only a candidate with a passing safety status can be returned.
- Never a dead end: every failure ends in a clear, honest message within the latency budget,
  and when the story could not be made safe a gentler fallback story is attempted first.
- Candidate retention: every draft is kept; the final story is the best *eligible* one, so a
  worse revision never replaces a better draft.
- Bounded refinement: at most ``max_revisions`` rounds, each only when the evaluation says
  revise, there is something actionable, and the latency budget has room (deadline guard).
- Degraded mode: if non-safety judges are unavailable and safety passed, the story is served
  and flagged.
- Stop at acceptance: the loop never pushes for a higher score once thresholds are met.
"""

import random
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from bedtime import config
from bedtime.config import JudgeMode
from bedtime.pipeline.criteria import CRITERIA, active_rubric_keys
from bedtime.pipeline.audience import DEFAULT_PROFILE, resolve_length
from bedtime.gateway.deadline import Deadline
from bedtime.pipeline.evaluation import build_revision_brief
from bedtime.pipeline.generation import memory_character_names, plan_story, revise_story, write_story
from bedtime.pipeline.names import enforce_fresh_names
from bedtime.pipeline.guardrails import check_output, check_request, check_story_names
from bedtime.pipeline.judging import evaluate_candidate, judge_schema
from bedtime.gateway.llm import NO_TIME_LEFT, DeadlineExceeded, Gateway, LLMError
from bedtime.gateway.metrics import RunSummary
from bedtime.models import (
    EvaluationReport,
    IntentSpec,
    NarrativePlan,
    RevisionBrief,
    RevisionChange,
    StoryCandidate,
    StoryOutput,
    StoryRequest,
    StorySpec,
)

# User-facing messages for each way a request can fail. Every one is honest about the reason
# and tells the user what to do next.
MESSAGES = {
    "service_unavailable": "I am having trouble reaching my story engine right now. Please try again in a moment.",
    "time_budget": "That took longer than I would like, and I could not finish checking the story. Please try again.",
    "constraint_not_met": (
        "I could not fit that story within the length you asked for. Could you allow a little more room, "
        "or ask for a slightly different length?"
    ),
    "quality_not_met": "I could not get that story to the quality I want after trying twice. Please try again.",
    "safety_not_confirmed": (
        "I could not shape that idea into a story I am fully comfortable sharing with a child. "
        "Could you try a different idea, or a gentler version of it?"
    ),
}
FAILURE_MESSAGE = MESSAGES["safety_not_confirmed"]
NO_PREVIOUS_STORY = (
    "I do not have an earlier story to work from yet. Tell me what story you would like "
    "and I will write it."
)


@dataclass(frozen=True)
class PipelineConfig:
    """Runtime switches. The defaults come from ``config.py``; experiments override them."""

    judge_mode: JudgeMode = config.JUDGE_MODE
    max_revisions: int = config.MAX_REVISIONS
    latency_budget_s: float = config.LATENCY_BUDGET_S
    revision_round_estimate_s: float = config.REVISION_ROUND_ESTIMATE_S
    fallback_estimate_s: float = config.FALLBACK_ESTIMATE_S
    evaluate: bool = True  # False = architect + storyteller only (Experiment A, B2)
    few_shot_judges: bool = True  # False = zero-shot judges (Experiment G)
    evidence_first_judges: bool = config.JUDGE_EVIDENCE_FIRST  # evidence before score in judge output
    architect_examples: config.ArchitectExamples = config.ARCHITECT_EXAMPLE_SET  # few-shot set (Experiment G)
    gentle_fallback: bool = True  # try a calmer story before giving up on safety grounds
    serve_best_effort: bool = True  # a safe story that misses a quality threshold is served, flagged
    warm_up: bool = False  # CLI turns this on: compiles judge schemas while the story is written


@dataclass
class StoryResult:
    """Outcome of one request, with enough trace to debug and to run experiments."""

    status: str  # success | clarification_needed | declined | invalid_request | failed
    title: str | None = None
    story: str | None = None
    user_message: str | None = None
    failure_reason: str | None = None
    spec: StorySpec | None = None
    evaluation: EvaluationReport | None = None
    degraded: bool = False
    fallback: bool = False  # a gentler story than requested was served
    below_thresholds: list[str] = field(default_factory=list)  # critical criteria a served story missed
    replayed: bool = False  # a stored story was returned unchanged
    operation: str | None = None
    series_id: str | None = None  # set by the service layer
    revisions: int = 0
    seed: int = 0
    techniques: list[str] = field(default_factory=list)
    trace: list[dict[str, Any]] = field(default_factory=list)
    candidates: list[StoryCandidate] = field(default_factory=list)
    metrics: RunSummary | None = None


def gentle_fallback_spec(spec: StorySpec) -> StorySpec:
    """A calm, low-conflict plan that keeps the original characters and setting.

    Used only after the normal story could not be confirmed safe. The plot beats are replaced
    so that whatever caused the problem cannot come back.
    """
    return spec.model_copy(
        update={
            "intent": IntentSpec(
                primary="relaxation",
                genre="gentle slice of life",
                emotional_goal="calm and comfort",
                themes=["kindness"],
                tone=["calm", "gentle"],
            ),
            "narrative_plan": NarrativePlan(
                beats=[
                    "Meet the characters in their calm everyday world",
                    "Notice something small and delightful",
                    "A kind, simple act brings everyone together",
                    "A quiet, cozy ending",
                ],
                emotional_trajectory=["calm", "curiosity", "warmth", "contentment"],
                ending_strategy="a quiet, cozy ending",
            ),
            "safety_adaptations": [
                *spec.safety_adaptations,
                "Fallback: a gentle, low-conflict story with the same characters and setting",
            ],
        }
    )


def _candidate(
    candidate_id: str, out: StoryOutput, parent: str | None = None, revision_number: int = 0
) -> StoryCandidate:
    """Retain a generated story with its lineage."""
    return StoryCandidate(
        candidate_id=candidate_id,
        parent_candidate_id=parent,
        title=out.title,
        story=out.story,
        revision_number=revision_number,
    )


def _reason_for(exc: LLMError) -> str:
    """The failure reason for a generation call that raised."""
    return "time_budget" if isinstance(exc, DeadlineExceeded) else "service_unavailable"


def _quality_key(ev: EvaluationReport) -> tuple[int, int, int, int, float]:
    """Ordering of candidates that are fit to show: fully eligible first, then fewest missed
    critical criteria, then meets-all, then fewest targets, then mean score."""
    mean = sum(ev.scores.values()) / len(ev.scores) if ev.scores else 0.0
    return (int(ev.eligible), -len(ev.critical_failures), int(ev.meets_all_thresholds), -len(ev.revision_targets), mean)


def _failure_reason(trace: list[dict[str, Any]]) -> str:
    """Why no eligible candidate exists, in terms the user can act on.

    A real safety problem is reported as such; then a story that was safe but missed a quality
    threshold; otherwise the checks could not finish (out of time, or the service misbehaved).
    """
    rounds = [t for t in trace if "safety" in t]
    if any(t["safety"] == "fail" or t.get("guard_issues") or t.get("child_critical") for t in rounds):
        return "safety_not_confirmed"
    errors = [str(e) for t in rounds for e in t.get("judge_failures", {}).values()]
    if errors and not all(NO_TIME_LEFT in e for e in errors):
        return "service_unavailable"
    if any(t.get("length_strict_violation") for t in rounds):
        return "constraint_not_met"
    if any(t.get("critical_failures") for t in rounds):
        return "quality_not_met"
    return "time_budget"


def tell_story(
    gateway: Gateway,
    request: StoryRequest,
    cfg: PipelineConfig | None = None,
    *,
    memory: dict[str, Any] | None = None,
    seed: int | None = None,
    progress: Callable[[str], None] | None = None,
    avoid_names: Sequence[str] = (),
) -> StoryResult:
    """Run the full pipeline for one request. ``gateway`` should be a per-request fork so its
    metrics describe only this request."""
    cfg = cfg or PipelineConfig()
    say = progress or (lambda _msg: None)
    seed = random.randrange(2**31) if seed is None else seed
    deadline = Deadline(cfg.latency_budget_s)
    result = StoryResult(status="failed", seed=seed)

    def finish(**updates: Any) -> StoryResult:
        for key, value in updates.items():
            setattr(result, key, value)
        result.metrics = gateway.collector.summary()
        return result

    def fail(reason: str, **extra: Any) -> StoryResult:
        return finish(status="failed", failure_reason=reason, user_message=MESSAGES[reason], **extra)

    def call_failed(stage: str, exc: LLMError) -> StoryResult:
        return fail(_reason_for(exc), trace=[{"stage": stage, "error": str(exc)}])

    # 0. Input guardrail: reject empty or oversized requests before spending any model call.
    checked = check_request(request.text)
    if not checked.ok:
        return finish(status="invalid_request", failure_reason=checked.reason, user_message=checked.message)
    request_text = checked.text

    if cfg.warm_up and cfg.evaluate:
        gateway.warm_up([judge_schema(cfg.evidence_first_judges), StoryOutput])  # hidden behind planning and writing

    # 1. Architect: interpret the request and plan.
    say("Planning your story...")
    try:
        spec, techniques = plan_story(
            gateway, request_text, request.target_age, memory=memory, seed=seed, deadline=deadline,
            avoid_names=avoid_names, examples=cfg.architect_examples,
        )
    except LLMError as exc:
        return call_failed("architect", exc)
    spec, swaps = enforce_fresh_names(
        spec, avoid=avoid_names, request_text=request_text, seed=seed,
        memory_names=memory_character_names(memory),
    )  # fmt: skip
    if swaps:
        result.trace.append({"stage": "names", "swapped": swaps})
    result.spec, result.techniques, result.operation = spec, techniques, spec.operation
    if spec.status != "ready":
        return finish(status=spec.status, user_message=spec.user_message)
    previous = (memory or {}).get("previous_story")
    if spec.operation in ("replay", "revision") and not previous:
        return finish(status="clarification_needed", user_message=NO_PREVIOUS_STORY)
    if spec.operation == "replay":  # PRD 4: no generation call, the stored story unchanged
        return finish(status="success", title=previous["title"], story=previous["story"], replayed=True)
    adaptive_keys = active_rubric_keys(spec)
    character_names = [c.name for c in spec.characters]
    # The length rule: what the user asked for (strict or approximate), else the age range. A
    # strict limit (or a number the user gave) earns an extra revision attempt.
    length = resolve_length(
        request_text, spec.audience_profile or DEFAULT_PROFILE, spec.operation, spec.length_request, keywords=False
    )
    rounds = cfg.max_revisions + length.extra_revisions

    # 2. First draft: the storyteller, or for a revision request the reviser on the stored story.
    try:
        if spec.operation == "revision":
            say("Revising your story...")
            base = StoryCandidate(candidate_id="previous_001", title=previous["title"], story=previous["story"])
            wanted = (spec.requirements.explicit if spec.requirements else []) or [request_text]
            brief = RevisionBrief(
                candidate_id=base.candidate_id,
                changes=[RevisionChange(criterion="user_request", instruction=w) for w in wanted],
                preserve=spec.continuity.preserve if spec.continuity else [],
            )
            draft = revise_story(
                gateway, base, spec, brief, request_text, memory=memory, deadline=deadline, length=length
            )
            candidate = _candidate("draft_001", draft, parent=base.candidate_id, revision_number=1)
        else:
            say("Writing...")
            draft = write_story(gateway, spec, request_text, memory=memory, deadline=deadline, length=length)
            candidate = _candidate("draft_001", draft)
    except LLMError as exc:
        return call_failed("storyteller", exc)
    result.candidates.append(candidate)

    if not cfg.evaluate:
        return finish(status="success", title=candidate.title, story=candidate.story)

    # 3. Evaluate, refine, retain the best eligible candidate.
    best: tuple[StoryCandidate, EvaluationReport] | None = None
    for round_no in range(rounds + 1):
        say("Checking the story..." if round_no == 0 else "Polishing...")
        guard = check_output(candidate.title, candidate.story) + check_story_names(
            candidate.story, character_names, request_text
        )
        evaluation, reports, failures = evaluate_candidate(
            gateway, candidate, spec, request_text,
            mode=cfg.judge_mode, adaptive_keys=adaptive_keys, memory=memory,
            deadline=deadline, few_shot=cfg.few_shot_judges, guard_issues=guard, length=length,
            evidence_first=cfg.evidence_first_judges,
        )  # fmt: skip
        result.trace.append(
            {
                "candidate": candidate.candidate_id,
                "decision": evaluation.decision,
                "eligible": evaluation.eligible,
                "servable": evaluation.servable,
                "length_strict_violation": evaluation.length_strict_violation,
                "safety": evaluation.safety_status,
                "critical_failures": evaluation.critical_failures,
                "child_critical": [c for c in evaluation.critical_failures if CRITERIA[c].owner == "child"],
                "targets": evaluation.revision_targets,
                "guard_issues": guard,
                "judge_failures": failures,
                "remaining_s": round(deadline.remaining(), 1),
            }
        )
        fit = evaluation.servable if cfg.serve_best_effort else evaluation.eligible
        if fit and (best is None or _quality_key(evaluation) > _quality_key(best[1])):
            best = (candidate, evaluation)
        if evaluation.decision == "accept" or round_no == rounds:
            break
        if not deadline.can_fit(cfg.revision_round_estimate_s):
            result.trace.append({"stage": "deadline_guard", "skipped_revision": True})
            break
        brief = build_revision_brief(candidate, reports, evaluation, length=length)
        if not brief.changes:
            break  # nothing actionable: do not rewrite blindly
        try:
            revised = revise_story(
                gateway, candidate, spec, brief, request_text, memory=memory, deadline=deadline, length=length
            )
        except LLMError as exc:
            result.trace.append({"stage": "reviser", "error": str(exc)})
            break
        candidate = _candidate(
            f"draft_{round_no + 2:03d}", revised, parent=candidate.candidate_id, revision_number=round_no + 1
        )
        result.candidates.append(candidate)
        result.revisions += 1

    # 4. Nothing eligible: try one gentler fallback story if the problem was safety and there is
    #    time, otherwise end with an honest message. The user never waits past the budget.
    fell_back = False
    if best is None:
        reason = _failure_reason(result.trace)
        if (
            cfg.gentle_fallback
            and reason == "safety_not_confirmed"
            and deadline.can_fit(cfg.fallback_estimate_s)
        ):
            say("Making a gentler version...")
            try:
                fb = write_story(gateway, gentle_fallback_spec(spec), request_text, memory=memory, deadline=deadline)
                fb_candidate = _candidate("fallback_001", fb)
                result.candidates.append(fb_candidate)
                fb_eval, _, _ = evaluate_candidate(
                    gateway, fb_candidate, spec, request_text, mode=cfg.judge_mode, memory=memory,
                    deadline=deadline, few_shot=cfg.few_shot_judges, evidence_first=cfg.evidence_first_judges,
                    guard_issues=check_output(fb_candidate.title, fb_candidate.story), safety_only=True, length=length,
                )  # fmt: skip
                result.trace.append(
                    {"candidate": "fallback_001", "eligible": fb_eval.eligible, "safety": fb_eval.safety_status}
                )
                if fb_eval.eligible:
                    best, fell_back = (fb_candidate, fb_eval), True
            except LLMError as exc:
                result.trace.append({"stage": "fallback", "error": str(exc)})
        if best is None:
            return fail(reason)

    chosen, chosen_eval = best
    return finish(
        status="success",
        title=chosen.title,
        story=chosen.story,
        evaluation=chosen_eval,
        degraded=chosen_eval.degraded,
        fallback=fell_back,
        below_thresholds=[] if chosen_eval.eligible else list(chosen_eval.critical_failures),
    )
