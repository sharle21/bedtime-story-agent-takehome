"""Central configuration: model identifier, per-component effort and token budgets, retry policy.

Implements PRD section 3 (C1 Model gateway: "model configuration", "effort and token
budgets configurable by task") and section 7.9 (initial model configurations).

Haiku 5.5 rejects temperature, top_p and top_k, so there is no sampling dial: creativity
is controlled through prompts, and the per-component knob is ``effort`` (reasoning depth,
speed and cost).

Keeping these numbers in one place means a tuning experiment (e.g. Experiment G, or
raising a judge's token budget after a truncated JSON response) is a one-line change
rather than a hunt through prompt-building code.
"""

from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

Effort = Literal["low", "medium", "high", "xhigh", "max"]

# The assignment email requires Claude Haiku 5.5. 
MODEL_ID = "claude-haiku-5-5"

# Gateway retry policy (PRD C1: "bounded retries for transient failures"). One retry only:
# calls normally take 2-9 s, so more retries would blow the latency budget. Retries and
# timeouts are also capped by the request's Deadline.
MAX_RETRIES = 1
REQUEST_TIMEOUT_S = 60.0  # client default; every call passes a tighter timeout
RETRY_BACKOFF_S = 1.0  # doubles each retry

# Cache the static system prompt (instructions, rubrics, examples). Measured: about 74% of pipeline input
# tokens are static, and with the marker on the system block later calls read ~11.5k architect tokens
# from cache and are billed ~120 fresh ones. Latency is unchanged. A cold, isolated request pays a small
# cache-write premium, so turn this off for one-off use. Entries expire after about 5 minutes.
PROMPT_CACHING = True

# Haiku 5.5 may spend hidden "thinking" tokens before answering (measured: up to ~640 tokens
# on a 107-word story at medium effort). That adds latency, eats the max_tokens budget and
# truncates output, so it is disabled for every component (PRD 7.11: no extended thinking).
THINKING: dict[str, str] = {"type": "disabled"}


class Component(StrEnum):
    """Every place in the pipeline that calls the model. Used as a metrics label too."""

    ARCHITECT = "architect"
    STORYTELLER = "storyteller"
    JUDGE = "judge"
    REVISER = "reviser"
    PAIRWISE = "pairwise"
    MEMORY = "memory"
    PARENT_PROMPTS = "parent_prompts"
    BASELINE = "baseline"  # B1: single strong prompt, used in Experiment A


JudgeMode = Literal["specialist", "dual", "unified"]


@dataclass(frozen=True)
class ComponentConfig:
    """Per-component call settings. Token values are ceilings, not targets."""

    effort: Effort
    max_tokens: int


# PRD section 7.9. Evaluators and extractors run at low effort for latency; the writers run
# at medium. Token ceilings come from live measurements: this model uses about 2 tokens per
# word of story (JSON-wrapped), so a 650-word story needs ~1,500, and a 5-criterion judge
# report used ~700 of the original 800, so judges get headroom.
COMPONENT_CONFIG: dict[Component, ComponentConfig] = {
    Component.ARCHITECT: ComponentConfig(effort="low", max_tokens=1200),
    Component.STORYTELLER: ComponentConfig(effort="medium", max_tokens=2400),
    Component.JUDGE: ComponentConfig(effort="low", max_tokens=1500),
    Component.REVISER: ComponentConfig(effort="medium", max_tokens=2400),
    Component.PAIRWISE: ComponentConfig(effort="low", max_tokens=400),
    Component.MEMORY: ComponentConfig(effort="low", max_tokens=800),
    Component.PARENT_PROMPTS: ComponentConfig(effort="low", max_tokens=150),
    # B1 baseline mirrors the storyteller so Experiment A compares prompts, not settings.
    Component.BASELINE: ComponentConfig(effort="medium", max_tokens=2400),
}


# Per-call timeout ceilings in seconds. Typical calls take 2-9 s; the cap exists to cut off
# rare stalls (one first-use call of a new schema took 23 s) so the single retry can run.
COMPONENT_TIMEOUT_S: dict[Component, float] = {
    Component.ARCHITECT: 20.0,
    Component.STORYTELLER: 30.0,
    Component.JUDGE: 20.0,
    Component.REVISER: 30.0,
    Component.PAIRWISE: 15.0,
    Component.MEMORY: 20.0,
    Component.PARENT_PROMPTS: 10.0,
    Component.BASELINE: 30.0,
}

# --- Pipeline policy (PRD 9, 12.1) ---------------------------------------------------------
LATENCY_BUDGET_S = 45.0  # end-to-end deadline for one request (PRD target: p95 under 45 s)
REVISION_ROUND_ESTIMATE_S = 15.0  # reviser (~7 s) + re-judge (~6 s) + margin
MAX_REVISIONS = 1  # PRD: one is the normal path; raise only if experiments justify it

# Judges per call: "specialist" = 4 parallel calls, "dual" = 2, "unified" = 1 (Experiment B).
# Fewer judges write more tokens per call, so their ceilings are higher.
JUDGE_MODE: JudgeMode = "specialist"
JUDGE_MAX_TOKENS: dict[JudgeMode, int] = {"specialist": 1500, "dual": 2400, "unified": 3600}
# Evidence-before-score field order in the judge output schema (models.EvidenceFirstCriterion).
# Off: on the defect set it detected the same 89/102 as score-first with 2/9 vs 3/9 false alarms (noise),
# but was slower (p50 5.7 s vs 4.5 s, p95 11.1 s vs 7.3 s) and had 6 judge failures vs 0 (EXPERIMENTS.md 46).
JUDGE_EVIDENCE_FIRST = False

# Which architect few-shot examples to send (prompt_builder.ARCHITECT_EXAMPLE_SETS): "full" (all 10),
# "core" (one complete plan plus the edge-case decisions), or "none". The examples are most of the
# architect's static prompt (experiments/architect_eval.py).
ArchitectExamples = Literal["full", "core", "none"]
ARCHITECT_EXAMPLE_SET: ArchitectExamples = "full"

# --- Guardrails and graceful failure (PRD 9.4) ----------------------------------------------
MAX_REQUEST_CHARS = 1500  # longer requests are rejected before any model call
FALLBACK_ESTIMATE_S = 14.0  # gentle fallback story (~7 s) plus a safety-only check (~5 s)

# --- Length handling (audience.py) ---------------------------------------------------------
LENGTH_TOLERANCE = 0.15  # slack for approximate ranges: the age profile's range and "short"/"long"
PROFILE_AIM_FRACTION = 0.75  # open requests aim 75% of the way up the age band (humans and the evaluator preferred longer stories)
APPROX_NUMBER_TOLERANCE = 0.10  # slack for "about 200 words" (a user-given number)
EXACT_COUNT_TOLERANCE = 0.05  # "exactly N words" is held to N plus or minus this fraction (strict)
READ_ALOUD_WORDS_PER_MINUTE = 130  # converts "a 2 minute story" to words
EXTRACTED_MIN_WORDS, EXTRACTED_MAX_WORDS = 20, 1500  # plausible bounds for the architect's reading of a length request
STRICT_EXTRA_REVISIONS = 1  # a strict length limit earns one more revision attempt
APPROX_NUMBER_EXTRA_REVISIONS = 1  # so does a number the user gave ("about 200 words"); still never a hard failure
