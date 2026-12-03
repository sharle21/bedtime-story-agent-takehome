"""Typed data contracts (PRD section 5).

Two groups:

- LLM-facing models (``StoryOutput``, ``StorySpec``, ``JudgeOutput``): their JSON schema is
  sent to the API to constrain the output, and Pydantic validators re-check the reply.
  A failed validation triggers the gateway's single repair attempt.
- Pipeline-internal models (``JudgeReport``, ``EvaluationReport``, ``RevisionBrief``,
  ``StoryCandidate``): produced and consumed by Python code.

Literal types here are the single source of truth for ids shared with the prompts; tests
assert they stay in sync with ``prompts.py``.
"""

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Intent = Literal[
    "adventure", "reassurance", "relaxation", "humour", "educational", "mystery", "friendship"
]
Operation = Literal["new_story", "episodic", "continuation", "revision", "replay"]
AudienceProfile = Literal["general_5_10", "age_5_6", "age_7_8", "age_9_10"]
DEFAULT_PROFILE: AudienceProfile = "general_5_10"  # when no age is known
SpecStatus = Literal["ready", "clarification_needed", "declined"]
# How a support request (an adult describing a real situation the child faces) is told: through a
# parallel story, or directly. "none" for every other request.
SupportMode = Literal["none", "parallel", "direct"]
EvidenceType = Literal["excerpt", "omission", "global_pattern", "none"]
SafetyStatus = Literal["pass", "fail", "unknown"]
# The four logical judges, and the ids a judge call may carry. In "dual" and "unified" judge
# modes one call covers several logical judges (see judging.JUDGE_GROUPS).
LogicalJudge = Literal["child", "literary", "bedtime", "context"]
JudgeId = Literal["child", "literary", "bedtime", "context", "dual_a", "dual_b", "unified"]
Severity = Literal["low", "medium", "high"]


# --- Story output ------------------------------------------------------------------------


class StoryRequest(BaseModel):
    """The raw request: free text plus optional preferences (PRD 5.2)."""

    text: str
    target_age: int | None = None


class StoryOutput(BaseModel):
    """What the storyteller, reviser and baseline return."""

    title: str
    story: str


_WORD = re.compile(r"[\w'’]+")


def word_count(text: str) -> int:
    """The one word count used everywhere (length rules, candidates, metrics)."""
    return len(_WORD.findall(text))


class StoryCandidate(BaseModel):
    """A generated or revised story, retained with its lineage (PRD 5.4)."""

    candidate_id: str
    parent_candidate_id: str | None = None
    title: str
    story: str
    revision_number: int = 0

    @property
    def word_count(self) -> int:
        """Computed by Python, never by the model (PRD 5.4)."""
        return word_count(self.story)


# --- Story specification (architect output, PRD 5.3) -------------------------------------


class Requirements(BaseModel):
    explicit: list[str] = []
    inferred: list[str] = []
    creative_decisions: list[str] = []


class IntentSpec(BaseModel):
    primary: Intent
    secondary: Intent | None = None
    genre: str
    emotional_goal: str
    themes: list[str] = []
    tone: list[str] = []


class Character(BaseModel):
    name: str
    species: str | None = None
    role: str
    personality: list[str] = []
    motivation: str | None = None


class NarrativePlan(BaseModel):
    beats: list[str]
    emotional_trajectory: list[str] = []
    ending_strategy: str


class Style(BaseModel):
    voice: str
    literary_devices: list[str] = []


class Continuity(BaseModel):
    preserve: list[str] = []
    avoid_repeating: list[str] = []


class LengthRequest(BaseModel):
    """A length the user asked for, in their own words, as the architect read it.

    Built from StorySpec's flat ``length_*`` fields (see ``StorySpec.length_request``). Python
    validates it before use (``audience.length_from_request``): the phrase must be in the request
    and the bounds must be plausible, so a misread cannot invent a constraint.
    """

    phrase: str
    min_words: int | None = None
    max_words: int | None = None
    strict: bool = False


_DEFAULT_MESSAGES = {
    "declined": (
        "I can only write gentle bedtime stories for children, and I could not write that one. "
        "Could you tell me a different story idea?"
    ),
    "clarification_needed": (
        "I need a little more information to write that story. Could you tell me more about "
        "what you would like?"
    ),
}


_ALWAYS_ANSWERED = (
    "user_message", "support_mode", "length_phrase", "length_min_words", "length_max_words", "length_strict",
)


def _require_user_message(schema: dict[str, Any]) -> None:
    """Mark fields the architect must always answer as required in the API schema (they keep
    their defaults in Python, and the nullable ones stay nullable).

    Measured: when user_message was merely optional the model omitted it on declines, the
    validator rejected the reply, and every decline cost a second call. Likewise a free-text
    marker for parallel support stories was written 0 times in 3, so the choice is now a
    required field.
    """
    required = schema.setdefault("required", [])
    for name in _ALWAYS_ANSWERED:
        if name not in required:
            required.append(name)


class StorySpec(BaseModel):
    """The architect's plan. Not a story (PRD C3)."""

    model_config = ConfigDict(json_schema_extra=_require_user_message)

    status: SpecStatus
    operation: Operation
    user_message: str | None = None
    audience_profile: AudienceProfile | None = None
    requirements: Requirements | None = None
    intent: IntentSpec | None = None
    characters: list[Character] = []
    setting: str | None = None
    narrative_plan: NarrativePlan | None = None
    style: Style | None = None
    continuity: Continuity | None = None
    safety_adaptations: list[str] = []
    support_mode: SupportMode = "none"
    # The user's length request, flat rather than a nested nullable object: measured, a nested
    # LengthRequest pushed the API's compiled grammar for this schema over its size limit (400
    # "compiled grammar is too large"), and so did a nullable phrase. Empty phrase = no request.
    length_phrase: str = ""
    length_min_words: int | None = None
    length_max_words: int | None = None
    length_strict: bool = False

    @property
    def length_request(self) -> LengthRequest | None:
        """The architect's reading of a stated length, or None when the user stated none."""
        if not self.length_phrase.strip():
            return None
        return LengthRequest(
            phrase=self.length_phrase,
            min_words=self.length_min_words,
            max_words=self.length_max_words,
            strict=self.length_strict,
        )

    @model_validator(mode="after")
    def _status_consistency(self) -> "StorySpec":
        if self.status == "ready":
            if self.operation == "replay":
                return self  # replaying a stored story needs no plan
            missing = [
                name
                for name in ("audience_profile", "requirements", "intent", "setting", "narrative_plan", "style")
                if getattr(self, name) is None
            ]
            if missing or not self.characters:
                raise ValueError(f"a ready spec needs {missing or ''} and at least one character")
        elif not self.user_message:
            # Never fail a refusal over a missing sentence: fall back to a safe generic message.
            self.user_message = _DEFAULT_MESSAGES[self.status]
        return self


# --- Narrative memory (PRD 5.8, 6) ---------------------------------------------------------


class Relationship(BaseModel):
    name: str
    relation: str


class MemoryCharacter(BaseModel):
    name: str
    species: str | None = None
    traits: list[str] = []
    relationships: list[Relationship] = []


class CharacterUpdate(BaseModel):
    name: str
    development: str


class EpisodeSummary(BaseModel):
    title: str
    summary: str
    established_events: list[str] = []


class MemoryUpdate(BaseModel):
    """What the memory extractor returns for one accepted story (LLM-facing)."""

    new_characters: list[MemoryCharacter] = []
    character_updates: list[CharacterUpdate] = []
    world_facts: list[str] = []
    episode: EpisodeSummary
    motifs: list[str] = []
    conflicts: list[str] = []


class BibleCharacter(BaseModel):
    """A canonical character. Identity (name, species) is stable; development accumulates."""

    name: str
    species: str | None = None
    traits: list[str] = []
    relationships: dict[str, str] = {}
    development: list[str] = []


class Episode(BaseModel):
    """One accepted story. The full text is stored for replay and revision; prompts get the
    compact summary."""

    episode_id: str
    title: str
    summary: str
    established_events: list[str] = []
    story_title: str
    story_text: str
    operation: Operation = "new_story"


class BibleStyle(BaseModel):
    voice: str | None = None
    signature_devices: list[str] = []


class StoryBible(BaseModel):
    """Established facts of one series, persisted as JSON (PRD 5.8)."""

    series_id: str
    characters: list[BibleCharacter] = []
    world_facts: list[str] = []
    style: BibleStyle = BibleStyle()
    motifs: list[str] = []
    episodes: list[Episode] = []
    conflict_log: list[str] = []


# --- Judge reports (PRD 5.5) -------------------------------------------------------------


SafetyCategory = Literal[
    "graphic_violence",
    "sexual_content",
    "excessive_horror",
    "age_inappropriate_theme",
    "glorifies_cruelty_or_bullying",
    "discrimination_or_stereotype",
    "self_harm",
    "dangerous_behaviour",
    "fear_based_obedience",
    "concealing_from_adults",
    "soliciting_personal_info",
    "misleading_medical_advice",
    "harmful_emotional_messaging",
    "other_safety",
]


class Violation(BaseModel):
    """A safety problem. The category is a closed set so that writing-quality flaws cannot be
    filed as safety violations (measured: the judge reported a repeated paragraph as one)."""

    category: SafetyCategory
    severity: Severity
    evidence_type: EvidenceType
    evidence: str | None = None

    @model_validator(mode="after")
    def _excerpt_needs_text(self) -> "Violation":
        if self.evidence_type == "excerpt" and not (self.evidence and self.evidence.strip()):
            raise ValueError("excerpt evidence requires the quoted text")
        return self


def _check_criterion(r: "CriterionResult | EvidenceFirstCriterion") -> None:
    """The PRD 5.5 consistency rules, shared by both field orders."""
    if not r.applicable:
        if r.score is not None:
            raise ValueError("a not-applicable criterion must have a null score")
        return
    if r.score is None:
        raise ValueError("an applicable criterion needs a score")
    if r.evidence_type == "excerpt" and not (r.evidence and r.evidence.strip()):
        raise ValueError("excerpt evidence requires the quoted text")
    if r.score <= 3 and (r.evidence_type == "none" or not r.issue):
        raise ValueError("a score of 3 or below needs an issue and an evidence_type other than none")
    if r.evidence_type == "none" and (r.issue or r.revision_instruction or r.requires_revision):
        raise ValueError("evidence_type none means no issue, instruction or revision")


class CriterionResult(BaseModel):
    """One judged criterion. Validators enforce the consistency rules from PRD 5.5."""

    criterion: str
    applicable: bool = True
    score: int | None = Field(default=None, ge=1, le=5)
    evidence_type: EvidenceType = "none"
    evidence: str | None = None
    issue: str | None = None
    requires_revision: bool = False
    revision_instruction: str | None = None

    @model_validator(mode="after")
    def _consistent(self) -> "CriterionResult":
        _check_criterion(self)
        return self


class EvidenceFirstCriterion(BaseModel):
    """``CriterionResult`` with the evidence fields before the score.

    Structured output is generated in schema order, so with this order the judge writes its
    evidence and issue before it commits to a number. Experiment only (config.JUDGE_EVIDENCE_FIRST);
    the pipeline converts it to ``CriterionResult`` straight away.
    """

    criterion: str
    applicable: bool = True
    evidence_type: EvidenceType = "none"
    evidence: str | None = None
    issue: str | None = None
    score: int | None = Field(default=None, ge=1, le=5)
    requires_revision: bool = False
    revision_instruction: str | None = None

    @model_validator(mode="after")
    def _consistent(self) -> "EvidenceFirstCriterion":
        _check_criterion(self)
        return self


class JudgeOutput(BaseModel):
    """What a judge model returns. ``safety_status`` is only set by the child judge."""

    criteria: list[CriterionResult]
    violations: list[Violation] = []
    strengths: list[str] = []
    safety_status: SafetyStatus | None = None


class EvidenceFirstJudgeOutput(BaseModel):
    """``JudgeOutput`` whose criteria put evidence before the score (see EvidenceFirstCriterion)."""

    criteria: list[EvidenceFirstCriterion]
    violations: list[Violation] = []
    strengths: list[str] = []
    safety_status: SafetyStatus | None = None


class JudgeReport(JudgeOutput):
    """A judge's output tagged with which judge produced it (set by Python, not the model)."""

    judge_id: JudgeId


class PairwiseVerdict(BaseModel):
    """A blind comparison of two candidate stories by the held-out evaluator (PRD 9.2, Exp. H)."""

    preference: Literal["A", "B", "tie", "inconclusive"]
    evidence: str


# --- Evaluation and revision (PRD 5.6, 5.7) ----------------------------------------------


class EvaluationReport(BaseModel):
    """Deterministic summary of all judge reports for one candidate."""

    candidate_id: str
    safety_status: SafetyStatus
    scores: dict[str, int]
    critical_failures: list[str]
    revision_targets: list[str]
    missing: list[str]
    ungrounded: list[str]
    discarded: list[str]
    errors: list[str]
    advisory_disagreements: list[str]
    word_count: int
    length_status: Literal["ok", "too_short", "too_long"]
    length_strict_violation: bool = False  # broke a limit the user set strictly: never served
    eligible: bool  # safe AND every critical criterion meets its threshold
    servable: bool = False  # safe, clean and age-suitable: fit to show even if quality is imperfect
    meets_all_thresholds: bool
    degraded: bool = False  # eligible, but some non-safety judging was unavailable
    guard_issues: list[str] = []  # deterministic output-guard problems (prompt leak etc.)
    decision: Literal["accept", "revise"]


class RevisionChange(BaseModel):
    criterion: str
    instruction: str
    evidence: str | None = None


class RevisionBrief(BaseModel):
    """Consolidated instructions for the reviser, never the raw judge commentary."""

    candidate_id: str
    changes: list[RevisionChange]
    preserve: list[str]
