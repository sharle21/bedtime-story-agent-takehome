"""C3 Story architect, C4 Storyteller, C7 Reviser: the three generation calls (PRD section 3).

Each function builds its prompt through ``prompt_builder``, calls the gateway for validated
structured output, and applies the deterministic overrides that belong in Python, not in a
prompt (for example, a requested age always decides the audience profile).
"""

import re
from collections.abc import Sequence
from typing import Any

from bedtime.pipeline.audience import LengthSpec, profile_for_age
from bedtime import config
from bedtime.config import Component
from bedtime.gateway.deadline import Deadline
from bedtime.gateway.llm import Gateway
from bedtime.models import MemoryUpdate, RevisionBrief, StoryCandidate, StoryOutput, StorySpec
from bedtime.pipeline.names import sample_names
from bedtime.prompt_builder import (
    build_architect,
    build_memory_extractor,
    build_reviser,
    build_storyteller,
    sample_techniques,
)


def memory_character_names(memory: dict[str, Any] | None) -> list[str]:
    """Names of the characters in a compact series memory (``store.relevant_memory``)."""
    return [c.get("name", "") for c in (memory or {}).get("characters", [])]


def signature_devices(memory: dict[str, Any] | None) -> list[str]:
    """A series' signature literary devices from the story bible, if any (PRD 7.12)."""
    if not memory:
        return []
    return list(memory.get("style", {}).get("signature_devices", []))


def plan_story(
    gateway: Gateway,
    request_text: str,
    target_age: int | None = None,
    *,
    memory: dict[str, Any] | None = None,
    seed: int,
    deadline: Deadline | None = None,
    avoid_names: Sequence[str] = (),
    examples: str = config.ARCHITECT_EXAMPLE_SET,
) -> tuple[StorySpec, list[str]]:
    """Run the architect. Returns the spec and the techniques that were offered to it.

    New characters take their names from a seeded suggestion list that skips ``avoid_names``
    (names the child already met in other series) and any name in the request.

    A requested age overrides the architect's profile choice: age mapping is deterministic.
    """
    profile = profile_for_age(target_age) if target_age is not None else None
    techniques = sample_techniques(seed, signature=signature_devices(memory), profile=profile)
    names = sample_names(seed, avoid=[*avoid_names, *memory_character_names(memory)], request_text=request_text)
    pair = build_architect(request_text, target_age, techniques, memory, names, examples)
    spec = gateway.call_json(Component.ARCHITECT, pair.system, pair.user, StorySpec, deadline=deadline)
    if spec.status == "ready" and target_age is not None:
        spec = spec.model_copy(update={"audience_profile": profile_for_age(target_age)})
    return spec, techniques


def strip_repeated_title(out: StoryOutput) -> StoryOutput:
    """Drop a first line that only repeats the title (the CLI prints the title separately)."""
    head, sep, rest = out.story.lstrip().partition("\n")
    norm = lambda t: re.sub(r"[^a-z0-9]", "", t.lower())  # noqa: E731
    if sep and norm(head) and norm(head) == norm(out.title):
        return out.model_copy(update={"story": rest.lstrip()})
    return out


def write_story(
    gateway: Gateway,
    spec: StorySpec,
    request_text: str,
    *,
    memory: dict[str, Any] | None = None,
    deadline: Deadline | None = None,
    length: LengthSpec | None = None,
) -> StoryOutput:
    """Run the storyteller on a ready spec."""
    pair = build_storyteller(spec, request_text, memory, length)
    return strip_repeated_title(
        gateway.call_json(Component.STORYTELLER, pair.system, pair.user, StoryOutput, deadline=deadline)
    )


def revise_story(
    gateway: Gateway,
    candidate: StoryCandidate,
    spec: StorySpec,
    brief: RevisionBrief,
    request_text: str,
    *,
    memory: dict[str, Any] | None = None,
    deadline: Deadline | None = None,
    length: LengthSpec | None = None,
) -> StoryOutput:
    """Run the reviser with a consolidated revision brief."""
    pair = build_reviser(candidate, spec, brief, request_text, memory, length)
    return strip_repeated_title(
        gateway.call_json(Component.REVISER, pair.system, pair.user, StoryOutput, deadline=deadline)
    )


def extract_memory(
    gateway: Gateway,
    story: StoryOutput,
    spec: StorySpec,
    existing: dict[str, Any] | None = None,
    *,
    deadline: Deadline | None = None,
) -> MemoryUpdate:
    """Run the memory extractor on an accepted story. Off the critical path: the user already
    has the story when this runs."""
    pair = build_memory_extractor(story, spec, existing)
    return gateway.call_json(
        Component.MEMORY, pair.system, pair.user, MemoryUpdate, critical_path=False, deadline=deadline
    )
