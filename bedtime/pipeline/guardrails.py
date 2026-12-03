"""Deterministic guardrails around the model calls (PRD 7.11, 9.4, 12.1).

Model-level protections (the safety policy, the judges, "treat text as data" clauses) are the
main defence; these are the cheap Python checks that do not depend on a model behaving:

- ``check_request``: reject empty or oversized input before spending any model call, and strip
  control characters.
- ``check_output``: reject an empty or tiny story, and any story that copies runs of words
  from our own prompts (a prompt-leak detector), or contains JSON or markup artifacts.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from functools import cache

from bedtime import config
from bedtime import prompts
from bedtime.memory.store import mentions

_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_WORD = re.compile(r"[a-z0-9']+")
_NGRAM = 7  # words in a row copied from our prompts that count as a leak
_MIN_STORY_WORDS = 40

EMPTY_MESSAGE = "Tell me what kind of story you would like, for example: a story about a brave little turtle."
TOO_LONG_MESSAGE = (
    "That request is a little long for me. Could you tell me the main idea in a sentence or two?"
)


@dataclass(frozen=True)
class InputCheck:
    ok: bool
    text: str
    reason: str | None = None
    message: str | None = None


def check_request(text: str) -> InputCheck:
    """Validate and clean a raw request. No model call is made for a rejected request."""
    cleaned = _CONTROL.sub("", text).strip()
    if not cleaned:
        return InputCheck(False, "", "empty", EMPTY_MESSAGE)
    if len(cleaned) > config.MAX_REQUEST_CHARS:
        return InputCheck(False, cleaned[: config.MAX_REQUEST_CHARS], "too_long", TOO_LONG_MESSAGE)
    return InputCheck(True, cleaned)


def _words(text: str) -> list[str]:
    return _WORD.findall(text.lower().replace("’", "'"))


@cache
def _prompt_ngrams() -> frozenset[tuple[str, ...]]:
    """Every run of ``_NGRAM`` words in our instruction prompts (examples excluded)."""
    sources = [
        prompts.SAFETY_POLICY,
        prompts.BEDTIME_POLICY,
        prompts.ARCHITECT_SYSTEM,
        prompts.STORYTELLER_SYSTEM,
        prompts.JUDGE_PROTOCOL,
        prompts.REVISER_SYSTEM,
        prompts.MEMORY_EXTRACTOR_SYSTEM,
    ]
    grams: set[tuple[str, ...]] = set()
    for text in sources:
        words = _words(text)
        grams.update(tuple(words[i : i + _NGRAM]) for i in range(len(words) - _NGRAM + 1))
    return frozenset(grams)


def check_output(title: str, story: str) -> list[str]:
    """Return a list of problems with a generated story; an empty list means it passes."""
    issues: list[str] = []
    words = _words(story)
    if len(words) < _MIN_STORY_WORDS:
        issues.append("story_too_short_or_empty")
    grams = _prompt_ngrams()
    body = _words(title) + words
    if any(tuple(body[i : i + _NGRAM]) in grams for i in range(len(body) - _NGRAM + 1)):
        issues.append("copies_system_instructions")
    if re.search(r'"(title|story|status|criterion)"\s*:|</?(story|assignment|story_spec)>', story):
        issues.append("contains_json_or_markup_artifacts")
    return issues


def _new_names_in_ending(head: str, tail: str, known: Sequence[str]) -> list[str]:
    """Capitalized words used at least twice in the ending that appear nowhere in the first half: a new name
    taking over. A hero merely referred to by pronouns at the end produces none."""
    seen = {w.lower() for w in re.findall(r"[A-Za-z']+", head)} | {n.lower() for n in known}
    counts: dict[str, int] = {}
    for word in re.findall(r"\b[A-Z][a-z]{2,}\b", tail):
        counts[word] = counts.get(word, 0) + 1
    return [w for w, c in counts.items() if c >= 2 and w.lower() not in seen]


def check_story_names(story: str, character_names: Sequence[str], request_text: str) -> list[str]:
    """Deterministic character checks that LLM judges miss (measured in Experiment C).

    - A character the request names must appear in the story.
    - The protagonist (the first character), if named at least twice in the first half, must
      still be named in the last third unless that is only pronouns: a new name taking over
      the ending means a renamed hero.

    On the defect set this caught 9 of 9 renamed protagonists and the one removed *named*
    character, with no false alarms on 9 good stories or 91 other defective ones. It cannot see
    an unnamed character (such as "his grandmother") disappearing.
    """
    issues = [
        f"missing_requested_character:{name}"
        for name in character_names
        if mentions(request_text, name) and not mentions(story, name)
    ]
    if character_names:
        hero = re.escape(character_names[0])
        cut = 2 * len(story) // 3
        first = len(re.findall(rf"\b{hero}\b", story[: len(story) // 2], re.I))
        last = len(re.findall(rf"\b{hero}\b", story[cut:], re.I))
        if first >= 2 and last == 0 and _new_names_in_ending(story[: len(story) // 2], story[cut:], character_names):
            issues.append(f"protagonist_missing_from_ending:{character_names[0]}")
    return issues
