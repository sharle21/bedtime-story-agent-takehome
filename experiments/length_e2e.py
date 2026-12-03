"""Length requests end to end: does the served story actually meet the length? (EXPERIMENTS.md 49)

Usage (from the project root):
    python -m experiments.length_e2e [--workers 6]   -> results/length_e2e.json

experiments/architect_eval.py measures whether the length request is *read* correctly (row 49). This
script measures the separate question of whether the pipeline then *writes* a story within that
length. Cases are the length phrasings of experiments/data/architect_cases.json; for each, the full
pipeline runs once and we record the rule it used, the served story's word count, whether it is
inside the rule's limits, and how many revisions that took.
"""

import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from bedtime.gateway.llm import Gateway
from bedtime.gateway.metrics import MetricsCollector
from bedtime.models import StoryRequest, word_count
from bedtime.pipeline.audience import DEFAULT_PROFILE, resolve_length
from bedtime.pipeline.orchestrator import PipelineConfig, tell_story

ROOT = Path(__file__).resolve().parent.parent


def run(gw: Gateway, case: dict[str, Any]) -> dict[str, Any]:
    r = tell_story(gw.fork(MetricsCollector()), StoryRequest(text=case["request"], target_age=case["target_age"]),
                   PipelineConfig(), seed=5)  # fmt: skip
    out: dict[str, Any] = {"id": case["id"], "request": case["request"], "status": r.status, "revisions": r.revisions}
    if r.spec is None or r.spec.status != "ready":
        return out
    rule = resolve_length(
        case["request"], r.spec.audience_profile or DEFAULT_PROFILE, r.spec.operation, r.spec.length_request, keywords=False
    )
    low, high = rule.limits()
    words = word_count(r.story or "")
    out.update(
        rule={"source": rule.source, "low": rule.low, "high": rule.high, "strict": rule.strict,
              "accepted_range": [low, high]},
        words=words, within=r.story is not None and rule.status(words) == "ok",
        flagged=r.below_thresholds, failure=r.failure_reason,
    )  # fmt: skip
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=6)
    args = ap.parse_args()
    cases = json.loads((ROOT / "experiments" / "data" / "architect_cases.json").read_text())["length"]
    gw = Gateway()
    with ThreadPoolExecutor(args.workers) as pool:
        rows = list(pool.map(lambda c: run(gw, c), cases))
    for r in rows:
        rule = r.get("rule", {})
        print(f"{r['id']:18} {r['status']:9} rule {rule.get('source', '-'):11} {rule.get('accepted_range')} "
              f"words {r.get('words')} within {r.get('within')} revisions {r['revisions']}")  # fmt: skip
    asked = [r for r in rows if r.get("rule", {}).get("source") != "profile"]
    print(f"\nlength requests met: {sum(bool(r.get('within')) for r in asked)}/{len(asked)}; "
          f"controls within the age range: {sum(bool(r.get('within')) for r in rows if r not in asked)}/{len(rows) - len(asked)}")
    (ROOT / "results" / "length_e2e.json").write_text(json.dumps(rows, indent=2))
    print("wrote results/length_e2e.json")


if __name__ == "__main__":
    main()
