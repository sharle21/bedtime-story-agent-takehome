"""C9 Narrative memory manager: story bible persistence and retrieval (PRD sections 3 C9, 5.8, 6).

The bible is plain JSON, one file per series. Only *accepted* stories are committed (never
declines, failures or fallbacks), so rejected drafts cannot contaminate future episodes.
Prompts receive a compact subset (``relevant_memory``), not the whole bible: bounded context
is how recurring characters stay consistent without the prompt growing forever.

Merging is additive and deterministic. Established facts are never silently overwritten:
a new fact that contradicts memory is recorded in ``conflict_log`` instead.
"""

import json
import os
import re
from pathlib import Path
from typing import Any

from bedtime.models import (
    BibleCharacter,
    BibleStyle,
    Episode,
    MemoryCharacter,
    MemoryUpdate,
    Operation,
    StoryBible,
    StoryOutput,
    StorySpec,
)

# Words that suggest the user means an existing story ("make that shorter", "tell it again").
_PREVIOUS_STORY = re.compile(
    r"\b(shorter|longer|less scary|scarier|funnier|simpler|rewrite|retell|again|that story|"
    r"the story|make it|make that|different ending|change the|yesterday|last story|previous story)\b",
    re.I,
)
_MIN_NAME_LENGTH = 3  # shorter character names are too likely to match ordinary words


def slugify(name: str) -> str:
    """A safe file-name id from a character or series name."""
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "story"


def needs_previous_story(request_text: str) -> bool:
    """Whether a request seems to refer to the most recent story (revision or replay)."""
    return bool(_PREVIOUS_STORY.search(request_text))


def mentions(text: str, name: str) -> bool:
    """Whole-word, case-insensitive name match."""
    return len(name) >= _MIN_NAME_LENGTH and bool(re.search(rf"\b{re.escape(name)}\b", text, re.I))


class MemoryStore:
    """JSON files under ``root``: one bible per series, plus a pointer to the latest story."""

    def __init__(self, root: Path | str) -> None:
        self.root = Path(root)

    def _path(self, series_id: str) -> Path:
        return self.root / f"{slugify(series_id)}.json"

    def _bible_paths(self) -> list[Path]:
        """Every saved bible file (the ``_state`` pointer is not a bible)."""
        if not self.root.exists():
            return []
        return [p for p in self.root.glob("*.json") if p.stem != "_state"]

    def list_series(self) -> list[str]:
        return sorted(p.stem for p in self._bible_paths())

    def bibles(self) -> list[StoryBible]:
        """Every saved bible, most recently written first. Read once per request and pass the
        list to ``find_series`` and ``all_character_names`` to avoid reading the files twice."""
        paths = sorted(self._bible_paths(), key=lambda p: p.stat().st_mtime, reverse=True)
        return [StoryBible.model_validate_json(p.read_text(encoding="utf-8")) for p in paths]

    def load(self, series_id: str) -> StoryBible | None:
        path = self._path(series_id)
        if not path.exists():
            return None
        return StoryBible.model_validate_json(path.read_text(encoding="utf-8"))

    def save(self, bible: StoryBible) -> None:
        """Atomic write (temp file then rename) so a crash cannot leave a half-written bible."""
        self.root.mkdir(parents=True, exist_ok=True)
        path = self._path(bible.series_id)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(bible.model_dump_json(indent=2), encoding="utf-8")
        os.replace(tmp, path)
        state = {"series_id": bible.series_id}
        state_tmp = self.root / "_state.tmp"
        state_tmp.write_text(json.dumps(state), encoding="utf-8")
        os.replace(state_tmp, self.root / "_state.json")

    def last(self) -> StoryBible | None:
        """The series that received the most recent story, if any."""
        state_path = self.root / "_state.json"
        if not state_path.exists():
            return None
        return self.load(json.loads(state_path.read_text(encoding="utf-8"))["series_id"])

    def find_series(self, request_text: str, bibles: list[StoryBible] | None = None) -> StoryBible | None:
        """The series whose characters the request names (most recently written first)."""
        for bible in self.bibles() if bibles is None else bibles:
            if any(mentions(request_text, c.name) for c in bible.characters):
                return bible
        return None

    def all_character_names(self, bibles: list[StoryBible] | None = None) -> list[str]:
        """Every character name in any saved series: the names this child has already met, which
        a brand-new story should not reuse (episodes reuse their own cast through memory)."""
        return [c.name for bible in (self.bibles() if bibles is None else bibles) for c in bible.characters]

    def unique_series_id(self, base: str) -> str:
        """``base`` if free, otherwise ``base-2``, ``base-3``..."""
        candidate, n = slugify(base), 2
        while self._path(candidate).exists():
            candidate = f"{slugify(base)}-{n}"
            n += 1
        return candidate


def relevant_memory(
    bible: StoryBible, request_text: str, *, include_previous: bool = False
) -> dict[str, Any]:
    """A compact view of the bible for prompts (PRD 6.1, 6.3).

    Characters the request names come first, then the characters they are related to, then the
    rest, up to six in all. (Measured: when only the named hero was included, a companion
    introduced in an earlier episode was dropped in 3 of 6 later episodes.) Only the three most
    recent episode summaries are included. The full previous story text is added only when
    the request is a revision or replay, because it is long.
    """
    named = [c for c in bible.characters if mentions(request_text, c.name)]
    named_names = {c.name.lower() for c in named}
    named_relations = {r.lower() for n in named for r in n.relationships}
    related = [
        c for c in bible.characters
        if c not in named and (
            c.name.lower() in named_relations
            or named_names & {r.lower() for r in c.relationships}
        )
    ]
    rest = [c for c in bible.characters if c not in named and c not in related]
    characters = [*named, *related, *rest][:6]
    memory: dict[str, Any] = {
        "series_id": bible.series_id,
        "style": bible.style.model_dump(exclude_none=True),
        "characters": [
            {
                "name": c.name,
                "species": c.species,
                "traits": c.traits[:6],
                "relationships": c.relationships,
                "development": c.development[-2:],
            }
            for c in characters
        ],
        "world_facts": bible.world_facts[-8:],
        "recent_episodes": [
            {"title": e.title, "summary": e.summary, "established_events": e.established_events[:5]}
            for e in bible.episodes[-3:]
        ],
        "motifs": bible.motifs[-5:],
    }
    if include_previous and bible.episodes:
        last = bible.episodes[-1]
        memory["previous_story"] = {"episode_id": last.episode_id, "title": last.story_title, "story": last.story_text}
    return memory


def _find(characters: list[BibleCharacter], name: str) -> BibleCharacter | None:
    return next((c for c in characters if c.name.lower() == name.lower()), None)


def _add_unique(items: list[str], new: list[str]) -> None:
    seen = {i.lower() for i in items}
    for item in new:
        if item.strip() and item.lower() not in seen:
            items.append(item)
            seen.add(item.lower())


def apply_update(
    bible: StoryBible | None,
    update: MemoryUpdate,
    spec: StorySpec,
    story: StoryOutput,
    *,
    series_id: str,
    operation: Operation,
) -> StoryBible:
    """Merge one accepted story's extracted facts into a bible, returning a new bible.

    Additive only: existing species and relationships are kept (contradictions go to
    ``conflict_log``), traits and facts are de-duplicated, development accumulates, and the
    episode is appended with its full text. The first episode seeds the series' voice and
    signature devices from the story spec.
    """
    new = (bible or StoryBible(series_id=series_id)).model_copy(deep=True)
    if bible is None and spec.style is not None:
        new.style = BibleStyle(voice=spec.style.voice, signature_devices=spec.style.literary_devices[:2])

    # The extractor can skip the main character (measured: the hero was never saved, so the
    # series could not be found next time). Characters the architect planned AND the accepted
    # story actually names are canon, so they are seeded deterministically before merging.
    seeded = [
        MemoryCharacter(name=c.name, species=c.species, traits=c.personality)
        for c in spec.characters
        if mentions(f"{story.title} {story.story}", c.name)
    ]
    for nc in [*seeded, *update.new_characters]:
        existing = _find(new.characters, nc.name)
        if existing is None:
            new.characters.append(
                BibleCharacter(
                    name=nc.name,
                    species=nc.species,
                    traits=nc.traits,
                    relationships={r.name: r.relation for r in nc.relationships},
                )
            )
            continue
        if nc.species and existing.species and nc.species.lower() != existing.species.lower():
            new.conflict_log.append(f"{nc.name}: species '{nc.species}' contradicts established '{existing.species}'")
        existing.species = existing.species or nc.species
        _add_unique(existing.traits, nc.traits)
        for rel in nc.relationships:
            if rel.name in existing.relationships and existing.relationships[rel.name].lower() != rel.relation.lower():
                new.conflict_log.append(f"{nc.name} and {rel.name}: '{rel.relation}' vs established '{existing.relationships[rel.name]}'")
            existing.relationships.setdefault(rel.name, rel.relation)

    for cu in update.character_updates:
        target = _find(new.characters, cu.name)
        if target is None:
            new.conflict_log.append(f"development for unknown character '{cu.name}' ignored")
        else:
            _add_unique(target.development, [cu.development])

    _add_unique(new.world_facts, update.world_facts)
    _add_unique(new.motifs, update.motifs)
    new.conflict_log.extend(update.conflicts)
    new.episodes.append(
        Episode(
            episode_id=f"episode_{len(new.episodes) + 1:03d}",
            title=update.episode.title,
            summary=update.episode.summary,
            established_events=update.episode.established_events,
            story_title=story.title,
            story_text=story.story,
            operation=operation,
        )
    )
    return new


def replace_last_story(bible: StoryBible, story: StoryOutput) -> StoryBible:
    """After an accepted revision: the latest episode now has the revised text (PRD 4)."""
    new = bible.model_copy(deep=True)
    last = new.episodes[-1]
    last.story_title, last.story_text = story.title, story.story
    return new
