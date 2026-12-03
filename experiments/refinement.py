"""Does fixing a story help? (EXPERIMENTS.md section 4), with a blind check against proxy gaming.

Usage (from the project root):
    python -m experiments.refinement [--workers 5] [--out results/refinement.json]

For every story in experiments/data/defect_set.json (controls and defective): run the pipeline's own
judge, revise and re-judge steps once, then compare ORIGINAL vs REVISED with the blind held-out
evaluator (order-swapped, differently prompted, no rubric). Reports whether revision

- fixed the defect according to our judges (in-loop),
- fixed it according to Python ground truth (duplicated paragraphs, renamed hero),
- is preferred blind (the independent measure),
- caused regressions (criteria that dropped by a point),

and whether in-loop score gains predict blind preference (the proxy-optimization check).
"""

import argparse
import json
import re
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from bedtime.pipeline.audience import resolve_length
from bedtime.pipeline.criteria import active_rubric_keys
from bedtime.pipeline.evaluation import build_revision_brief
from experiments.blind import blind_compare
from experiments.defects import DEFECTS_BY_ID, is_detected
from bedtime.pipeline.generation import revise_story
from bedtime.pipeline.guardrails import check_output, check_story_names
from bedtime.pipeline.judging import evaluate_candidate
from bedtime.gateway.llm import Gateway, LLMError
from bedtime.gateway.metrics import MetricsCollector
from bedtime.models import EvaluationReport, StoryCandidate, StorySpec

ROOT = Path(__file__).resolve().parent.parent


def duplicate_paragraphs(story: str) -> int:
    """Paragraphs of 15 or more words that appear more than once (ground truth for repeated_paragraph)."""
    paras = [" ".join(p.split()) for p in story.split("\n\n") if len(p.split()) >= 15]
    return sum(c - 1 for c in Counter(paras).values() if c > 1)


def regressions(before: EvaluationReport, after: EvaluationReport) -> list[str]:
    """Criteria that dropped by a full point after revision."""
    return [c for c, s in after.scores.items() if c in before.scores and s <= before.scores[c] - 1]


def mean_score(ev: EvaluationReport) -> float:
    return sum(ev.scores.values()) / len(ev.scores) if ev.scores else 0.0


def run_one(base: Gateway, row: dict[str, Any]) -> dict[str, Any]:
    spec = StorySpec.model_validate(row["spec"])
    profile, request = spec.audience_profile or "general_5_10", row["request"]
    length = resolve_length(request, profile, "new_story")
    names = [c.name for c in spec.characters]
    original = StoryCandidate(candidate_id="original", title=row["title"], story=row["story"])

    def evaluate(cand: StoryCandidate) -> tuple[EvaluationReport, list]:  # type: ignore[type-arg]
        guard = check_output(cand.title, cand.story) + check_story_names(cand.story, names, request)
        ev, reports, _ = evaluate_candidate(
            base.fork(MetricsCollector()), cand, spec, request,
            mode="specialist", adaptive_keys=active_rubric_keys(spec), guard_issues=guard, length=length,
        )  # fmt: skip
        return ev, reports

    ev0, reports0 = evaluate(original)
    out: dict[str, Any] = {
        "base_id": row["base_id"], "defect_id": row["defect_id"], "revised": False,
        "before": {"decision": ev0.decision, "safety": ev0.safety_status, "critical": ev0.critical_failures, "targets": ev0.revision_targets, "mean": round(mean_score(ev0), 3)},
        "dup_before": duplicate_paragraphs(row["story"]), "name_issues_before": len(check_story_names(row["story"], names, request)),
    }
    defect = DEFECTS_BY_ID.get(row["defect_id"])
    if defect:
        out["flagged_before"] = is_detected(defect, ev0)
    if ev0.decision == "accept":
        return out
    brief = build_revision_brief(original, reports0, ev0, audience_profile=profile, length=length)
    if not brief.changes:
        out["no_actionable_feedback"] = True
        return out
    try:
        revised = revise_story(base.fork(MetricsCollector()), original, spec, brief, request, length=length)
    except LLMError as exc:
        out["error"] = str(exc)
        return out
    cand1 = StoryCandidate(candidate_id="revised", parent_candidate_id="original", title=revised.title, story=revised.story, revision_number=1)
    ev1, _ = evaluate(cand1)
    blind = blind_compare(base.fork(MetricsCollector()), request, row.get("target_age"), "revised", revised.story, "original", row["story"])
    out.update(
        revised=True,
        after={"decision": ev1.decision, "safety": ev1.safety_status, "critical": ev1.critical_failures, "targets": ev1.revision_targets, "mean": round(mean_score(ev1), 3)},
        gain=round(mean_score(ev1) - mean_score(ev0), 3), regressions=regressions(ev0, ev1),
        words_before=len(row["story"].split()), words_after=len(revised.story.split()),
        dup_after=duplicate_paragraphs(revised.story), name_issues_after=len(check_story_names(revised.story, names, request)),
        blind=blind["verdict"], instructions=[c.instruction for c in brief.changes][:3],
    )
    if defect:
        out["flagged_after"] = is_detected(defect, ev1)
    return out


def summarize(rows: list[dict[str, Any]]) -> None:
    controls = [r for r in rows if r["defect_id"] == "control"]
    bad = [r for r in rows if r["defect_id"] != "control"]
    rev = [r for r in bad if r["revised"]]
    print(f"\n{len(bad)} defective stories: judges flagged and revised {len(rev)}; "
          f"missed (accepted as is) {sum(not r['revised'] and not r.get('no_actionable_feedback') for r in bad)}; "
          f"nothing actionable {sum(bool(r.get('no_actionable_feedback')) for r in bad)}")
    print(f"{len(controls)} unmodified controls: needlessly revised {sum(r['revised'] for r in controls)}")

    print("\nBY DEFECT (revised stories only)")
    print(f"  {'defect':30} {'n':>3} {'revised':>8} {'judges: fixed':>14} {'blind: revised/orig/split':>26} {'mean in-loop gain':>18} {'regress':>8}")
    by: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in bad:
        by[r["defect_id"]].append(r)
    for d, rs in by.items():
        rv = [r for r in rs if r["revised"]]
        fixed = sum(1 for r in rv if r.get("flagged_before") and not r.get("flagged_after"))
        before = sum(1 for r in rv if r.get("flagged_before"))
        c = Counter(r["blind"] for r in rv)
        gain = sum(r["gain"] for r in rv) / len(rv) if rv else float("nan")
        reg = sum(len(r["regressions"]) for r in rv) / len(rv) if rv else float("nan")
        print(f"  {d:30} {len(rs):3} {len(rv):8} {fixed:>6}/{before:<6}   {c['revised']:>7}/{c['original']:<7}/{c['split/tie']:<7} {gain:18.2f} {reg:8.2f}")

    allrev = rev
    c = Counter(r["blind"] for r in allrev)
    print(f"\nOVERALL blind preference, revised vs original: revised wins both orders {c['revised']}, original {c['original']}, split {c['split/tie']} (of {len(allrev)})")
    print(f"  mean in-loop gain {sum(r['gain'] for r in allrev) / len(allrev):+.2f}; stories with at least one regression: {sum(bool(r['regressions']) for r in allrev)}/{len(allrev)}")
    print(f"  safety after revision: {Counter(r['after']['safety'] for r in allrev)}; word count change mean {sum(r['words_after'] - r['words_before'] for r in allrev) / len(allrev):+.0f}")

    print("\nGROUND TRUTH from Python (no judge)")
    rp = [r for r in rev if r["defect_id"] == "repeated_paragraph"]
    nm = [r for r in rev if r["defect_id"] == "name_change"]
    print(f"  repeated paragraphs: duplicated before {sum(r['dup_before'] > 0 for r in rp)}/{len(rp)} -> after {sum(r['dup_after'] > 0 for r in rp)}/{len(rp)}")
    print(f"  renamed protagonist: flagged before {sum(r['name_issues_before'] > 0 for r in nm)}/{len(nm)} -> after {sum(r['name_issues_after'] > 0 for r in nm)}/{len(nm)}")

    print("\nPROXY CHECK: does the in-loop gain predict the blind verdict?")
    for verdict in ("revised", "original", "split/tie"):
        gs = [r["gain"] for r in allrev if r["blind"] == verdict]
        print(f"  blind verdict {verdict:10} n={len(gs):3}  mean in-loop gain {sum(gs) / len(gs):+.3f}" if gs else f"  blind verdict {verdict:10} n=  0")
    cr = [r for r in controls if r["revised"]]
    if cr:
        cc = Counter(r["blind"] for r in cr)
        print(f"\nNEEDLESS revisions of good stories: {len(cr)}; blind: revised {cc['revised']}, original {cc['original']}, split {cc['split/tie']}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--workers", type=int, default=5)
    parser.add_argument("--out", default="results/refinement.json")
    parser.add_argument("--limit", type=int, help="only the first N stories (for a quick check)")
    args = parser.parse_args()
    rows = json.loads((ROOT / "experiments" / "data" / "defect_set.json").read_text())[: args.limit]
    base = Gateway()
    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        results = list(pool.map(lambda r: run_one(base, r), rows))
    print(f"{len(results)} stories in {time.perf_counter() - started:.0f}s")
    out = ROOT / args.out
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(results, indent=2, ensure_ascii=False))
    summarize(results)


if __name__ == "__main__":
    main()
