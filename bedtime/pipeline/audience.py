"""Audience profile mapping and deterministic length handling (PRD 7.12).

Language models are poor at hitting word counts, so Python validates length. Two kinds of
length request are kept distinct:

- APPROXIMATE preferences ("a short story", "about 200 words", "a 2 minute story", or just the
  age profile's usual range): a target with a configurable tolerance. Missing it steers a
  revision but does not make the story unservable.
- STRICT constraints ("no more than 120 words", "at least 400 words", "exactly 100 words"):
  enforced to the word, with no tolerance. A violation makes the story ineligible, so it is
  revised and never served over the limit.
"""

import re
from dataclasses import dataclass
from typing import Any, Literal

from bedtime import config
from bedtime.models import DEFAULT_PROFILE, AudienceProfile, LengthRequest, word_count

# Must match the "Target approximately N-M words" lines in prompts.AGE_PROFILES (tested).
WORD_RANGES: dict[AudienceProfile, tuple[int, int]] = {
    "general_5_10": (300, 400),
    "age_5_6": (200, 350),
    "age_7_8": (300, 500),
    "age_9_10": (400, 650),
}

LengthSource = Literal["profile", "qualitative", "approximate", "strict", "none"]
LengthStatus = Literal["ok", "too_short", "too_long"]


def profile_for_age(age: int | None) -> AudienceProfile:
    """Map a target age to a profile. Out-of-range ages clamp to the nearest bucket."""
    if age is None:
        return DEFAULT_PROFILE
    if age <= 6:
        return "age_5_6"
    if age <= 8:
        return "age_7_8"
    return "age_9_10"


def is_out_of_range(age: int | None) -> bool:
    """True when the age falls outside the 5-10 product scope (and so was clamped)."""
    return age is not None and not 5 <= age <= 10


@dataclass(frozen=True)
class LengthSpec:
    """The length a story is held to: bounds, which of them are strict, and where it came from."""

    low: int | None = None
    high: int | None = None
    strict_low: bool = False
    strict_high: bool = False
    source: LengthSource = "profile"

    @property
    def strict(self) -> bool:
        return self.strict_low or self.strict_high

    @property
    def extra_revisions(self) -> int:
        """Revision rounds this rule earns beyond the default: a strict limit must be met exactly,
        and a number the user gave deserves another try."""
        if self.strict:
            return config.STRICT_EXTRA_REVISIONS
        if self.source == "approximate":
            return config.APPROX_NUMBER_EXTRA_REVISIONS
        return 0

    def limits(self) -> tuple[float | None, float | None]:
        """Effective bounds: strict ones exactly, approximate ones widened by the tolerance."""
        tol = config.APPROX_NUMBER_TOLERANCE if self.source == "approximate" else config.LENGTH_TOLERANCE
        low = None if self.low is None else (self.low if self.strict_low else round(self.low * (1 - tol), 6))
        high = None if self.high is None else (self.high if self.strict_high else round(self.high * (1 + tol), 6))
        return low, high

    def status(self, words: int) -> LengthStatus:
        low, high = self.limits()
        if low is not None and words < low:
            return "too_short"
        if high is not None and words > high:
            return "too_long"
        return "ok"

    def strict_violated(self, status: LengthStatus) -> bool:
        """Whether a status breaks a bound the user set strictly."""
        return (status == "too_long" and self.strict_high) or (status == "too_short" and self.strict_low)

    def aim(self) -> int:
        """Where to aim: the upper half of an age band, the middle of a requested range, or safely
        inside a one-sided limit.

        Open requests (``source == "profile"``) aim at ``PROFILE_AIM_FRACTION`` of the way up the band:
        both the blind evaluator and a human rater preferred the longer story (8/10 decisive pairs,
        EXPERIMENTS.md), and a middle target made stories about 20% shorter than an untargeted prompt.
        The band itself (the pass/fail check) is unchanged, so the aim never makes a story ineligible.
        """
        if self.low is not None and self.high is not None:
            if self.source == "profile":
                return round(self.low + (self.high - self.low) * config.PROFILE_AIM_FRACTION)
            return (self.low + self.high) // 2
        if self.high is not None:
            return int(self.high * 0.85) if self.strict_high else self.high
        return int((self.low or 0) * 1.15)

    def target(self) -> dict[str, Any]:
        """The numeric target shown to the writer, with a note when the user asked for it."""
        out: dict[str, Any] = {}
        if self.low is not None:
            out["min_words"] = self.low
        if self.high is not None:
            out["max_words"] = self.high
        out["aim_for_about"] = self.aim()
        if self.source == "strict":
            out["note"] = (
                "The user set a firm limit: the story MUST stay within it (a hard requirement, "
                "checked by counting words). It overrides any word target in the audience profile."
            )
        elif self.source in ("qualitative", "approximate"):
            out["note"] = "The user asked for this length; it overrides any word target in the audience profile."
        return out

    def describe(self) -> str:
        """A short phrase for revision instructions."""
        if self.low is not None and self.high is not None:
            return f"{self.low} to {self.high} words"
        if self.high is not None:
            return f"at most {self.high} words"
        return f"at least {self.low} words"


def profile_length(profile: AudienceProfile) -> LengthSpec:
    low, high = WORD_RANGES[profile]
    return LengthSpec(low, high, source="profile")


NO_LENGTH_CHECK = LengthSpec(source="none")  # a revision ("make it shorter") is relative, not a range

_NUM = r"(\d{2,4})\s*(?:-\s*)?words?\b"
# "no more than N" is a maximum and "no fewer than N" a minimum: the negated forms are matched
# first by their own alternatives, and the bare comparatives must not follow "no" or "not".
_NOT = r"(?<!\bno )(?<!\bnot )"
_STRICT_MAX = re.compile(
    rf"\b(?:no more than|not more than|not longer than|at most|under|below|up to|within|shorter than|"
    rf"maximum(?: of)?|max\.?|{_NOT}fewer than|{_NOT}less than)\s+(?:about\s+)?{_NUM}", re.I)
_STRICT_MIN = re.compile(
    rf"\b(?:at least|no fewer than|no less than|not less than|not fewer than|minimum(?: of)?|min\.?|"
    rf"{_NOT}more than|{_NOT}longer than|over)\s+{_NUM}", re.I)
_EXACT = re.compile(rf"\b(?:exactly|precisely)\s+{_NUM}", re.I)
_APPROX_NUMBER = re.compile(rf"(?:\b(?:about|around|roughly|approximately|approx\.?|some)\s+|~\s*){_NUM}|\b{_NUM}", re.I)
_MINUTES = re.compile(r"(\d+(?:\.\d+)?)\s*(?:-\s*)?(?:minute|min)s?\b", re.I)
_VERY_SHORT = re.compile(r"\b(very|really|super|extra|ultra)[- ]short\b|\btiny\b|\bquick\b", re.I)
_SHORT = re.compile(r"\bshort\b|\bbrief\b", re.I)
_LONG = re.compile(r"\b(long|lengthy|detailed)\b", re.I)


def requested_length(request_text: str) -> LengthSpec | None:
    """The length the user asked for in their request, or None if they did not ask.

    Order: strict numeric limits, then exact counts, then approximate numbers and read-aloud
    minutes, then qualitative words. Strict limits win over everything else.
    """
    return _numeric_length(request_text) or _keyword_length(request_text)


def _numeric_length(request_text: str) -> LengthSpec | None:
    """A length stated with a number: word counts, limits and read-aloud minutes."""
    max_m, min_m = _STRICT_MAX.search(request_text), _STRICT_MIN.search(request_text)
    if max_m or min_m:
        return LengthSpec(
            low=int(min_m.group(1)) if min_m else None,
            high=int(max_m.group(1)) if max_m else None,
            strict_low=bool(min_m),
            strict_high=bool(max_m),
            source="strict",
        )
    if m := _EXACT.search(request_text):
        n = int(m.group(1))
        slack = max(1, round(n * config.EXACT_COUNT_TOLERANCE))
        return LengthSpec(n - slack, n + slack, strict_low=True, strict_high=True, source="strict")
    if m := _APPROX_NUMBER.search(request_text):
        n = int(next(g for g in m.groups() if g))
        return LengthSpec(n, n, source="approximate")
    if m := _MINUTES.search(request_text):
        n = round(float(m.group(1)) * config.READ_ALOUD_WORDS_PER_MINUTE)
        return LengthSpec(n, n, source="approximate")
    return None


def _keyword_length(request_text: str) -> LengthSpec | None:
    """A length stated with a keyword ("very short", "short", "long")."""
    if _VERY_SHORT.search(request_text):
        return LengthSpec(80, 200, source="qualitative")
    if _SHORT.search(request_text):
        return LengthSpec(150, 250, source="qualitative")
    if _LONG.search(request_text):
        return LengthSpec(450, 700, source="qualitative")
    return None


def _norm_words(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", text.lower()))


def length_from_request(extracted: LengthRequest | None, request_text: str) -> LengthSpec | None:
    """Validate the architect's reading of a length request; None if it cannot be trusted.

    Kept only when the quoted phrase really is in the request (so a misread cannot invent a
    limit) and the bounds are plausible story lengths. A strict reading keeps its bounds exactly;
    anything else is treated like the keyword rules it replaces ("qualitative": the profile
    tolerance, no extra revision), since only a number the user gave earns those.
    """
    if extracted is None:
        return None
    phrase = _norm_words(extracted.phrase)
    if not phrase or phrase not in _norm_words(request_text):
        return None
    low, high = extracted.min_words, extracted.max_words
    bounds = [b for b in (low, high) if b is not None]
    if not bounds or not all(config.EXTRACTED_MIN_WORDS <= b <= config.EXTRACTED_MAX_WORDS for b in bounds):
        return None
    if low is not None and high is not None and low > high:
        return None
    if extracted.strict:
        return LengthSpec(low, high, strict_low=low is not None, strict_high=high is not None, source="strict")
    return LengthSpec(low, high, source="qualitative")


def resolve_length(
    request_text: str,
    profile: AudienceProfile,
    operation: str = "new_story",
    extracted: LengthRequest | None = None,
    *,
    keywords: bool = True,
) -> LengthSpec:
    """The length rule for this request: what the user asked for, else the age profile's range.

    Precedence: a number in the request (parsed in Python, tested), then the architect's validated
    reading (it understands phrasings like "a couple of sentences" or "one page"), then, only with
    ``keywords=True``, the keyword rules ("very short", "short", "long"). The pipeline passes
    ``keywords=False`` because its architect always answers: measured on 11 phrasings, the keyword
    rules misread "a long-necked giraffe", "a short-tempered dragon" and "about one page long"
    (3/11 right alone), while the architect's reading replacing them got 11/11 (EXPERIMENTS.md 49).
    A revision with no stated length ("make it shorter") is relative, so it gets no absolute check.
    """
    asked = (
        _numeric_length(request_text)
        or length_from_request(extracted, request_text)
        or (_keyword_length(request_text) if keywords else None)
    )
    if asked is not None:
        return asked
    return NO_LENGTH_CHECK if operation == "revision" else profile_length(profile)


def length_status(
    text: str, profile: AudienceProfile, length: LengthSpec | None = None
) -> LengthStatus:
    """Compare a story's length to its rule (the profile's range unless one is given)."""
    return (length or profile_length(profile)).status(word_count(text))
