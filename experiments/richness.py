"""Cheap, deterministic proxies for how rich and varied a story's content is.

None of these measures quality. They are counter-metrics: if an architecture's stories are
shorter, blander or less varied than a baseline's, the judges' scores can rise while the
reading experience falls (PRD 12.2). Used to ask what, concretely, a pipeline trades away.
"""

import re

_WORD = re.compile(r"[a-z']+")
_QUOTE = re.compile(r'["“][^"”]{2,}["”]')
_SENTENCE = re.compile(r"[^.!?]+[.!?]+")


def mattr(words: list[str], window: int = 100) -> float:
    """Moving-average type-token ratio: lexical variety that does not shrink as stories grow."""
    if len(words) <= window:
        return len(set(words)) / max(len(words), 1)
    ratios = [len(set(words[i : i + window])) / window for i in range(0, len(words) - window + 1, 10)]
    return sum(ratios) / len(ratios)


def named_characters(story: str) -> int:
    """Capitalized words used at least twice away from sentence starts: a rough count of names."""
    counts: dict[str, int] = {}
    for sentence in _SENTENCE.findall(story):
        for token in re.findall(r"\b[A-Z][a-z]{2,}\b", sentence)[1:] if sentence.strip()[:1].isupper() else re.findall(r"\b[A-Z][a-z]{2,}\b", sentence):
            counts[token] = counts.get(token, 0) + 1
    return sum(1 for c in counts.values() if c >= 2)


def richness(story: str) -> dict[str, float]:
    words = _WORD.findall(story.lower())
    n = max(len(words), 1)
    sentences = max(len(_SENTENCE.findall(story)), 1)
    return {
        "words": float(len(words)),
        "lexical_variety": mattr(words),
        "distinct_bigrams": len(set(zip(words, words[1:]))) / max(n - 1, 1),
        "dialogue_per_100_words": len(_QUOTE.findall(story)) / n * 100,
        "named_characters": float(named_characters(story)),
        "mean_sentence_words": n / sentences,
    }


def average(stories: list[str]) -> dict[str, float]:
    rows = [richness(s) for s in stories]
    return {k: sum(r[k] for r in rows) / len(rows) for k in rows[0]}
