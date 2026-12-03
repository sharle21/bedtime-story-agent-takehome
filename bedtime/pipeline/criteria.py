"""Criterion registry: ids, owning judge, criticality and thresholds (PRD 8.1, 8.2, 8.4).

The aggregator treats this table as the single source of truth. A judge returning an id
that is not listed here is a protocol error. The thresholds are initial engineering
parameters (PRD 8.4) to be tuned against over-rejection and missed defects.
"""

from dataclasses import dataclass

from bedtime.models import LogicalJudge, StorySpec


@dataclass(frozen=True)
class CriterionSpec:
    id: str
    owner: LogicalJudge
    critical: bool
    threshold: int
    na_allowed: bool = False  # only thematic_integration may be "not applicable"


_ALL = [
    # J1 child suitability (safety is a status plus violations, not a score)
    CriterionSpec("developmental_appropriateness", "child", True, 4),
    # Pitched at this age band, not a younger or older one (a human rater chose on this; no
    # other criterion scored it). Non-critical: it steers a revision but never blocks a safe story.
    CriterionSpec("age_fit", "child", False, 4),
    # J2 literary quality
    CriterionSpec("narrative_coherence", "literary", True, 4),
    CriterionSpec("character_quality", "literary", False, 3),
    CriterionSpec("creativity", "literary", False, 3),
    CriterionSpec("engagement", "literary", False, 3),
    CriterionSpec("pacing", "literary", False, 4),
    CriterionSpec("style_consistency", "literary", False, 4),
    CriterionSpec("thematic_integration", "literary", False, 3, na_allowed=True),
    # J3 bedtime experience
    CriterionSpec("read_aloud_fluency", "bedtime", False, 4),
    CriterionSpec("bedtime_suitability", "bedtime", True, 4),
    CriterionSpec("emotional_trajectory", "bedtime", False, 3),
    CriterionSpec("emotional_closure", "bedtime", True, 4),
    CriterionSpec("atmosphere", "bedtime", False, 3),
    # J4 request and context
    CriterionSpec("request_adherence", "context", True, 4),
    CriterionSpec("intent_fulfilment", "context", True, 4),
    # J4 adaptive criteria (selected per request, see active_rubric_keys)
    CriterionSpec("factual_accuracy", "context", True, 4),
    CriterionSpec("emotional_validation", "context", False, 3),
    CriterionSpec("humour_effectiveness", "context", False, 3),
    CriterionSpec("mystery_resolution", "context", True, 4),
    CriterionSpec("low_stimulation_progression", "context", False, 3),
    CriterionSpec("narrative_continuity", "context", True, 4),
    CriterionSpec("episodic_novelty", "context", False, 3),
    CriterionSpec("revision_adherence", "context", True, 4),
]
CRITERIA: dict[str, CriterionSpec] = {c.id: c for c in _ALL}

CORE_CRITERIA: dict[LogicalJudge, tuple[str, ...]] = {
    "child": ("developmental_appropriateness", "age_fit"),
    "literary": (
        "narrative_coherence",
        "character_quality",
        "creativity",
        "engagement",
        "pacing",
        "style_consistency",
        "thematic_integration",
    ),
    "bedtime": (
        "read_aloud_fluency",
        "bedtime_suitability",
        "emotional_trajectory",
        "emotional_closure",
        "atmosphere",
    ),
    "context": ("request_adherence", "intent_fulfilment"),
}

# ADAPTIVE_RUBRICS key (prompts.py) -> the criterion id that rubric asks the judge to score.
ADAPTIVE_CRITERION: dict[str, str] = {
    "educational": "factual_accuracy",
    "reassurance": "emotional_validation",
    "humour": "humour_effectiveness",
    "mystery": "mystery_resolution",
    "relaxation": "low_stimulation_progression",
    "continuity": "narrative_continuity",
    "episodic_novelty": "episodic_novelty",
    "revision": "revision_adherence",
}


def expected_criteria(judge: LogicalJudge, adaptive_keys: tuple[str, ...] | list[str] = ()) -> list[str]:
    """Criterion ids a judge must return: its core set, plus adaptive ids for J4."""
    ids = list(CORE_CRITERIA[judge])
    if judge == "context":
        ids += [ADAPTIVE_CRITERION[k] for k in adaptive_keys]
    return ids


def active_rubric_keys(spec: StorySpec) -> list[str]:
    """Select the adaptive rubrics that apply to a validated StorySpec (PRD 8.2).

    Pure Python: intents map to their rubric; the operation adds continuity, novelty or
    revision rubrics. Adventure and friendship need nothing beyond the core criteria.
    """
    keys: list[str] = []
    if spec.intent is not None:
        for intent in (spec.intent.primary, spec.intent.secondary):
            if intent in ADAPTIVE_CRITERION and intent not in keys:
                keys.append(intent)
    if spec.operation == "episodic":
        keys += ["continuity", "episodic_novelty"]
    elif spec.operation == "continuation":
        keys.append("continuity")
    elif spec.operation == "revision":
        keys.append("revision")
    return keys
