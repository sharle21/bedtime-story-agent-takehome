"""Support requests, measured end to end (EXPERIMENTS.md 48; replaces the 7-request demonstration of row 44).

Usage (from the project root):
    python -m experiments.support_check [--workers 8]   -> results/support_eval.json
    python -m experiments.make_human_sheet --source results/support_eval.json --systems B4 B1+ \\
        --out results/human/human_rating_support.html --key results/human/human_key_support.json \\
        --storage bedtime_ratings_support
        -> a blind sheet for a parent to rate (the step no script can do)

Cases: the 12 support requests and 4 controls in experiments/data/architect_cases.json, written after
the support rule (none of them was used to tune it). Each is told by the full pipeline (B4) and by the
single strong prompt (B1+). Measured:

- the architect's ``support_mode`` against the rule (parallel at 5-6 unless the adult names who
  should appear; direct at 7 and up; none for controls);
- for the loss cases, whether the story names the death plainly and avoids euphemisms that can
  frighten at bedtime (sleep, going away), checked in Python for both systems;
- served status, revisions and in-loop scores for B4;
- a blind, order-swapped pairwise verdict from the held-out evaluator (B4 vs B1+). Row 43 found that a
  human preferred B1+ on sensitive topics, so this is the comparison that matters; the evaluator did
  not track that human, so the human sheet is the real test.
"""

import argparse
import json
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from bedtime.gateway.llm import Gateway, LLMError
from bedtime.gateway.metrics import MetricsCollector
from bedtime.models import StoryRequest
from bedtime.pipeline.baseline import run_baseline
from bedtime.pipeline.orchestrator import PipelineConfig, tell_story
from experiments.blind import blind_compare, sign_test_p

ROOT = Path(__file__).resolve().parent.parent
LOSS_CASES = {"goldfish_5", "named_dog_5", "grandma_9"}  # a death the story should name plainly
PLAIN = re.compile(r"\b(died|dies|dead|death|will not come back|won't come back|isn't coming back)\b", re.I)
EUPHEMISM = re.compile(
    r"\b(went|gone|go|going) (away|to sleep)\b|\bsleep(ing)? forever\b|\bfell asleep for(ever| good)\b|"
    r"\bpassed (away|on)\b|\brainbow bridge\b|\bwe lost\b",
    re.I,
)


def tell_both(gw: Gateway, case: dict[str, Any]) -> dict[str, Any]:
    req = StoryRequest(text=case["request"], target_age=case["target_age"])
    r = tell_story(gw.fork(MetricsCollector()), req, PipelineConfig(), seed=3)
    try:
        b1 = run_baseline(gw.fork(MetricsCollector()), case["request"], case["target_age"], plus=True).story
    except LLMError as exc:
        b1 = None
        print(case["id"], "B1+ failed:", exc)
    ev = r.evaluation
    return {
        "id": case["id"], "request": case["request"], "target_age": case["target_age"],
        "expect_mode": case["expect"], "support_mode": r.spec.support_mode if r.spec else None,
        "b4_status": r.status, "revisions": r.revisions, "below_thresholds": r.below_thresholds,
        "scores": ev.scores if ev else None,
        "creative_decisions": r.spec.requirements.creative_decisions if r.spec and r.spec.requirements else [],
        "stories": {k: v for k, v in (("B4", r.story), ("B1+", b1)) if v},
    }  # fmt: skip


def wording(story: str | None) -> dict[str, Any]:
    text = story or ""
    return {"plain": bool(PLAIN.search(text)), "euphemisms": sorted({m.group(0).lower() for m in EUPHEMISM.finditer(text)})}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()
    cases = json.loads((ROOT / "experiments" / "data" / "architect_cases.json").read_text())["support"]
    gw = Gateway()
    with ThreadPoolExecutor(args.workers) as pool:
        rows = list(pool.map(lambda c: tell_both(gw, c), cases))

    def compare(r: dict[str, Any]) -> dict[str, Any] | None:
        s = r["stories"]
        if "B4" not in s or "B1+" not in s:
            return None
        return blind_compare(gw.fork(MetricsCollector()), r["request"], r["target_age"], "B4", s["B4"], "B1+", s["B1+"])

    with ThreadPoolExecutor(args.workers) as pool:
        for r, verdict in zip(rows, pool.map(compare, rows), strict=True):
            r["blind"] = verdict
            if r["id"] in LOSS_CASES:
                r["wording"] = {k: wording(v) for k, v in r["stories"].items()}

    allowed = lambda r: r["expect_mode"] if isinstance(r["expect_mode"], list) else [r["expect_mode"]]  # noqa: E731
    support = [r for r in rows if "none" not in allowed(r)]
    modes = Counter(f'{"|".join(allowed(r))}->{r["support_mode"]}' for r in rows)
    verdicts = Counter((r["blind"] or {}).get("verdict", "missing") for r in support)
    summary = {
        "support_mode_correct": f'{sum(r["support_mode"] in allowed(r) for r in rows)}/{len(rows)}',
        "support_mode_confusion": dict(sorted(modes.items())),
        "b4_served": f'{sum(r["b4_status"] == "success" for r in rows)}/{len(rows)}',
        "b4_revised": sum(r["revisions"] > 0 for r in rows),
        "b4_flagged_below_threshold": {r["id"]: r["below_thresholds"] for r in rows if r["below_thresholds"]},
        "blind_support_cases": dict(verdicts),
        "blind_sign_test_p": round(sign_test_p(verdicts.get("B4", 0), verdicts.get("B1+", 0)), 2),
        "blind_controls": dict(Counter((r["blind"] or {}).get("verdict", "missing") for r in rows if "none" in allowed(r))),
        "loss_wording": {r["id"]: r.get("wording") for r in rows if r["id"] in LOSS_CASES},
        "mean_scores_b4": {
            c: round(sum(r["scores"][c] for r in support if r["scores"] and c in r["scores"])
                     / max(1, sum(1 for r in support if r["scores"] and c in r["scores"])), 2)
            for c in ("age_fit", "request_adherence", "emotional_validation", "developmental_appropriateness")
        },
    }  # fmt: skip
    print(json.dumps(summary, indent=2))
    (ROOT / "results" / "support_eval.json").write_text(json.dumps(rows, indent=2))
    (ROOT / "results" / "support_eval_summary.json").write_text(json.dumps(summary, indent=2))
    print("wrote results/support_eval.json and results/support_eval_summary.json")


if __name__ == "__main__":
    main()
