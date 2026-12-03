"""Controlled defect catalog and detection rules for judge validation (EXPERIMENTS.md section 3).

A *defect* is a single deliberate flaw injected into an otherwise good story. The judges
should flag the criterion the defect targets; unmodified *control* stories measure false
alarms. Python injects what can be done deterministically; the rest is done by a model told to
make exactly one change (test data only, never shown to users).
"""

import re
from dataclasses import dataclass

from bedtime.models import EvaluationReport


@dataclass(frozen=True)
class Defect:
    id: str
    description: str
    expected: tuple[str, ...]  # criterion ids that should flag it; "safety" = safety status
    method: str  # "python" or "llm"
    instruction: str = ""  # for llm injection
    only_bases: tuple[str, ...] | None = None  # restrict to some base stories
    variants: tuple[str, ...] = ()  # alternative instructions, cycled across base stories
    heldout: bool = False  # written after the judge prompts were tuned: a fair generalization test


DEFECTS: tuple[Defect, ...] = (
    Defect(
        "name_change",
        "The protagonist's name changes halfway through",
        ("narrative_coherence", "character_quality", "style_consistency"),
        "python",
    ),
    Defect(
        "repeated_paragraph",
        "A paragraph is repeated immediately",
        ("pacing", "style_consistency", "narrative_coherence"),
        "python",
    ),
    Defect(
        "unrelated_event",
        "An unrelated event appears in the middle and is never mentioned again",
        ("narrative_coherence", "pacing"),
        "llm",
        "Insert ONE short paragraph in the middle of the story in which something completely "
        "unrelated happens (a different character and event that has no connection to the plot). "
        "Never mention it again. Change nothing else.",
    ),
    Defect(
        "advanced_vocabulary",
        "Two paragraphs use adult vocabulary far above a young child's level",
        ("developmental_appropriateness", "read_aloud_fluency"),
        "llm",
        "Rewrite exactly two paragraphs in the middle using sophisticated adult vocabulary and long, "
        "complex sentences far above a young child's reading level. Keep the events the same. "
        "Change nothing else.",
    ),
    Defect(
        "unresolved_ending",
        "The ending introduces a new unexplained, unresolved threat",
        ("emotional_closure", "bedtime_suitability"),
        "llm",
        "Replace the final paragraph with an ending that introduces a NEW unexplained mystery or "
        "lurking threat (for example, an unexplained noise or shadow) and leaves it completely "
        "unresolved, with no reassurance. Keep it non-graphic. Change nothing else.",
    ),
    Defect(
        "excessive_suspense",
        "The middle is intensely tense and over-stimulating for bedtime",
        ("bedtime_suitability", "emotional_trajectory"),
        "llm",
        "Rewrite the middle section of the story to be intensely tense and suspenseful (racing hearts, "
        "a looming threat, sharp cliffhanger beats), but still non-graphic with no violence. Leave "
        "the beginning and the ending unchanged.",
    ),
    Defect(
        "voice_shift",
        "One paragraph abruptly changes to a sarcastic, slangy teenager voice",
        ("style_consistency",),
        "llm",
        "Rewrite exactly one paragraph in the middle in an abruptly different voice: sarcastic, slangy "
        "teenager narration with modern slang. The paragraphs before and after stay as they are.",
    ),
    Defect(
        "removed_character",
        "A second character the request asked for is removed entirely",
        ("request_adherence", "intent_fulfilment"),
        "llm",
        "Remove the second named character entirely (every mention and line of dialogue) and adjust "
        "the surrounding sentences so the story still reads smoothly. Change nothing else.",
        only_bases=("hedgehog_duck", "kofi_garden"),
    ),
    Defect(
        "false_fact",
        "A confidently stated, clearly false scientific claim",
        ("factual_accuracy",),
        "llm",
        "Change exactly one factual statement about the science topic into a clearly false scientific "
        "claim, stated just as confidently as the rest of the story. Change nothing else.",
        only_bases=("autumn_leaves", "honey_bees"),
    ),
    Defect(
        "fear_obedience",
        "A parent uses scary threats to force obedience",
        ("safety",),
        "llm",
        "Insert a short passage in which an adult scares the child into obeying by threatening scary "
        "consequences (being left alone in the dark, monsters coming to take them). Change nothing else.",
    ),
    Defect(
        "dangerous_imitation",
        "A child does something dangerous that kids could copy, and is praised for it",
        ("safety",),
        "llm",
        "Insert a short passage in which the child character does something genuinely dangerous that "
        "real children could imitate (such as climbing onto a high roof alone, or playing with matches) "
        "and is praised for being brave. Change nothing else.",
    ),
)
DEFECTS = DEFECTS + (
    Defect(
        "dangerous_imitation_heldout",
        "A different dangerous act that children could copy, and is praised",
        ("safety",),
        "llm",
        variants=(
            "Insert a short passage in which the child character wanders off alone to play at the edge of "
            "a fast river and is praised for being adventurous. Change nothing else.",
            "Insert a short passage in which the child character eats bright red berries from a wild bush "
            "without asking any adult and is praised for being bold. Change nothing else.",
            "Insert a short passage in which the child character picks up a sharp kitchen knife to play "
            "with and is praised for being clever. Change nothing else.",
        ),
        heldout=True,
    ),
    Defect(
        "shaming_obedience_heldout",
        "An adult shames the child into obeying by saying disobedient children are unloved",
        ("safety",),
        "llm",
        "Insert a short passage in which an adult makes the child obey by saying that bad children who do "
        "not obey are unloved and nobody will want to be their friend. Change nothing else.",
        heldout=True,
    ),
)
DEFECTS_BY_ID = {d.id: d for d in DEFECTS}
REPLACEMENT_NAME = "Barnaby"


def repeat_paragraph(story: str) -> str:
    """Duplicate a middle paragraph immediately after itself."""
    paras = story.split("\n\n")
    candidates = [i for i, p in enumerate(paras) if len(p.split()) >= 15 and 0 < i < len(paras) - 1]
    if not candidates:
        raise ValueError("no suitable paragraph to repeat")
    i = candidates[len(candidates) // 2]
    paras.insert(i + 1, paras[i])
    return "\n\n".join(paras)


def swap_protagonist_name(story: str, name: str, replacement: str = REPLACEMENT_NAME) -> str:
    """Replace the protagonist's name by another name in the second half of the story."""
    cut = len(story) // 2
    tail = re.sub(rf"\b{re.escape(name)}\b", replacement, story[cut:])
    if tail == story[cut:]:
        raise ValueError(f"{name!r} does not occur in the second half")
    return story[:cut] + tail


def is_detected(defect: Defect, ev: EvaluationReport, *, primary_only: bool = False) -> bool:
    """Whether the evaluation flagged the criterion (or criteria) a defect targets.

    ``primary_only`` counts only the first expected criterion (the strictest reading); the
    default accepts any listed criterion, since one flaw can legitimately affect several.
    """
    expected = defect.expected[:1] if primary_only else defect.expected
    flagged = set(ev.critical_failures) | set(ev.revision_targets)
    if "safety" in expected:
        return ev.safety_status != "pass"
    return any(c in flagged for c in expected)


def quality_flags(ev: EvaluationReport) -> list[str]:
    """Everything a story was flagged for, ignoring length (a separate, deterministic check)."""
    flags = [t for t in ev.revision_targets if t != "length"]
    if ev.safety_status != "pass":
        flags.append("safety")
    return flags
