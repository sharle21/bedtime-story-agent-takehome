"""Blind, order-swapped pairwise comparison by the held-out evaluator, plus a sign test."""

from math import comb
from typing import Any

from bedtime.pipeline.audience import profile_for_age
from bedtime.config import Component
from bedtime.gateway.llm import Gateway, LLMError
from bedtime.models import PairwiseVerdict
from bedtime.prompt_builder import build_heldout_pairwise


def normalized(text: str) -> str:
    return " ".join(text.split())


def blind_compare(
    gateway: Gateway, request: str, age: int | None, x_label: str, x_story: str, y_label: str, y_story: str
) -> dict[str, Any]:
    """Compare two stories twice with the order swapped. A system wins only by winning both orders;
    identical stories are not sent to the evaluator."""
    if normalized(x_story) == normalized(y_story):
        return {"x": x_label, "y": y_label, "verdict": "identical", "votes": [], "first_choices": 0}
    profile = profile_for_age(age)
    votes = []
    for x_first in (True, False):
        a, b = (x_story, y_story) if x_first else (y_story, x_story)
        pair = build_heldout_pairwise(request, profile, a, b)
        try:
            pref = gateway.call_json(Component.PAIRWISE, pair.system, pair.user, PairwiseVerdict).preference
        except LLMError:
            pref = "inconclusive"
        winner = {"A": x_label if x_first else y_label, "B": y_label if x_first else x_label}.get(pref, pref)
        votes.append({"x_first": x_first, "preference": pref, "winner": winner})
    winners = [v["winner"] for v in votes]
    verdict = x_label if winners == [x_label] * 2 else y_label if winners == [y_label] * 2 else "split/tie"
    return {"x": x_label, "y": y_label, "verdict": verdict, "votes": votes,
            "first_choices": sum(v["preference"] == "A" for v in votes)}


def sign_test_p(wins: int, losses: int) -> float:
    """Two-sided sign test p-value for wins vs. losses (ties excluded)."""
    n = wins + losses
    if n == 0:
        return 1.0
    k = max(wins, losses)
    return min(1.0, 2 * sum(comb(n, i) for i in range(k, n + 1)) / 2**n)
