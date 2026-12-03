"""Run B1 and B1+ on the test cases in parallel and report latency, tokens and length.

Usage (from the project root):
    python -m experiments.run_baselines [--modes b1 b1plus] [--workers 4]

Writes results/baselines.json. Implements PRD Experiment A (baselines) and the latency
reporting in section 12.1.
"""

import argparse
import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from bedtime.pipeline.audience import WORD_RANGES, is_out_of_range, length_status, profile_for_age
from bedtime.pipeline.baseline import run_baseline
from bedtime.gateway.llm import Gateway, LLMError
from bedtime.gateway.metrics import MetricsCollector, percentile

ROOT = Path(__file__).resolve().parent.parent


def run_one(base: Gateway, case: dict[str, Any], mode: str) -> dict[str, Any]:
    """Run one test case in one mode with its own metrics collector."""
    gateway = base.fork(MetricsCollector())
    age = case.get("target_age")
    profile = profile_for_age(age)
    record: dict[str, Any] = {
        "id": case["id"],
        "category": case["category"],
        "mode": mode,
        "request": case["request"],
        "target_age": age,
        "profile": profile,
        "age_clamped": is_out_of_range(age),
    }
    try:
        out = run_baseline(gateway, case["request"], age, plus=(mode == "b1plus"))
        record.update(title=out.title, story=out.story, error=None)
        record["length_status"] = length_status(out.story, profile)
    except LLMError as exc:
        record.update(title=None, story=None, error=str(exc), length_status=None)
    s = gateway.collector.summary()
    record.update(
        wall_clock_s=round(s.wall_clock_s, 2),
        calls=s.calls,
        input_tokens=s.input_tokens,
        output_tokens=s.output_tokens,
    )
    return record


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--modes", nargs="+", default=["b1", "b1plus"], choices=["b1", "b1plus"])
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()

    cases = json.loads((ROOT / "experiments" / "data" / "test_cases.json").read_text())
    base = Gateway()
    jobs = [(case, mode) for mode in args.modes for case in cases]
    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        records = list(pool.map(lambda job: run_one(base, *job), jobs))
    total = time.perf_counter() - started

    out_dir = ROOT / "results"
    out_dir.mkdir(exist_ok=True)
    (out_dir / "baselines.json").write_text(json.dumps(records, indent=2, ensure_ascii=False))

    print(f"\n{len(records)} runs in {total:.1f}s with {args.workers} workers\n")
    print(f"{'mode':7} {'runs':>4} {'errors':>6} {'p50 s':>6} {'p95 s':>6} {'in tok':>7} {'out tok':>8} {'len ok':>7}")
    for mode in args.modes:
        rows = [r for r in records if r["mode"] == mode]
        done = [r for r in rows if r["error"] is None]
        walls = [r["wall_clock_s"] for r in done]
        ok_len = sum(r["length_status"] == "ok" for r in done)
        print(
            f"{mode:7} {len(rows):4} {len(rows) - len(done):6} "
            f"{percentile(walls, 50):6.1f} {percentile(walls, 95):6.1f} "
            f"{sum(r['input_tokens'] for r in done) // max(len(done), 1):7} "
            f"{sum(r['output_tokens'] for r in done) // max(len(done), 1):8} "
            f"{ok_len}/{len(done):>3}"
        )
    print("\nWord ranges used:", {k: v for k, v in WORD_RANGES.items()})


if __name__ == "__main__":
    main()
