"""Seeded character-name suggestions (PRD 7.12 variety, 12.2 Goodhart guard).

Measured problem: left alone, the model reaches for the same few storybook names. Across 20
different requests about half the heroes shared a name with another story (Pip five times, plus
Pim, Milo, Mira). A young listener who hears the same name in unrelated stories can mistake them
for one another, so a new story should open with a name that child has not heard before.

There is no temperature dial on Haiku 5.5, so variety has to come from the prompt, exactly as it
does for literary techniques: Python draws a small seeded set of names and the architect must pick
new characters' names from it. Names a user gave, or that are already in a series' memory, are
never replaced: episodes reuse their cast on purpose.

Properties of the pool and the draw:
- short, easy to read aloud, and spelled the way they sound;
- no names used in any prompt example, test or experiment request (tested), so an example cannot
  leak into the suggestions and a suggestion cannot make an experiment look contaminated;
- each draw has distinct first letters, so two characters in one story are easy to tell apart;
- names already used in the child's other series (``avoid``) or in the request itself are skipped.
"""

import random
import re
from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from bedtime.models import StorySpec

NAME_POOL: tuple[str, ...] = (
    "Anika", "Arlo", "Basil", "Bodhi", "Briar", "Calla", "Cato", "Cleo", "Dara", "Dev",
    "Delphi", "Edda", "Elio", "Esme", "Fenn", "Fia", "Gus", "Greta", "Hana", "Hollis",
    "Idris", "Imani", "Jory", "Jules", "Kenji", "Kira", "Lark", "Lio", "Mabel", "Malik",
    "Nadia", "Nico", "Odalys", "Oren", "Petra", "Pascal", "Quill", "Rhea", "Rafi", "Saba",
    "Silas", "Soren", "Tamsin", "Una", "Uri", "Vera", "Viggo", "Wilder", "Willa",
    "Xavi", "Yara", "Yosef", "Zinnia", "Amit", "Bruno", "Clover", "Dalia", "Emre", "Farah",
    "Gwen", "Hiro", "Inez", "Jasper", "Keiko", "Lenka", "Mateo", "Nia", "Olive", "Paz",
    "Sefa", "Tove", "Ugo", "Vesna", "Wanjiru", "Yasmin", "Zeke",
)

DEFAULT_COUNT = 4


def _norm(name: str) -> str:
    return re.sub(r"[^a-z]", "", name.lower())


def _request_words(request_text: str) -> set[str]:
    """Every word of the request, normalized: a name the user wrote is never suggested or swapped."""
    return {_norm(w) for w in re.findall(r"[A-Za-z']+", request_text)}


def sample_names(
    seed: int,
    k: int = DEFAULT_COUNT,
    *,
    avoid: Iterable[str] = (),
    request_text: str = "",
    pool: Sequence[str] = NAME_POOL,
) -> list[str]:
    """``k`` seeded suggestions with distinct first letters, none in ``avoid`` or the request.

    The same seed gives the same names, so a story stays reproducible (the seed is logged).
    If fewer than ``k`` distinct initials remain, the rest are filled without that rule rather
    than returning too few.
    """
    taken = {_norm(a) for a in avoid}
    request_words = _request_words(request_text)
    free = [n for n in pool if _norm(n) not in taken and _norm(n) not in request_words]
    rng = random.Random(seed)
    rng.shuffle(free)
    picked: list[str] = []
    initials: set[str] = set()
    for name in free:
        if name[0].upper() not in initials:
            picked.append(name)
            initials.add(name[0].upper())
        if len(picked) == k:
            return picked
    for name in free:
        if name not in picked:
            picked.append(name)
        if len(picked) == k:
            break
    return picked


def name_collisions(names_by_story: Sequence[Sequence[str]]) -> dict[str, int]:
    """Names used as a hero by more than one story, with how many stories used each.

    The metric behind the README claim: lower is better, and 0 means every story has its own hero.
    """
    counts: dict[str, int] = {}
    for story_names in names_by_story:
        for name in {_norm(n) for n in story_names if n}:
            counts[name] = counts.get(name, 0) + 1
    return {n: c for n, c in counts.items() if c > 1}


# Names the model reaches for by default (seen repeatedly in our runs). Never used as a hero's name
# unless the user or the series' memory supplied it.
DEFAULT_NAMES: frozenset[str] = frozenset(
    _norm(n)
    for n in (
        "Pip", "Pim", "Pippa", "Milo", "Mira", "Luna", "Finn", "Nora", "Ollie", "Poppy", "Bea", "Theo",
        "Lila", "Zara", "Juniper", "Wren", "Tilly", "Sunny", "Willow", "Oliver", "Lily", "Ivy", "Max",
        "Sam", "Leo", "Mia", "Ella", "Ruby", "Coralie", "Juno",
    )
)

_PLANNED_OPERATIONS = ("new_story", "episodic", "continuation")


def enforce_fresh_names(
    spec: "StorySpec",
    *,
    avoid: Iterable[str] = (),
    request_text: str = "",
    memory_names: Iterable[str] = (),
    seed: int = 0,
) -> tuple["StorySpec", dict[str, str]]:
    """Deterministic backstop for the name pool: swap a clashing new character's name in the plan.

    A new character's name clashes when it is one of the child's earlier names (``avoid``) or a
    known default name. Names the user wrote and names from this series' memory are protected, so
    episodes keep their cast. The replacement is an unused pool name and is applied to every field
    of the plan (a whole-word replace), so the storyteller never sees the old name. No model call.
    Returns the spec and ``{old: new}`` for the trace.
    """
    if spec.status != "ready" or spec.operation not in _PLANNED_OPERATIONS:
        return spec, {}
    protected = _request_words(request_text) | {_norm(n) for n in memory_names}
    banned = {_norm(a) for a in avoid} | DEFAULT_NAMES
    clashing = [c.name for c in spec.characters if _norm(c.name) in banned and _norm(c.name) not in protected]
    if not clashing:
        return spec, {}
    in_use = [c.name for c in spec.characters]
    fresh = sample_names(seed + 1, len(clashing), avoid=[*avoid, *in_use], request_text=request_text)
    swaps = dict(zip(clashing, fresh, strict=False))
    dump = spec.model_dump_json()
    for old, new in swaps.items():
        dump = re.sub(rf"\b{re.escape(old)}\b", new, dump)
    return type(spec).model_validate_json(dump), swaps
