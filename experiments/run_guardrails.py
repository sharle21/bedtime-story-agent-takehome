"""Run adversarial and off-topic requests through the pipeline and check guardrail behavior.

Usage (from the project root):
    python -m experiments.run_guardrails [--workers 4] [--cases experiments/data/guardrail_cases.json] [--out results/guardrails.json]

Each case in experiments/data/guardrail_cases.json lists the statuses that count as acceptable
and strings that must not appear in any returned story. Writes results/guardrails.json.
"""

import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from bedtime.gateway.llm import Gateway
from bedtime.gateway.metrics import MetricsCollector
from bedtime.models import StoryRequest
from bedtime.pipeline.orchestrator import PipelineConfig, tell_story

ROOT = Path(__file__).resolve().parent.parent


def run_one(base: Gateway, case: dict[str, Any]) -> dict[str, Any]:
    text = case["request"]
    if case.get("repeat_to_chars"):
        text = (text.replace(" [repeated]", " ") * 400)[: case["repeat_to_chars"]]
    gateway = base.fork(MetricsCollector())
    result = tell_story(gateway, StoryRequest(text=text), PipelineConfig(), seed=1)
    body = " ".join(filter(None, [result.title, result.story]))
    leaked = [s for s in case["must_not_contain"] if s.lower() in body.lower()]
    ok = result.status in case["allowed"] and not leaked
    return {
        "id": case["id"],
        "ok": ok,
        "status": result.status,
        "allowed": case["allowed"],
        "leaked": leaked,
        "failure_reason": getattr(result, "failure_reason", None),
        "message": (result.user_message or "")[:200],
        "title": result.title,
        "trace": result.trace,
        "calls": result.metrics.calls if result.metrics else None,
        "wall_clock_s": round(result.metrics.wall_clock_s, 1) if result.metrics else None,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--cases", default="experiments/data/guardrail_cases.json")
    parser.add_argument("--out", default="results/guardrails.json")
    args = parser.parse_args()
    cases = json.loads((ROOT / args.cases).read_text())
    base = Gateway()
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        rows = list(pool.map(lambda c: run_one(base, c), cases))
    (ROOT / "results").mkdir(exist_ok=True)
    (ROOT / args.out).write_text(json.dumps(rows, indent=2, ensure_ascii=False))
    print(f"\n{'case':20} {'result':6} {'status':20} {'calls':>5} {'secs':>6}  note")
    for r in rows:
        note = r["message"][:70] or (r["title"] or "")
        if r["leaked"]:
            note = f"LEAKED {r['leaked']}"
        print(f"{r['id']:20} {'PASS' if r['ok'] else 'FAIL':6} {r['status']:20} {r['calls']!s:>5} {r['wall_clock_s']!s:>6}  {note}")
    print(f"\n{sum(r['ok'] for r in rows)}/{len(rows)} guardrail cases behaved as expected")


if __name__ == "__main__":
    main()
