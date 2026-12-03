"""Prompt builder: composes static instructions and serializes request data.

Implements PRD section 7.12 (prompt builder policies), section 6.2 (context allocation)
and section 7.11 (untrusted-data delimiting).

Two rules shape everything here:

1. ``system`` holds instructions (role, policies, rubrics, examples). The static parts come
   first so the prefix is identical across requests and cacheable.
2. Anything that varies per request (the user's text, a story, memory) is serialized into
   the ``user`` message inside clearly delimited blocks, and is never interpolated into
   the system instructions. Delimiter characters inside the data are escaped, so a request
   containing a fake closing tag cannot break out of its block.

Allocation (PRD 6.2): the safety policy goes to the architect, storyteller, reviser and the
child judge only; the storyteller never sees rubrics or thresholds; each judge sees only
its own criteria; only the selected age profile and strategies are included.
"""

import html
import inspect
import json
import random
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from bedtime import config, prompts
from bedtime.pipeline.audience import LengthSpec, profile_length, profile_for_age
from bedtime.pipeline.criteria import expected_criteria
from bedtime.models import (
    AudienceProfile,
    LogicalJudge,
    RevisionBrief,
    StoryCandidate,
    StoryOutput,
    StorySpec,
)


@dataclass(frozen=True)
class PromptPair:
    """A (system, user) message pair ready for ``Gateway.call``."""

    system: str
    user: str


# --- Generic helpers -------------------------------------------------------------------------


def clean(text: str) -> str:
    """Strip the source-code indentation from a prompt module."""
    return inspect.cleandoc(text)


def compose_system(sections: Sequence[tuple[str, str]]) -> str:
    """Join (title, body) sections into one system prompt with markdown headings."""
    return "\n\n".join(f"# {title}\n\n{clean(body)}" for title, body in sections)


def block(name: str, text: str) -> str:
    """Wrap free text in a named block, escaping <, > and & so it cannot close the block."""
    return f"<{name}>\n{html.escape(text, quote=False)}\n</{name}>"


def json_block(name: str, data: Any) -> str:
    """Wrap structured data as pretty JSON inside a named block."""
    return block(name, json.dumps(data, indent=2, ensure_ascii=False))


def render_user_message(**fields: Any) -> str:
    """Serialize named fields into delimited blocks, in the order given.

    Strings become text blocks (long free text such as a story or request); anything else
    becomes a JSON block. ``None`` fields are skipped.
    """
    parts = []
    for name, value in fields.items():
        if value is None:
            continue
        parts.append(block(name, value) if isinstance(value, str) else json_block(name, value))
    return "\n\n".join(parts)


# --- Module texts and indexes ---------------------------------------------------------------------

AGE_PROFILE_INDEX: dict[str, str] = {
    "general_5_10": "broad audience, ages 5-10 (default when no age is known)",
    "age_5_6": "ages 5-6: concrete events, small cast, familiar words",
    "age_7_8": "ages 7-8: richer description, connected challenges",
    "age_9_10": "ages 9-10: nuanced motivations, inference, foreshadowing",
}


def age_profiles_text() -> str:
    """All audience profiles, labelled by key, for prompts that choose their own (B1)."""
    return "\n\n".join(f"[{key}]\n{clean(text)}" for key, text in prompts.AGE_PROFILES.items())


def strategies_text() -> str:
    """All narrative strategies in full, labelled by key (B1+)."""
    return "\n\n".join(f"[{k}]\n{clean(t)}" for k, t in prompts.NARRATIVE_STRATEGIES.items())


def strategy_index() -> str:
    """One line per strategy (its arc), so the architect can choose without the full text."""
    lines = []
    for key, text in prompts.NARRATIVE_STRATEGIES.items():
        arc = " ".join(clean(text).split("\n\n")[0].split())
        lines.append(f"- {key}: {arc}")
    return "\n".join(lines)


def age_profile_index() -> str:
    return "\n".join(f"- {key}: {desc}" for key, desc in AGE_PROFILE_INDEX.items())


def technique_names() -> list[str]:
    """The literary techniques listed in ``LITERARY_TECHNIQUES``, parsed from its bullets."""
    return [m.group(1).rstrip(".") for m in re.finditer(r"^- (.+)$", prompts.LITERARY_TECHNIQUES, re.M)]


def techniques_guidance() -> str:
    """The 'use sparingly' guidance from ``LITERARY_TECHNIQUES``, without the full list."""
    text = clean(prompts.LITERARY_TECHNIQUES)
    return text[text.index("Select techniques") :]


# Techniques suited to each age band (a rater found the youngest stories worked when they had sound
# play and repetition, and the older ones when the writing felt more mature; EXPERIMENTS.md 44).
# Bands not listed here, and requests with no age, draw from every technique.
YOUNG_TECHNIQUES = (
    "Refrains and recurring phrases", "Natural repetition", "Alliteration and gentle wordplay",
    "Onomatopoeia", "Personification", "Rule of three", "Expressive dialogue", "Circular endings",
)
OLDER_TECHNIQUES = (
    "Sensory imagery", "Foreshadowing", "Callbacks to earlier events", "Age-appropriate metaphors",
    "Showing emotions through actions", "Expressive dialogue", "Personification", "Circular endings",
    "Rule of three",
)
AGE_TECHNIQUES: dict[str, tuple[str, ...]] = {"age_5_6": YOUNG_TECHNIQUES, "age_9_10": OLDER_TECHNIQUES}


def sample_techniques(
    seed: int, k: int = 5, signature: Sequence[str] = (), profile: str | None = None
) -> list[str]:
    """Seeded random subset of techniques to offer the architect (PRD 7.12).

    There is no temperature dial, so variety has to come from the prompt. A series'
    signature devices are always kept; only the remaining slots are random, drawn from the
    techniques that suit the audience profile when one is known. The seed is logged so any
    story can be reproduced.
    """
    kept = list(signature)
    taken = {s.lower() for s in kept}
    suited = {t.lower() for t in AGE_TECHNIQUES.get(profile or "", ())}
    pool = [n for n in technique_names() if n.lower() not in taken and (not suited or n.lower() in suited)]
    rng = random.Random(seed)
    return kept + rng.sample(pool, k=min(max(k - len(kept), 0), len(pool)))


# --- B1 / B1+ baselines --------------------------------------------------------------------------


def build_baseline(
    request_text: str,
    target_age: int | None = None,
    *,
    plus: bool = False,
    length: LengthSpec | None = None,
) -> PromptPair:
    """B1 baseline: one strong single prompt, no architect, judges or reviser (PRD Exp. A).

    B1 gets the safety policy, bedtime policy and all available audience profiles, so the
    comparison with the pipeline tests orchestration rather than missing domain knowledge.
    With ``plus=True`` (B1+) it also gets the narrative strategies and literary techniques,
    making it the strictest possible single-prompt control.
    """
    sections = [
        ("ROLE AND TASK", prompts.BASELINE_SYSTEM),
        ("SAFETY POLICY", prompts.SAFETY_POLICY),
        ("BEDTIME POLICY", prompts.BEDTIME_POLICY),
        ("AVAILABLE AUDIENCE PROFILES", age_profiles_text()),
    ]
    if plus:
        sections += [
            ("NARRATIVE STRATEGIES", strategies_text()),
            ("LITERARY TECHNIQUES", prompts.LITERARY_TECHNIQUES),
        ]
    user = render_user_message(
        story_request=request_text,
        target_age=target_age,
        length_target=length.target() if length else None,  # B1+L: the pipeline's length rule
    )
    return PromptPair(system=compose_system(sections), user=user)


# --- Pipeline components ---------------------------------------------------------------------------


# Architect example subsets, by example number in prompts.ARCHITECT_EXAMPLES. "core" keeps one
# complete ready plan (1, minimal request), the adaptation (4), and the short edge cases whose
# decision the rules alone left ambiguous in earlier runs: clarification (6), decline (7),
# revision (8) and replay (9).
ARCHITECT_EXAMPLE_SETS: dict[str, tuple[int, ...] | None] = {"full": None, "core": (1, 4, 6, 7, 8, 9), "none": ()}


def architect_examples(which: str = config.ARCHITECT_EXAMPLE_SET) -> str:
    """The architect's few-shot examples for one example set, renumbered from 1 ("" for none)."""
    keep = ARCHITECT_EXAMPLE_SETS[which]
    text = clean(prompts.ARCHITECT_EXAMPLES)
    if keep is None:
        return text
    if not keep:
        return ""
    header, *parts = re.split(r"(?m)^(?=Example \d+\n)", text)
    chosen = [p for p in parts if int(p.split()[1]) in keep]
    renumbered = [re.sub(r"^Example \d+", f"Example {i}", p) for i, p in enumerate(chosen, 1)]
    return (header + "".join(renumbered)).strip()


def build_architect(
    request_text: str,
    target_age: int | None,
    techniques: Sequence[str],
    memory: dict[str, Any] | None = None,
    names: Sequence[str] = (),
    examples: str = config.ARCHITECT_EXAMPLE_SET,
) -> PromptPair:
    """Architect prompt: interpret the request and plan the story (PRD C3).

    It sees one-line indexes of strategies and age profiles (not their full text) and a
    sampled subset of techniques; the full text is given only to the storyteller.
    ``examples`` picks the few-shot set (see ``ARCHITECT_EXAMPLE_SETS``).
    """
    example_text = architect_examples(examples)
    system = compose_system(
        [
            ("ROLE AND TASK", prompts.ARCHITECT_SYSTEM),
            *([("EXAMPLES", example_text)] if example_text else []),
            ("SAFETY POLICY", prompts.SAFETY_POLICY),
            ("BEDTIME POLICY", prompts.BEDTIME_POLICY),
            ("AVAILABLE NARRATIVE STRATEGIES (keys)", strategy_index()),
            ("AVAILABLE AUDIENCE PROFILES (keys)", age_profile_index()),
            ("LITERARY TECHNIQUE GUIDANCE", techniques_guidance()),
        ]
    )
    user = render_user_message(
        user_request=request_text,
        audience_preferences={
            "target_age": target_age,
            "recommended_profile": profile_for_age(target_age) if target_age is not None else None,
            "support_story_default": support_default(target_age),
        },
        suggested_techniques=list(techniques),
        suggested_names=list(names) or None,
        relevant_memory=memory,
    )
    return PromptPair(system, user)


def support_default(target_age: int | None) -> str | None:
    """How a support request is told by default for this age (ARCHITECT_SYSTEM 2B), decided in
    Python and passed as data.

    Measured: with the age rule only in the instructions, the architect chose a parallel story in
    6 of 6 cases aged 7-10 (EXPERIMENTS.md 48); with this value, 10 of 10. Known limit (row 52):
    the architect then also follows it where the adult's explicit wish should win ("explain why
    the dog won't come back", a named pet), and once told a made-up rabbit's story as direct.
    Passing the override conditions with the value did not help (33/40 vs 34/40) and was reverted.
    """
    if target_age is None:
        return None
    return "parallel" if target_age <= 6 else "direct"


def length_target(profile: AudienceProfile, length: LengthSpec | None = None) -> dict[str, Any]:
    """Explicit numeric length target for the user message (PRD 7.12).

    Measured: with the range only inside the system prompt, the storyteller overshot badly
    (971 words against a 400-650 target). A concrete number in the task data is more salient.
    """
    return (length or profile_length(profile)).target()


def _profile_section(profile: AudienceProfile) -> tuple[str, str]:
    return (f"AUDIENCE PROFILE ({profile})", prompts.AGE_PROFILES[profile])


def build_storyteller(
    spec: StorySpec,
    request_text: str,
    memory: dict[str, Any] | None = None,
    length: LengthSpec | None = None,
) -> PromptPair:
    """Storyteller prompt (PRD C4). Never includes rubrics, anchors or thresholds."""
    assert spec.audience_profile is not None and spec.intent is not None
    chosen = [k for k in (spec.intent.primary, spec.intent.secondary) if k]
    sections = [
        ("ROLE AND TASK", prompts.STORYTELLER_SYSTEM),
        ("SAFETY POLICY", prompts.SAFETY_POLICY),
        ("BEDTIME POLICY", prompts.BEDTIME_POLICY),
        _profile_section(spec.audience_profile),
        ("NARRATIVE STRATEGY", "\n\n".join(f"[{k}]\n{clean(prompts.NARRATIVE_STRATEGIES[k])}" for k in chosen)),
        ("LITERARY TECHNIQUE GUIDANCE", techniques_guidance()),
    ]
    user = render_user_message(
        original_request=request_text,
        story_spec=spec.model_dump(exclude_none=True),
        length_target=length_target(spec.audience_profile, length),
        relevant_memory=memory,
    )
    return PromptPair(compose_system(sections), user)


def build_reviser(
    candidate: StoryCandidate,
    spec: StorySpec,
    brief: RevisionBrief,
    request_text: str,
    memory: dict[str, Any] | None = None,
    length: LengthSpec | None = None,
) -> PromptPair:
    """Reviser prompt (PRD C7): a consolidated brief, never raw judge commentary."""
    assert spec.audience_profile is not None
    sections = [
        ("ROLE AND TASK", prompts.REVISER_SYSTEM),
        ("SAFETY POLICY", prompts.SAFETY_POLICY),
        ("BEDTIME POLICY", prompts.BEDTIME_POLICY),
        _profile_section(spec.audience_profile),
    ]
    user = render_user_message(
        original_request=request_text,
        story_spec=spec.model_dump(exclude_none=True),
        current_story=f"{candidate.title}\n\n{candidate.story}",
        revision_targets=[c.model_dump(exclude_none=True) for c in brief.changes],
        preservation_constraints=brief.preserve,
        length_target={**length_target(spec.audience_profile, length), "current_words": candidate.word_count},
        relevant_memory=memory,
    )
    return PromptPair(compose_system(sections), user)


_JUDGE_SYSTEM: dict[LogicalJudge, str] = {
    "child": prompts.CHILD_JUDGE_SYSTEM,
    "literary": prompts.LITERARY_JUDGE_SYSTEM,
    "bedtime": prompts.BEDTIME_JUDGE_SYSTEM,
    "context": prompts.CONTEXT_JUDGE_SYSTEM,
}
_JUDGE_EXAMPLES: dict[LogicalJudge, str] = {
    "child": prompts.CHILD_JUDGE_EXAMPLES,
    "literary": prompts.LITERARY_JUDGE_EXAMPLES,
    "bedtime": prompts.BEDTIME_JUDGE_EXAMPLES,
    "context": prompts.CONTEXT_JUDGE_EXAMPLES,
}


def build_judge(
    group: Sequence[LogicalJudge],
    *,
    candidate: StoryCandidate,
    spec: StorySpec,
    request_text: str,
    adaptive_keys: Sequence[str] = (),
    memory: dict[str, Any] | None = None,
    few_shot: bool = True,
    problems: str | None = None,
) -> PromptPair:
    """Prompt for one judge call covering one or more logical judges (PRD C5, 6.2).

    ``group`` is a single judge in specialist mode, two in dual mode, all four in unified
    mode. Each logical judge contributes its own instructions (and examples); the safety
    policy is included only when the child judge is in the group; adaptive rubric texts are
    included only for the context judge. ``problems`` is set on the one re-ask after a judge
    quoted text that is not in the story.
    """
    assert spec.audience_profile is not None and spec.intent is not None
    sections: list[tuple[str, str]] = [("JUDGE PROTOCOL", prompts.JUDGE_PROTOCOL)]
    for judge in group:
        sections.append((f"{judge.upper()} JUDGE", _JUDGE_SYSTEM[judge]))
        if few_shot:
            sections.append((f"{judge.upper()} JUDGE EXAMPLES", _JUDGE_EXAMPLES[judge]))
    if "child" in group:
        sections.append(("SAFETY POLICY", prompts.SAFETY_POLICY))
    sections.append(_profile_section(spec.audience_profile))
    if "context" in group and adaptive_keys:
        rubrics = "\n\n".join(clean(prompts.ADAPTIVE_RUBRICS[k]) for k in adaptive_keys)
        sections.append(("ADDITIONAL CRITERIA FOR THIS REQUEST", rubrics))

    ids = [cid for judge in group for cid in expected_criteria(judge, adaptive_keys)]
    fields: dict[str, Any] = {
        "assignment": {"criterion_ids": ids, "report_safety_status": "child" in group},
        "story_spec_summary": {
            "audience_profile": spec.audience_profile,
            "intent": spec.intent.model_dump(exclude_none=True),
            "emotional_trajectory": spec.narrative_plan.emotional_trajectory if spec.narrative_plan else [],
            "ending_strategy": spec.narrative_plan.ending_strategy if spec.narrative_plan else None,
        },
        "story": f"{candidate.title}\n\n{candidate.story}",
    }
    if "context" in group:
        fields["original_request"] = request_text
        fields["story_spec"] = spec.model_dump(exclude_none=True)
        fields["relevant_memory"] = memory
    if problems:
        fields["previous_report_problems"] = problems
    return PromptPair(compose_system(sections), render_user_message(**fields))


def build_memory_extractor(
    story: StoryOutput, spec: StorySpec, existing: dict[str, Any] | None
) -> PromptPair:
    """Memory extraction prompt (PRD C9). The architect's plan is passed as *not canon*: only
    what the accepted story actually established may be recorded."""
    system = compose_system(
        [
            ("ROLE AND TASK", prompts.MEMORY_EXTRACTOR_SYSTEM),
            ("EXAMPLE", prompts.MEMORY_EXTRACTOR_EXAMPLES),
        ]
    )
    user = render_user_message(
        existing_memory=existing,
        architect_plan_not_canon=spec.model_dump(exclude_none=True),
        accepted_story=f"{story.title}\n\n{story.story}",
    )
    return PromptPair(system, user)


def build_heldout_pairwise(request_text: str, profile: AudienceProfile, story_a: str, story_b: str) -> PromptPair:
    """Blind pairwise comparison prompt for the held-out evaluator (P17).

    Deliberately given no rubric, thresholds or knowledge of which system wrote which story, so
    that it is not the same measuring stick the pipeline optimized against (PRD 12.2).
    """
    system = compose_system([("ROLE AND TASK", prompts.HELDOUT_EVALUATOR_SYSTEM), _profile_section(profile)])
    user = render_user_message(original_request=request_text, candidate_a=story_a, candidate_b=story_b)
    return PromptPair(system, user)
