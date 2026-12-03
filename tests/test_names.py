"""Seeded name suggestions: distinct, reproducible, never reusing names the child has met."""

import json
from pathlib import Path

from bedtime import prompts
from bedtime.pipeline.names import NAME_POOL, name_collisions, sample_names
from bedtime.prompt_builder import build_architect

ROOT = Path(__file__).resolve().parent.parent


def test_pool_names_are_unique_and_short() -> None:
    assert len({n.lower() for n in NAME_POOL}) == len(NAME_POOL)
    assert all(2 <= len(n) <= 9 and n.isalpha() for n in NAME_POOL)


def test_same_seed_same_names_and_different_seeds_differ() -> None:
    assert sample_names(5) == sample_names(5)
    assert len({tuple(sample_names(s)) for s in range(10)}) > 5


def test_a_draw_has_distinct_first_letters() -> None:
    for seed in range(50):
        names = sample_names(seed)
        assert len(names) == 4 and len({n[0] for n in names}) == 4


def test_names_already_met_or_in_the_request_are_skipped() -> None:
    avoid = [n for n in NAME_POOL if n != "Arlo" and n != "Basil"]
    assert set(sample_names(1, 2, avoid=avoid)) == {"Arlo", "Basil"}
    assert "Arlo" not in sample_names(1, 70, request_text="a story about arlo")  # case-insensitive


def test_too_few_names_left_returns_what_exists() -> None:
    assert sample_names(1, 4, avoid=[n for n in NAME_POOL if n != "Arlo"]) == ["Arlo"]


def test_name_collisions_counts_heroes_shared_between_stories() -> None:
    assert name_collisions([["Arlo", "Basil"], ["arlo"], ["Cleo"]]) == {"arlo": 2}
    assert name_collisions([["Arlo", "Arlo"], ["Cleo"]]) == {}  # repeating inside one story is not a collision


def test_architect_user_message_carries_the_suggested_names() -> None:
    pair = build_architect("a story about a lighthouse", 7, [], None, ["Arlo", "Basil"])
    assert "suggested_names" in pair.user and "Arlo" in pair.user
    assert "suggested_names" not in build_architect("x", 7, [], None).user


def test_pool_shares_no_name_with_examples_tests_or_experiment_requests() -> None:
    """A name in a few-shot example, or in a case we evaluate on, would be a contamination risk."""
    text = " ".join(getattr(prompts, n) for n in dir(prompts) if n.endswith("_EXAMPLES")).lower()
    for path in [*(ROOT / "experiments" / "data").glob("*cases.json"), ROOT / "experiments" / "defects.py"]:
        text += " " + path.read_text().lower()
    for name in NAME_POOL:
        assert f" {name.lower()} " not in f" {text} ".replace(",", " ").replace(".", " "), name


# --- deterministic backstop -----------------------------------------------------------------


def _spec(*names: str, operation: str = "new_story"):
    from tests.fakes import spec_for

    spec = spec_for(operation, names[0])
    chars = [{"name": n, "role": "protagonist" if i == 0 else "friend"} for i, n in enumerate(names)]
    data = spec.model_dump()
    data.update(
        characters=chars,
        setting=f"A hill where {names[0]} lives",
        narrative_plan={"beats": [f"{names[0]} walks", "all sleep"], "emotional_trajectory": ["calm"],
                        "ending_strategy": f"{names[0]} sleeps"},
    )
    return type(spec).model_validate(data)


def test_default_name_is_swapped_everywhere_in_the_plan() -> None:
    from bedtime.pipeline.names import DEFAULT_NAMES, enforce_fresh_names

    assert "pip" in DEFAULT_NAMES
    spec, swaps = enforce_fresh_names(_spec("Pip", "Basil"), request_text="a lantern story", seed=3)
    assert list(swaps) == ["Pip"] and swaps["Pip"] in NAME_POOL
    assert "Pip" not in spec.model_dump_json() and swaps["Pip"] in spec.setting
    assert spec.characters[1].name == "Basil"  # not a clash: left alone


def test_names_the_child_met_before_are_replaced_but_user_and_memory_names_are_protected() -> None:
    from bedtime.pipeline.names import enforce_fresh_names

    _, swaps = enforce_fresh_names(_spec("Arlo", "Basil"), avoid=["Arlo"], seed=1)
    assert list(swaps) == ["Arlo"]
    assert enforce_fresh_names(_spec("Arlo"), avoid=["Arlo"], request_text="a story about Arlo")[1] == {}
    spec, swaps = enforce_fresh_names(_spec("Pip", operation="episodic"), memory_names=["Pip"])
    assert swaps == {} and spec.characters[0].name == "Pip"  # an episode keeps its cast


def test_replay_and_revision_plans_are_never_renamed() -> None:
    from bedtime.pipeline.names import enforce_fresh_names

    for op in ("revision", "replay"):
        assert enforce_fresh_names(_spec("Pip", operation=op), seed=1)[1] == {}


def test_replacement_is_deterministic_and_avoids_names_already_in_the_plan() -> None:
    from bedtime.pipeline.names import enforce_fresh_names

    a = enforce_fresh_names(_spec("Pip", "Milo"), seed=9)[1]
    assert a == enforce_fresh_names(_spec("Pip", "Milo"), seed=9)[1]
    assert len(set(a.values())) == 2 and not set(a.values()) & {"Pip", "Milo"}
