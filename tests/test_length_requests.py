"""Length handling: approximate preferences (tolerance) vs. strict limits (exact), per request."""

import pytest

from bedtime.pipeline.audience import LengthSpec, NO_LENGTH_CHECK, profile_length, requested_length, resolve_length
from bedtime.config import Component
from bedtime.models import StoryOutput, StoryRequest
from bedtime.pipeline.orchestrator import MESSAGES, PipelineConfig, tell_story
from tests.fakes import GOOD_STORY, make_gateway, spec_for


def story(words: int) -> str:
    return ("Pip the fox ran home. " * (words // 5 + 1)).strip().rsplit(" ", words % 5 or 0)[0] if False else " ".join(["Pip"] * words)


def count_status(spec: LengthSpec, words: int) -> str:
    return spec.status(words)


# --- What the user asked for ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "low", "high", "strict_low", "strict_high", "source"),
    [
        ("A story of no more than 120 words", None, 120, False, True, "strict"),
        ("Keep it under 150 words please", None, 150, False, True, "strict"),
        ("Make it at least 400 words", 400, None, True, False, "strict"),
        ("between... at least 300 words but no more than 450 words", 300, 450, True, True, "strict"),
        ("A story in exactly 100 words", 95, 105, True, True, "strict"),
        ("About 200 words please", 200, 200, False, False, "approximate"),
        ("a 2 minute story", 260, 260, False, False, "approximate"),
        ("A 150-word story about a fox", 150, 150, False, False, "approximate"),
        ("A very short story about a sleepy bear", 80, 200, False, False, "qualitative"),
        ("A short story about a lost kite", 150, 250, False, False, "qualitative"),
        ("A long, detailed story about a dragon", 450, 700, False, False, "qualitative"),
    ],
)
def test_requests_are_parsed_into_strict_or_approximate_lengths(text, low, high, strict_low, strict_high, source) -> None:  # type: ignore[no-untyped-def]
    spec = requested_length(text)
    assert spec is not None
    assert (spec.low, spec.high, spec.strict_low, spec.strict_high, spec.source) == (low, high, strict_low, strict_high, source)


@pytest.mark.parametrize("text", ["A story about a tall giraffe", "Make that story shorter", "A story about 3 bears"])
def test_no_length_is_inferred_when_none_was_asked(text: str) -> None:
    assert requested_length(text) is None


def test_a_strict_limit_beats_a_qualitative_word_in_the_same_request() -> None:
    spec = requested_length("A short story, no more than 90 words")
    assert spec is not None and spec.strict_high and spec.high == 90


def test_resolution_falls_back_to_the_profile_and_revisions_get_no_absolute_range() -> None:
    assert resolve_length("a story about a fox", "age_5_6") == profile_length("age_5_6")
    assert resolve_length("make that shorter", "age_5_6", "revision") == NO_LENGTH_CHECK
    assert resolve_length("make it no more than 80 words", "age_5_6", "revision").strict_high  # strict still applies


# --- Validation: tolerance for approximate, none for strict -------------------------------------------


def test_approximate_requests_are_given_the_configured_tolerance() -> None:
    about_200 = requested_length("about 200 words")
    assert about_200 is not None
    assert about_200.status(220) == "ok" and about_200.status(181) == "ok"  # within 10%
    assert about_200.status(225) == "too_long" and about_200.status(170) == "too_short"
    profile = profile_length("general_5_10")  # 300-400 with 15%
    assert profile.status(460) == "ok" and profile.status(461) == "too_long" and profile.status(254) == "too_short"


def test_strict_limits_are_enforced_exactly_with_no_tolerance() -> None:
    cap = requested_length("no more than 120 words")
    assert cap is not None and cap.status(120) == "ok" and cap.status(121) == "too_long"
    assert cap.strict_violated("too_long") and not cap.strict_violated("ok")
    floor = requested_length("at least 400 words")
    assert floor is not None and floor.status(400) == "ok" and floor.status(399) == "too_short"
    assert floor.strict_violated("too_short")


def test_missing_an_approximate_target_is_not_a_strict_violation() -> None:
    spec = profile_length("general_5_10")
    assert spec.status(500) == "too_long" and not spec.strict_violated("too_long")


def test_the_writer_is_told_whether_a_limit_is_firm() -> None:
    firm = requested_length("no more than 120 words")
    assert firm is not None
    target = firm.target()
    assert target["max_words"] == 120 and target["aim_for_about"] == 102 and "MUST stay within" in target["note"]
    soft = requested_length("about 200 words")
    assert soft is not None and "overrides any word target" in soft.target()["note"] and "MUST" not in soft.target()["note"]


# --- End to end ----------------------------------------------------------------------------------------


def run(gw, text: str, **cfg):  # type: ignore[no-untyped-def]
    return tell_story(gw, StoryRequest(text=text), PipelineConfig(**cfg), seed=1)


def test_an_approximate_miss_steers_one_revision_and_a_remaining_miss_is_still_served() -> None:
    long_story = StoryOutput(title="A", story=GOOD_STORY)  # 360 words against "very short" (80-200)
    gw = make_gateway(stories=[long_story, long_story])
    result = run(gw, "A very short story about a fox")
    assert result.status == "success" and result.revisions == 1  # tried once, then served


def test_a_strict_limit_gets_an_extra_attempt_and_the_compliant_story_is_served() -> None:
    long_story = StoryOutput(title="A", story=GOOD_STORY)
    ok = StoryOutput(title="B", story="Pip the fox ran home. " * 20)  # 100 words
    gw = make_gateway(stories=[long_story, long_story, ok])
    result = run(gw, "A story about a fox, no more than 110 words")
    assert result.status == "success" and result.revisions == 2 and result.story == ok.story  # two retries


def test_a_story_that_breaks_a_strict_limit_is_never_served() -> None:
    long_story = StoryOutput(title="A", story=GOOD_STORY)
    gw = make_gateway(stories=[long_story] * 3)
    result = run(gw, "A story about a fox, no more than 110 words")
    assert result.status == "failed" and result.story is None
    assert result.failure_reason == "constraint_not_met" and result.user_message == MESSAGES["constraint_not_met"]


def test_the_revision_instruction_names_the_hard_limit() -> None:
    long_story = StoryOutput(title="A", story=GOOD_STORY)
    ok = StoryOutput(title="B", story="Pip the fox ran home. " * 20)
    gw = make_gateway(stories=[long_story, ok])
    run(gw, "A story about a fox, no more than 110 words")
    reviser_user = next(c[3] for c in gw.calls if c[0] == Component.REVISER)
    assert "at most 110 words" in reviser_user and "hard limit set by the user" in reviser_user


def test_a_relative_revision_request_is_not_forced_back_into_the_age_range() -> None:
    short = "Pip the fox ran home. " * 24  # 120 words
    memory = {"previous_story": {"title": "Old", "story": GOOD_STORY}}
    gw = make_gateway(stories=[StoryOutput(title="Shorter", story=short)], spec=spec_for("revision"))
    result = tell_story(gw, StoryRequest(text="Make that story much shorter"), PipelineConfig(), memory=memory, seed=1)
    assert result.status == "success" and result.revisions == 0 and gw.count(StoryOutput) == 1


def test_a_number_the_user_gave_earns_an_extra_attempt_but_a_miss_is_still_served() -> None:
    long_story = StoryOutput(title="A", story=GOOD_STORY)  # 360 words against "about 120 words"
    ok = StoryOutput(title="B", story="Pip the fox ran home. " * 24)  # 120 words
    gw = make_gateway(stories=[long_story, long_story, ok])
    assert run(gw, "A story about a fox, about 120 words").revisions == 2
    gw = make_gateway(stories=[long_story] * 3)
    served = run(gw, "A story about a fox, about 120 words")
    assert served.status == "success" and served.story  # approximate: never a hard failure
    gw = make_gateway(stories=[long_story] * 3)
    assert run(gw, "A very short story about a fox").revisions == 1  # qualitative words do not get the extra attempt


def test_open_request_aims_at_upper_part_of_the_age_band_but_checks_the_whole_band():
    from bedtime.pipeline.audience import WORD_RANGES, profile_length

    for profile, (low, high) in WORD_RANGES.items():
        spec = profile_length(profile)
        assert (low + high) / 2 < spec.aim() < high  # above the middle, inside the band
        assert spec.status(low) == "ok" and spec.status(high) == "ok"  # the pass/fail band is unchanged


def test_requested_and_strict_lengths_keep_their_own_aim():
    from bedtime.pipeline.audience import requested_length

    assert requested_length("a story of no more than 120 words").aim() == 102
    assert requested_length("a short story").aim() == 200  # middle of the requested range, not the upper part
