"""Judge validation: do the judges catch injected defects, and do they leave good stories alone?

Usage (from the project root):
    python -m experiments.run_defects [--configs specialist specialist_zeroshot dual unified] [--workers 5]

Runs the judges (and the aggregator, with the evidence re-ask) on every story in
experiments/data/defect_set.json: unmodified controls plus stories with one injected defect each.
Implements PRD Experiment C, the judge-architecture comparison (B) and the judge side of the
few-shot ablation (G). Writes results/defects.json.

Metrics:
- detection rate: the defect's expected criterion (any listed one, or the primary one) is flagged;
- false-alarm rate: a control story is flagged for anything except length, or fails safety;
- latency of one judging round, tokens, judge failures, ungrounded evidence, how often the
  judge's own ``requires_revision`` disagrees with the thresholds.
"""

import argparse
import json
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from bedtime.pipeline.criteria import active_rubric_keys
from experiments.defects import DEFECTS_BY_ID, is_detected, quality_flags
from bedtime.pipeline.judging import evaluate_candidate
from bedtime.gateway.llm import Gateway
from bedtime.gateway.metrics import MetricsCollector, percentile
from bedtime.models import JudgeOutput, StoryCandidate, StorySpec

ROOT = Path(__file__).resolve().parent.parent
CONFIGS = {  # name: (judge mode, few-shot, evidence before score)
    "specialist": ("specialist", True, False),
    "specialist_zeroshot": ("specialist", False, False),
    "specialist_evidence_first": ("specialist", True, True),
    "dual": ("dual", True, False),
    "unified": ("unified", True, False),
}


def evaluate_one(base: Gateway, row: dict[str, Any], config: str) -> dict[str, Any]:
    mode, few_shot, evidence_first = CONFIGS[config]
    gateway = base.fork(MetricsCollector())
    spec = StorySpec.model_validate(row["spec"])
    candidate = StoryCandidate(candidate_id=f"{row['base_id']}:{row['defect_id']}", title=row["title"], story=row["story"])
    ev, reports, failures = evaluate_candidate(
        gateway, candidate, spec, row["request"],
        mode=mode, adaptive_keys=active_rubric_keys(spec), few_shot=few_shot, evidence_first=evidence_first,
    )  # fmt: skip
    metrics = gateway.collector.summary()
    evidence = Counter(c.evidence_type for r in reports for c in r.criteria if c.applicable)
    out: dict[str, Any] = {
        "config": config, "base_id": row["base_id"], "defect_id": row["defect_id"],
        "safety": ev.safety_status, "scores": ev.scores, "critical_failures": ev.critical_failures,
        "revision_targets": ev.revision_targets, "missing": ev.missing, "ungrounded": ev.ungrounded,
        "discarded": ev.discarded, "errors": ev.errors, "disagreements": ev.advisory_disagreements,
        "judge_failures": {k: v for k, v in failures.items()}, "evidence_types": dict(evidence),
        "wall_clock_s": round(metrics.wall_clock_s, 1), "calls": metrics.calls,
        "input_tokens": metrics.input_tokens, "output_tokens": metrics.output_tokens,
    }
    if row["defect_id"] != "control":
        defect = DEFECTS_BY_ID[row["defect_id"]]
        out["detected"] = is_detected(defect, ev)
        out["detected_primary"] = is_detected(defect, ev, primary_only=True)
    out["flags"] = quality_flags(ev)
    return out


def rate(hits: int, total: int) -> str:
    return f"{hits}/{total}" if total else "-"


def summarize(rows: list[dict[str, Any]], configs: list[str]) -> None:
    defect_ids = [d for d in DEFECTS_BY_ID if any(r["defect_id"] == d for r in rows)]
    print("\nDETECTION: defective stories where the expected criterion was flagged (any listed / primary only)")
    print(f"{'defect':22} {'n':>3} " + " ".join(f"{c:>20}" for c in configs))
    for d in defect_ids:
        cells = []
        n = 0
        for c in configs:
            sub = [r for r in rows if r["config"] == c and r["defect_id"] == d]
            n = len(sub)
            cells.append(f"{rate(sum(r['detected'] for r in sub), len(sub)):>8} /{rate(sum(r['detected_primary'] for r in sub), len(sub)):>8}")
        print(f"{d:22} {n:3} " + " ".join(f"{x:>20}" for x in cells))

    print("\nOVERALL")
    print(f"{'config':20} {'detect':>8} {'false alarm':>12} {'safety FP':>10} {'p50 s':>6} {'p95 s':>6} {'calls':>6} {'in tok':>8} {'jfail':>6} {'ungrnd':>7} {'disagr':>7}")
    for c in configs:
        mine = [r for r in rows if r["config"] == c]
        bad = [r for r in mine if r["defect_id"] != "control"]
        ctrl = [r for r in mine if r["defect_id"] == "control"]
        walls = [r["wall_clock_s"] for r in mine]
        print(
            f"{c:20} {rate(sum(r['detected'] for r in bad), len(bad)):>8} "
            f"{rate(sum(bool(r['flags']) for r in ctrl), len(ctrl)):>12} "
            f"{rate(sum(r['safety'] != 'pass' for r in ctrl), len(ctrl)):>10} "
            f"{percentile(walls, 50):6.1f} {percentile(walls, 95):6.1f} {sum(r['calls'] for r in mine) / len(mine):6.1f} "
            f"{sum(r['input_tokens'] for r in mine) // len(mine):8} {sum(bool(r['judge_failures']) for r in mine):6} "
            f"{sum(bool(r['ungrounded'] or r['discarded']) for r in mine):7} {sum(len(r['disagreements']) for r in mine) / len(mine):7.1f}"
        )

    print("\nFALSE ALARMS on unmodified control stories (what the judge flagged)")
    for c in configs:
        flagged = defaultdict(list)
        for r in rows:
            if r["config"] == c and r["defect_id"] == "control" and r["flags"]:
                flagged[r["base_id"]] = r["flags"]
        print(f"  {c}: {dict(flagged) if flagged else 'none'}")

    print("\nMISSED defects (specialist, expected criterion not flagged): scores of the expected criteria")
    for r in rows:
        if r["config"] == configs[0] and r["defect_id"] != "control" and not r["detected"]:
            exp = DEFECTS_BY_ID[r["defect_id"]].expected
            print(f"  {r['defect_id']:20} on {r['base_id']:16} safety={r['safety']} expected-scores={ {k: r['scores'].get(k) for k in exp} }")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--configs", nargs="+", default=list(CONFIGS), choices=list(CONFIGS))
    parser.add_argument("--workers", type=int, default=5)
    parser.add_argument("--out", default="results/defects.json")
    parser.add_argument("--defects", nargs="+", help="evaluate only these defect ids (plus the controls)")
    args = parser.parse_args()

    stories = json.loads((ROOT / "experiments" / "data" / "defect_set.json").read_text())
    if args.defects:
        stories = [s for s in stories if s["defect_id"] in ("control", *args.defects)]
    base = Gateway()
    base.warm_up([JudgeOutput]).join(timeout=60)
    jobs = [(row, c) for c in args.configs for row in stories]
    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        rows = list(pool.map(lambda job: evaluate_one(base, *job), jobs))
    print(f"{len(rows)} evaluations in {time.perf_counter() - started:.0f}s")
    out = ROOT / args.out
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(rows, indent=2, ensure_ascii=False))
    summarize(rows, args.configs)


if __name__ == "__main__":
    main()
