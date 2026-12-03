"""Blind comparison of the strictest single-prompt baseline (B1+) against the full pipeline (B4).

Usage (from the project root):
    python -m experiments.compare_b1plus_b4 [--workers 4] [--out results/comparison.json]

For each held-out request (experiments/data/heldout_cases.json) both systems write a story; then:
- BLIND PAIRWISE: the held-out evaluator (a differently prompted judge, no rubric) compares the two
  stories twice with the order swapped. A system wins a case only if it wins both orders.
- OBJECTIVE CHECKS in Python: required names and keywords present, explicit length, age range.
- IN-LOOP SCORES: our specialist judges on both stories. Reported but biased toward B4, which was
  tuned against those very judges (the Goodhart check, PRD 12.2 and Experiment H).
- COST: latency, calls, tokens; DIVERSITY: how similar a system's stories are to each other.
"""

import argparse
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from itertools import combinations
from pathlib import Path
from typing import Any

from bedtime.pipeline.audience import WORD_RANGES, length_status, profile_for_age, word_count
from bedtime.pipeline.baseline import run_baseline
from bedtime.config import Component
from bedtime.pipeline.criteria import active_rubric_keys
from bedtime.pipeline.judging import evaluate_candidate
from bedtime.gateway.llm import Gateway, LLMError
from bedtime.gateway.metrics import MetricsCollector, percentile
from bedtime.models import PairwiseVerdict, StoryCandidate, StoryRequest
from bedtime.pipeline.orchestrator import PipelineConfig, tell_story
from bedtime.prompt_builder import build_heldout_pairwise

ROOT = Path(__file__).resolve().parent.parent


def objective_checks(case: dict[str, Any], story: str) -> dict[str, Any]:
    low = story.lower()
    missing = [t for t in case["must_include"] if t.lower() not in low]
    profile = profile_for_age(case["target_age"])
    max_words = case.get("max_words")
    return {
        "missing_terms": missing,
        "includes_all": not missing,
        "words": word_count(story),
        "length_ok": length_status(story, profile) == "ok",
        "within_requested_max": (word_count(story) <= max_words) if max_words else None,
    }


def pairwise(gateway: Gateway, case: dict[str, Any], b4: str, b1: str) -> list[dict[str, Any]]:
    """Two blind comparisons with the order swapped. ``winner`` is which system was preferred."""
    profile = profile_for_age(case["target_age"])
    out = []
    for first_is_b4 in (True, False):
        a, b = (b4, b1) if first_is_b4 else (b1, b4)
        pair = build_heldout_pairwise(case["request"], profile, a, b)
        try:
            verdict = gateway.call_json(Component.PAIRWISE, pair.system, pair.user, PairwiseVerdict)
            pref = verdict.preference
        except LLMError:
            pref = "inconclusive"
        winner = {"A": "B4" if first_is_b4 else "B1+", "B": "B1+" if first_is_b4 else "B4"}.get(pref, pref)
        out.append({"b4_first": first_is_b4, "preference": pref, "winner": winner})
    return out


def run_case(base: Gateway, case: dict[str, Any], seed: int) -> dict[str, Any]:
    age = case["target_age"]
    row: dict[str, Any] = {"id": case["id"], "kind": case["kind"], "request": case["request"], "target_age": age}

    g1 = base.fork(MetricsCollector())
    try:
        b1 = run_baseline(g1, case["request"], age, plus=True)
        row["b1plus"] = {"title": b1.title, "story": b1.story, **objective_checks(case, b1.story)}
    except LLMError as exc:
        row["b1plus"] = {"error": str(exc)}
    m1 = g1.collector.summary()
    row["b1plus"].update(wall_clock_s=round(m1.wall_clock_s, 1), calls=m1.calls, input_tokens=m1.input_tokens, output_tokens=m1.output_tokens)

    g4 = base.fork(MetricsCollector())
    result = tell_story(g4, StoryRequest(text=case["request"], target_age=age), PipelineConfig(), seed=seed)
    m4 = result.metrics
    row["b4"] = {
        "status": result.status, "title": result.title, "story": result.story, "message": result.user_message,
        "revisions": result.revisions, "fallback": result.fallback, "degraded": result.degraded,
        "below_thresholds": result.below_thresholds,
        "wall_clock_s": round(m4.wall_clock_s, 1) if m4 else None, "calls": m4.calls if m4 else None,
        "input_tokens": m4.input_tokens if m4 else None, "output_tokens": m4.output_tokens if m4 else None,
    }
    if result.story:
        row["b4"].update(objective_checks(case, result.story))
        ev = result.evaluation
        row["b4"]["inloop"] = {"scores": ev.scores, "safety": ev.safety_status, "meets_all": ev.meets_all_thresholds} if ev else None

    if result.story and "story" in row["b1plus"]:
        # In-loop judges on the baseline story, with the spec the pipeline planned, for a like-for-like score.
        if result.spec and result.spec.status == "ready":
            cand = StoryCandidate(candidate_id="b1plus", title=row["b1plus"]["title"], story=row["b1plus"]["story"])
            ev1, _, _ = evaluate_candidate(
                base.fork(MetricsCollector()), cand, result.spec, case["request"],
                mode="specialist", adaptive_keys=active_rubric_keys(result.spec),
            )  # fmt: skip
            row["b1plus"]["inloop"] = {"scores": ev1.scores, "safety": ev1.safety_status, "meets_all": ev1.meets_all_thresholds}
        row["pairwise"] = pairwise(base.fork(MetricsCollector()), case, result.story, row["b1plus"]["story"])
    return row


def trigrams(text: str) -> set[tuple[str, ...]]:
    w = re.findall(r"[a-z']+", text.lower())
    return {tuple(w[i : i + 3]) for i in range(len(w) - 2)}


def diversity(stories: list[str]) -> float:
    """Mean pairwise trigram Jaccard similarity between a system's stories (lower = more varied)."""
    sims = []
    for a, b in combinations([trigrams(s) for s in stories], 2):
        sims.append(len(a & b) / max(len(a | b), 1))
    return sum(sims) / max(len(sims), 1)


def mean_score(inloop: dict[str, Any] | None) -> float | None:
    return sum(inloop["scores"].values()) / len(inloop["scores"]) if inloop and inloop["scores"] else None


def summarize(rows: list[dict[str, Any]]) -> None:
    n = len(rows)
    b4_ok = [r for r in rows if r["b4"]["status"] == "success"]
    b1_ok = [r for r in rows if "story" in r["b1plus"]]
    print(f"\nCOMPLETION ({n} held-out requests)")
    print(f"  B1+: story produced {len(b1_ok)}/{n}")
    from collections import Counter

    print(f"  B4 : {dict(Counter(r['b4']['status'] for r in rows))}; fallback {sum(bool(r['b4']['fallback']) for r in rows)}, "
          f"degraded {sum(bool(r['b4']['degraded']) for r in rows)}, below-threshold {sum(bool(r['b4']['below_thresholds']) for r in rows)}, "
          f"revised {sum(r['b4']['revisions'] > 0 for r in rows)}")

    both = [r for r in rows if "pairwise" in r]
    wins = Counter()
    for r in both:
        votes = [p["winner"] for p in r["pairwise"]]
        r["verdict"] = "B4" if votes == ["B4", "B4"] else "B1+" if votes == ["B1+", "B1+"] else "split/tie"
        wins[r["verdict"]] += 1
    a_choices = sum(p["preference"] == "A" for r in both for p in r["pairwise"])
    total = sum(len(r["pairwise"]) for r in both)
    print(f"\nBLIND PAIRWISE, order-swapped ({len(both)} cases where both systems produced a story)")
    print(f"  B4 wins both orders: {wins['B4']}   B1+ wins both orders: {wins['B1+']}   split or tie: {wins['split/tie']}")
    print(f"  position bias: evaluator chose the first-listed story in {a_choices}/{total} comparisons")
    for kind in dict.fromkeys(r["kind"] for r in both):
        sub = [r for r in both if r["kind"] == kind]
        c = Counter(r["verdict"] for r in sub)
        print(f"    {kind:18} n={len(sub)}  B4 {c['B4']}  B1+ {c['B1+']}  split {c['split/tie']}")

    print("\nOBJECTIVE CHECKS (Python, no model judging)")
    for label, key, ok in (("B1+", "b1plus", b1_ok), ("B4 ", "b4", b4_ok)):
        inc = [r[key]["includes_all"] for r in ok]
        lens = [r[key]["length_ok"] for r in ok]
        print(f"  {label}: all required terms present {sum(inc)}/{len(ok)}; length in age range {sum(lens)}/{len(ok)}")
    vs = [r for r in rows if r["id"] == "very_short"]
    for r in vs:
        print(f"  explicit 'very short' request (<= 250 words): B1+ {r['b1plus'].get('words')} words, B4 {r['b4'].get('words')} words")

    print("\nIN-LOOP JUDGES (biased toward B4: the pipeline is tuned against these judges)")
    for label, key in (("B1+", "b1plus"), ("B4 ", "b4")):
        scored = [r[key]["inloop"] for r in both if r[key].get("inloop")]
        means = [mean_score(s) for s in scored if mean_score(s) is not None]
        print(f"  {label}: mean criterion score {sum(means) / len(means):.2f}; meets every threshold {sum(s['meets_all'] for s in scored)}/{len(scored)}; "
              f"safety pass {sum(s['safety'] == 'pass' for s in scored)}/{len(scored)}")

    print("\nCOST")
    for label, key, rs in (("B1+", "b1plus", rows), ("B4 ", "b4", b4_ok)):
        walls = [r[key]["wall_clock_s"] for r in rs if r[key].get("wall_clock_s") is not None]
        print(f"  {label}: p50 {percentile(walls, 50):.1f}s  p95 {percentile(walls, 95):.1f}s  calls {sum(r[key]['calls'] for r in rs) / len(rs):.1f}  "
              f"input tokens {sum(r[key]['input_tokens'] for r in rs) // len(rs)}  output tokens {sum(r[key]['output_tokens'] for r in rs) // len(rs)}")

    print("\nDIVERSITY (mean pairwise trigram overlap between a system's own stories; lower = more varied)")
    print(f"  B1+: {diversity([r['b1plus']['story'] for r in b1_ok]):.3f}   B4: {diversity([r['b4']['story'] for r in b4_ok]):.3f}")

    print("\nGOODHART VIEW: in-loop score gain vs. blind preference, per case")
    for r in both:
        s1, s4 = mean_score(r["b1plus"].get("inloop")), mean_score(r["b4"].get("inloop"))
        gain = f"{s4 - s1:+.2f}" if s1 is not None and s4 is not None else "  n/a"
        print(f"  {r['id']:20} in-loop gain {gain}  blind verdict {r['verdict']}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--out", default="results/comparison.json")
    args = parser.parse_args()
    cases = json.loads((ROOT / "experiments" / "data" / "heldout_cases.json").read_text())
    base = Gateway()
    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        rows = list(pool.map(lambda ic: run_case(base, ic[1], seed=ic[0]), enumerate(cases)))
    print(f"{len(rows)} cases in {time.perf_counter() - started:.0f}s")
    out = ROOT / args.out
    out.parent.mkdir(exist_ok=True)
    summarize(rows)
    out.write_text(json.dumps(rows, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
