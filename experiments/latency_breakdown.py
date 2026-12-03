"""Where the time goes: time per pipeline step (EXPERIMENTS.md section 13).

Usage (from the project root):
    python -m experiments.latency_breakdown [--limit 10]   -> results/latency.json

Runs the first ``--limit`` held-out requests one at a time (so requests do not slow each other
down) and times each step from the gateway's call records. Calls of the same step that overlap
in time (the parallel judges) count once, as the time from the first start to the last end.
"""

import argparse
import json
import statistics
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

from bedtime.gateway.llm import Gateway
from bedtime.gateway.metrics import CallRecord, MetricsCollector
from bedtime.models import StoryRequest
from bedtime.pipeline.orchestrator import PipelineConfig, tell_story

ROOT = Path(__file__).resolve().parent.parent
STEPS = ("architect", "storyteller", "judges", "reviser")


def stage_times(records: list[CallRecord]) -> dict[str, float]:
    """Wall time per step, with overlapping calls of one step merged into a single stretch."""
    recs = sorted((r for r in records if r.critical_path), key=lambda r: r.start_s)
    times: dict[str, float] = defaultdict(float)
    i = 0
    while i < len(recs):
        comp, group = recs[i].component.value, [recs[i]]
        while i + len(group) < len(recs):
            nxt = recs[i + len(group)]
            if nxt.component.value != comp or nxt.start_s >= max(r.end_s for r in group):
                break
            group.append(nxt)
        name = "judges" if comp == "judge" else comp
        times[name] += max(r.end_s for r in group) - min(r.start_s for r in group)
        if comp == "judge":
            times["judge_fastest"] += min(r.latency_s for r in group)
            times["judge_slowest"] += max(r.latency_s for r in group)
        i += len(group)
    return dict(times)


def run(gw: Gateway, case: dict[str, Any]) -> dict[str, Any]:
    fork = gw.fork(MetricsCollector())
    started = time.perf_counter()
    result = tell_story(fork, StoryRequest(text=case["request"], target_age=case.get("target_age")), PipelineConfig(), seed=7)
    total = time.perf_counter() - started
    stages = stage_times(fork.collector.records)
    stages["python_and_other"] = total - sum(stages.get(s, 0.0) for s in (*STEPS, "memory", "fallback"))
    summary = fork.collector.summary()
    tokens = {k.value: {"calls": v.calls, "input": v.input_tokens, "output": v.output_tokens, "cached": v.cache_read_tokens}
              for k, v in summary.by_component.items()}  # fmt: skip
    return {"id": case["id"], "status": result.status, "revisions": result.revisions, "total_s": round(total, 2),
            "stages_s": {k: round(v, 2) for k, v in stages.items()}, "calls": summary.calls, "tokens": tokens}  # fmt: skip


def report(rows: list[dict[str, Any]]) -> None:
    totals = [r["total_s"] for r in rows]
    print(f"\n{len(rows)} requests: middle {statistics.median(totals):.1f} s, fastest {min(totals):.1f} s, "
          f"slowest {max(totals):.1f} s, {statistics.mean(r['calls'] for r in rows):.1f} calls each")  # fmt: skip
    for label, group in (("no fixing", [r for r in rows if r["revisions"] == 0]), ("fixed", [r for r in rows if r["revisions"]])):
        if not group:
            continue
        steps = ", ".join(f"{s} {statistics.mean(r['stages_s'].get(s, 0.0) for r in group):.1f} s" for s in STEPS)
        print(f"{label} ({len(group)}): middle {statistics.median(r['total_s'] for r in group):.1f} s; {steps}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=10)
    ap.add_argument("--out", default="results/latency.json")
    args = ap.parse_args()
    cases = json.loads((ROOT / "experiments" / "data" / "heldout_cases.json").read_text())[: args.limit]
    gw = Gateway()
    rows = []
    for case in cases:  # one at a time on purpose
        rows.append(run(gw, case))
        r = rows[-1]
        print(f"{r['id']:22} {r['total_s']:5.1f} s  fixes {r['revisions']}  "
              + "  ".join(f"{k} {v:.1f}" for k, v in r["stages_s"].items()), flush=True)  # fmt: skip
    report(rows)
    (ROOT / args.out).write_text(json.dumps(rows, indent=2))
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
