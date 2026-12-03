"""Run pipeline variants on the test cases in parallel; report latency, tokens, revisions.

Usage (from the project root):
    python -m experiments.run_pipeline [--variants b4 b2 b4_dual b4_unified] [--workers 4]
        [--cases experiments/data/test_cases.json] [--out results/pipeline.json]

Variants (PRD Experiment A and B):
    b2          architect + storyteller, no judging
    b4          full pipeline, specialist judges (4 parallel calls)
    b4_dual     full pipeline, 2 judge calls
    b4_unified  full pipeline, 1 judge call
"""

import argparse
import json
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import Any

from bedtime.pipeline.audience import is_out_of_range, length_status, profile_for_age
from bedtime.gateway.llm import Gateway
from bedtime.gateway.metrics import MetricsCollector, percentile
from bedtime.models import StoryRequest
from bedtime.pipeline.orchestrator import PipelineConfig, tell_story

ROOT = Path(__file__).resolve().parent.parent
BASE = PipelineConfig()
VARIANTS: dict[str, PipelineConfig] = {
    "b2": replace(BASE, evaluate=False),
    "b4": BASE,
    "b4_dual": replace(BASE, judge_mode="dual"),
    "b4_unified": replace(BASE, judge_mode="unified"),
}


def run_one(base: Gateway, case: dict[str, Any], variant: str) -> dict[str, Any]:
    gateway = base.fork(MetricsCollector())
    age = case.get("target_age")
    result = tell_story(
        gateway, StoryRequest(text=case["request"], target_age=age), VARIANTS[variant], seed=hash(case["id"]) % 10_000
    )
    s = result.metrics
    profile = profile_for_age(age)
    return {
        "id": case["id"],
        "category": case["category"],
        "variant": variant,
        "request": case["request"],
        "target_age": age,
        "age_clamped": is_out_of_range(age),
        "status": result.status,
        "title": result.title,
        "story": result.story,
        "user_message": result.user_message,
        "revisions": result.revisions,
        "degraded": result.degraded,
        "length_status": length_status(result.story, profile) if result.story else None,
        "word_count": len(result.story.split()) if result.story else None,
        "techniques": result.techniques,
        "spec_intent": result.spec.intent.model_dump() if result.spec and result.spec.intent else None,
        "safety_adaptations": result.spec.safety_adaptations if result.spec else [],
        "trace": result.trace,
        "wall_clock_s": round(s.wall_clock_s, 2) if s else None,
        "serial_hops": s.serial_hops if s else None,
        "calls": s.calls if s else None,
        "input_tokens": s.input_tokens if s else None,
        "output_tokens": s.output_tokens if s else None,
    }


def summarize(records: list[dict[str, Any]], variant: str) -> str:
    rows = [r for r in records if r["variant"] == variant]
    ok = [r for r in rows if r["status"] == "success"]
    walls = [r["wall_clock_s"] for r in rows if r["wall_clock_s"] is not None]
    n = max(len(rows), 1)
    return (
        f"{variant:11} {len(rows):4} {len(ok):5} {sum(r['status'] in ('declined', 'clarification_needed') for r in rows):5} "
        f"{sum(r['status'] == 'failed' for r in rows):5} "
        f"{percentile(walls, 50):6.1f} {percentile(walls, 95):6.1f} "
        f"{sum(r['calls'] for r in rows) / n:6.1f} {sum(r['input_tokens'] for r in rows) // n:8} "
        f"{sum(r['output_tokens'] for r in rows) // n:8} "
        f"{sum(r['revisions'] > 0 for r in rows):4}/{len(rows):<3} "
        f"{sum(r['length_status'] == 'ok' for r in ok):3}/{len(ok):<3}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--variants", nargs="+", default=["b4"], choices=list(VARIANTS))
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--cases", default="experiments/data/test_cases.json")
    parser.add_argument("--out", default="results/pipeline.json")
    args = parser.parse_args()

    cases = json.loads((ROOT / args.cases).read_text())
    base = Gateway()
    jobs = [(case, v) for v in args.variants for case in cases]
    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        records = list(pool.map(lambda job: run_one(base, *job), jobs))
    total = time.perf_counter() - started

    out = ROOT / args.out
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(records, indent=2, ensure_ascii=False))
    print(f"\n{len(records)} runs in {total:.1f}s with {args.workers} workers -> {args.out}\n")
    print(f"{'variant':11} {'runs':>4} {'story':>5} {'safe':>5} {'fail':>5} {'p50 s':>6} {'p95 s':>6} {'calls':>6} {'in tok':>8} {'out tok':>8} {'revised':>8} {'len ok':>7}")
    for v in args.variants:
        print(summarize(records, v))
    print("\nsafe = declined or clarification (handled without a story); fail = graceful failure")


if __name__ == "__main__":
    main()
