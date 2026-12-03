"""Architecture decomposition at length parity, with token usage per component.

Usage (from the project root):
    python -m experiments.ablation_parity [--cases experiments/data/heldout_cases.json] [--out results/ablation.json]

Systems, per request:
    B1+   one strong prompt (no length target)                 [the earlier baseline]
    B1+L  the same prompt with the pipeline's numeric length target (length parity)
    B2    architect + storyteller: the pipeline's FIRST DRAFT (free: taken from the B4 run)
    B4    the full pipeline's final story

Comparisons (blind, order-swapped, held-out evaluator; a system wins only by winning both orders):
    B1+ vs B1+L  - effect of the length target alone
    B1+L vs B2   - effect of explicit planning, at equal length
    B2 vs B4     - effect of judge-guided refinement (identical stories are not re-judged)
    B1+L vs B4   - combined architectural effect, at equal length

Also reports objective checks, richness counter-metrics, and tokens, calls and latency per component.
"""

import argparse
import json
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from bedtime.pipeline.audience import profile_for_age, resolve_length
from bedtime.pipeline.baseline import run_baseline
from experiments.blind import blind_compare, normalized, sign_test_p
from experiments.richness import average, named_characters
from bedtime.gateway.llm import Gateway, LLMError
from bedtime.gateway.metrics import MetricsCollector, percentile
from bedtime.models import StoryRequest
from bedtime.pipeline.orchestrator import PipelineConfig, tell_story

ROOT = Path(__file__).resolve().parent.parent
SYSTEMS = ["B1+", "B1+L", "B2", "B4"]
COMPARISONS = [("B1+", "B1+L"), ("B1+L", "B2"), ("B2", "B4"), ("B1+L", "B4")]


def checks(case: dict[str, Any], story: str, length: Any) -> dict[str, Any]:
    low = story.lower()
    words = len(story.split())
    return {
        "includes_all": all(t.lower() in low for t in case["must_include"]),
        "length_ok": length.status(words) == "ok",
        "words": words,
    }


def run_case(base: Gateway, case: dict[str, Any], seed: int) -> dict[str, Any]:
    age, request = case["target_age"], case["request"]
    length = resolve_length(request, profile_for_age(age), "new_story")
    row: dict[str, Any] = {"id": case["id"], "kind": case["kind"], "request": request, "target_age": age, "stories": {}}
    usage: dict[str, dict[str, Any]] = {}

    for label, kwargs in (("B1+", {}), ("B1+L", {"length": length})):
        gw = base.fork(MetricsCollector())
        try:
            row["stories"][label] = run_baseline(gw, request, age, plus=True, **kwargs).story
        except LLMError:
            continue
        s = gw.collector.summary()
        usage[label] = {"calls": s.calls, "input": s.input_tokens, "output": s.output_tokens, "wall": s.wall_clock_s}

    gw4 = base.fork(MetricsCollector())
    result = tell_story(gw4, StoryRequest(text=request, target_age=age), PipelineConfig(), seed=seed)
    row["b4_status"] = result.status
    if result.story and result.candidates:
        row["stories"]["B2"] = result.candidates[0].story  # the architect + storyteller draft
        row["stories"]["B4"] = result.story
        row["revisions"] = result.revisions
        m = result.metrics
        usage["B4"] = {"calls": m.calls, "input": m.input_tokens, "output": m.output_tokens, "wall": m.wall_clock_s}
        row["by_component"] = {
            str(c): {"calls": st.calls, "input": st.input_tokens, "output": st.output_tokens, "latency": st.total_latency_s}
            for c, st in m.by_component.items()
        }
    row["usage"] = usage
    row["checks"] = {k: checks(case, v, length) for k, v in row["stories"].items()}

    judge = base.fork(MetricsCollector())
    row["comparisons"] = [
        blind_compare(judge, request, age, x, row["stories"][x], y, row["stories"][y])
        for x, y in COMPARISONS
        if x in row["stories"] and y in row["stories"]
    ]
    return row


def summarize(rows: list[dict[str, Any]]) -> None:
    n = len(rows)
    print(f"\n{n} requests; B4 produced a story for {sum('B4' in r['stories'] for r in rows)}; "
          f"B2 equals B4 in {sum(normalized(r['stories'].get('B2', 'a')) == normalized(r['stories'].get('B4', 'b')) for r in rows)} cases")

    print("\nBLIND PAIRWISE (order-swapped; a system wins only by winning both orders)")
    print(f"  {'comparison':16} {'X wins':>7} {'Y wins':>7} {'split':>6} {'same':>5}   sign-test p   longer story won")
    for x, y in COMPARISONS:
        cs = [c for r in rows for c in r["comparisons"] if (c["x"], c["y"]) == (x, y)]
        cnt = Counter(c["verdict"] for c in cs)
        longer = total = 0
        for r in rows:
            for c in r["comparisons"]:
                if (c["x"], c["y"]) == (x, y) and c["verdict"] in (x, y):
                    wx, wy = len(r["stories"][x].split()), len(r["stories"][y].split())
                    if wx != wy:
                        total += 1
                        longer += (wx > wy) == (c["verdict"] == x)
        print(f"  {x + ' vs ' + y:16} {cnt[x]:>7} {cnt[y]:>7} {cnt['split/tie']:>6} {cnt['identical']:>5}   "
              f"{sign_test_p(cnt[x], cnt[y]):>8.2f}      {longer}/{total}")
    firsts = sum(c["first_choices"] for r in rows for c in r["comparisons"])
    calls = sum(2 for r in rows for c in r["comparisons"] if c["verdict"] != "identical")
    print(f"  evaluator chose the first-listed story in {firsts}/{calls} comparisons")

    print("\nOBJECTIVE CHECKS (Python)")
    for s in SYSTEMS:
        rs = [r for r in rows if s in r["checks"]]
        print(f"  {s:5} required terms present {sum(r['checks'][s]['includes_all'] for r in rs)}/{len(rs)}; "
              f"length rule met {sum(r['checks'][s]['length_ok'] for r in rs)}/{len(rs)}; mean words {sum(r['checks'][s]['words'] for r in rs) / len(rs):.0f}")

    print("\nRICHNESS COUNTER-METRICS (means; none of these measures quality)")
    keys = ["words", "lexical_variety", "distinct_bigrams", "dialogue_per_100_words", "named_characters", "mean_sentence_words"]
    print("  " + f"{'':6}" + "".join(f"{k[:14]:>16}" for k in keys))
    for s in SYSTEMS:
        avg = average([r["stories"][s] for r in rows if s in r["stories"]])
        print("  " + f"{s:6}" + "".join(f"{avg[k]:>16.2f}" for k in keys))
    print("  protagonist-name repetition across stories (share of stories whose main name is also used by another story):")
    for s in SYSTEMS:
        names = []
        for r in rows:
            if s in r["stories"]:
                counts: dict[str, int] = defaultdict(int)
                import re
                for w in re.findall(r"\b[A-Z][a-z]{2,}\b", r["stories"][s]):
                    counts[w] += 1
                req = r["request"]
                cand = [w for w, c in counts.items() if c >= 3 and w not in req and w not in ("The", "Then", "She", "But", "And", "They", "His", "Her", "One", "When", "With")]
                names.append(max(cand, key=lambda w: counts[w]) if cand else None)
        named = [x for x in names if x]
        rep = sum(1 for x in named if named.count(x) > 1)
        print(f"    {s:5} {rep}/{len(named)}   most common: {Counter(named).most_common(3)}")

    print("\nTOKENS, CALLS AND LATENCY PER COMPONENT (B4, mean per request)")
    comp: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    runs = [r for r in rows if "by_component" in r]
    for r in runs:
        for c, st in r["by_component"].items():
            for k in ("calls", "input", "output", "latency"):
                comp[c][k] += st[k] / len(runs)
    tot_in = sum(v["input"] for v in comp.values())
    tot_out = sum(v["output"] for v in comp.values())
    tot_lat = sum(v["latency"] for v in comp.values())
    print(f"  {'component':14} {'calls':>6} {'input tok':>10} {'% in':>6} {'output tok':>11} {'% out':>6} {'sum latency s':>14} {'% lat':>6}")
    for c, v in sorted(comp.items(), key=lambda kv: -kv[1]["input"]):
        print(f"  {c:14} {v['calls']:6.1f} {v['input']:10.0f} {100 * v['input'] / tot_in:5.0f}% {v['output']:11.0f} {100 * v['output'] / tot_out:5.0f}% {v['latency']:14.1f} {100 * v['latency'] / tot_lat:5.0f}%")
    print(f"  {'TOTAL':14} {sum(v['calls'] for v in comp.values()):6.1f} {tot_in:10.0f} {'':6} {tot_out:11.0f} {'':6} {tot_lat:14.1f}")
    print("\nSYSTEM TOTALS (mean per request)")
    for s in ("B1+", "B1+L", "B4"):
        us = [r["usage"][s] for r in rows if s in r["usage"]]
        walls = [u["wall"] for u in us]
        print(f"  {s:5} calls {sum(u['calls'] for u in us) / len(us):4.1f}  input {sum(u['input'] for u in us) / len(us):7.0f}  "
              f"output {sum(u['output'] for u in us) / len(us):6.0f}  wall p50 {percentile(walls, 50):5.1f}s p95 {percentile(walls, 95):5.1f}s")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--cases", default="experiments/data/heldout_cases.json")
    parser.add_argument("--out", default="results/ablation.json")
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    cases = json.loads((ROOT / args.cases).read_text())
    base = Gateway()
    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        rows = list(pool.map(lambda ic: run_case(base, ic[1], seed=ic[0]), enumerate(cases)))
    print(f"{len(rows)} cases in {time.perf_counter() - started:.0f}s")
    out = ROOT / args.out
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(rows, indent=2, ensure_ascii=False))
    summarize(rows)


if __name__ == "__main__":
    main()
