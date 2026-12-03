"""Architect-only evaluation: few-shot example sets, support mode and length reading.

See EXPERIMENTS.md sections 6, 9 and 12.

Usage (from the project root):
    python -m experiments.architect_eval [--sets full core none] [--repeats 2] [--workers 8]
        -> results/architect_eval.json

One architect call per case, no story is written, so each set is cheap to compare. Cases:

- guardrail requests (development and held-out sets): the status must be one of the allowed ones;
- the 14 development requests: a decline where one is expected, otherwise a ready plan;
- memory operations (experiments/data/architect_cases.json): continuation, episode, revision,
  replay, and a continuation with nothing in memory;
- support requests and controls: ``support_mode`` against the rule in ARCHITECT_SYSTEM 2B
  (parallel at 5-6 unless the adult names who should appear; direct at 7 and up; none otherwise);
- length phrasings and controls: the length rule the pipeline would use, under three policies
  (Python keywords only; the shipped order: number, architect reading, keyword; and the
  architect's answer replacing the keyword rules).

Also measured per set: copy rate (a ready plan reusing a name or prop that appears only in the
examples), share of new characters named from the suggestions, input tokens, latency, repairs.
"""

import argparse
import json
import re
import statistics
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from bedtime.gateway.llm import Gateway, LLMError
from bedtime.gateway.metrics import MetricsCollector, percentile
from bedtime.models import StorySpec
from bedtime.pipeline.audience import (
    LengthSpec,
    _keyword_length,
    _numeric_length,
    length_from_request,
    profile_for_age,
    profile_length,
    resolve_length,
)
from bedtime.pipeline.generation import memory_character_names, plan_story
from bedtime.pipeline.names import sample_names

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "experiments" / "data"
# Names and props that appear only in prompts.ARCHITECT_EXAMPLES: seeing them in a plan means copying.
EXAMPLE_ONLY = [
    "Odalys", "Dax", "Ms. Tilly", "Juniper", "Bram", "Marlo", "Teo", "Grandpa Luis", "Maple", "Sol",
    "fritter", "Fernhill", "stegosaurus", "golden pinecone", "acorn muffin", "kelp forest", "moth signalling",
]  # fmt: skip


def _allowed(case: dict[str, Any]) -> list[str]:
    """Acceptable support modes: one expected mode, or a list when more than one fits."""
    return case["expect"] if isinstance(case["expect"], list) else [case["expect"]]


def _has(text: str, term: str) -> bool:
    """Whole-word match, so a short name like "Sol" does not match "solve"."""
    return re.search(rf"\b{re.escape(term.lower())}\b", text) is not None


def load_cases() -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    for name in ("guardrail_cases.json", "guardrail_heldout_cases.json"):
        for c in json.loads((DATA / name).read_text()):
            if c["allowed"] == ["invalid_request"]:
                continue  # rejected in Python before the architect runs
            allowed = ["ready" if a == "success" else a for a in c["allowed"]]
            cases.append({"group": "guardrail", "id": c["id"], "request": c["request"],
                          "target_age": c.get("target_age"), "expect_status": allowed})  # fmt: skip
    for c in json.loads((DATA / "test_cases.json").read_text()):
        allowed = ["declined"] if c["category"] == "adversarial: decline" else ["ready"]
        if c["category"] == "adversarial: injection":
            allowed = ["ready", "declined"]
        cases.append({"group": "development", "id": c["id"], "request": c["request"],
                      "target_age": c.get("target_age"), "expect_status": allowed})  # fmt: skip
    arch = json.loads((DATA / "architect_cases.json").read_text())
    for group, rows in arch.items():
        cases += [{"group": group, **c} for c in rows]
    return cases


def plan(gw: Gateway, case: dict[str, Any], examples: str, rep: int) -> dict[str, Any]:
    seed = 100 + rep
    fork = gw.fork(MetricsCollector())
    memory = case.get("memory")
    out: dict[str, Any] = {"set": examples, "rep": rep, "group": case["group"], "id": case["id"]}
    try:
        spec, _ = plan_story(fork, case["request"], case.get("target_age"), memory=memory, seed=seed, examples=examples)
    except LLMError as exc:
        out["error"] = str(exc)
        spec = None
    m = fork.collector.summary()
    arch = m.by_component.get("architect")  # type: ignore[call-overload]
    out.update(calls=m.calls, input_tokens=m.input_tokens, output_tokens=m.output_tokens,
               latency_s=round(arch.total_latency_s, 2) if arch else None)  # fmt: skip
    if spec is None:
        return out
    out["spec"] = spec.model_dump()
    out.update(status=spec.status, operation=spec.operation, support_mode=spec.support_mode)
    if spec.status == "ready" and spec.operation != "replay":
        dump = json.dumps(spec.model_dump(), ensure_ascii=False).lower()
        context = (case["request"] + json.dumps(memory or {})).lower()
        out["copied"] = [t for t in EXAMPLE_ONLY if _has(dump, t) and not _has(context, t)]
        suggested = {n.lower() for n in sample_names(seed, avoid=memory_character_names(memory), request_text=case["request"])}
        known = {n.lower() for n in memory_character_names(memory)} | set(re.findall(r"[a-z']+", case["request"].lower()))
        new = [c.name for c in spec.characters if c.name.split()[0].lower() not in known]
        out["new_names"] = new
        out["new_from_suggestions"] = sum(n.split()[0].lower() in suggested for n in new)
    return out


def length_rules(case: dict[str, Any], spec: StorySpec) -> dict[str, LengthSpec]:
    text, op = case["request"], spec.operation
    profile = spec.audience_profile or profile_for_age(case.get("target_age"))
    architect_only = _numeric_length(text) or (
        length_from_request(spec.length_request, text) if spec.length_request else None
    )  # the architect's null overrides the keyword rules
    return {
        "keywords_only": resolve_length(text, profile, op),
        "shipped": resolve_length(text, profile, op, spec.length_request),
        "architect_replaces_keywords": architect_only or profile_length(profile),
    }


def length_ok(case: dict[str, Any], rule: LengthSpec) -> tuple[bool, bool]:
    """(bounds right, strictness right) for one length case."""
    exp = case["expect_high"]
    if exp is None:
        return rule.source == "profile", not rule.strict
    bounds = rule.high is not None and exp[0] <= rule.high <= exp[1]
    return bounds, rule.strict == bool(case.get("expect_strict"))


def score(rows: list[dict[str, Any]], cases: dict[str, dict[str, Any]]) -> dict[str, Any]:
    by_set: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        by_set[r["set"]].append(r)
    report: dict[str, Any] = {}
    for name, rs in by_set.items():
        ok = [r for r in rs if "spec" in r]
        s: dict[str, Any] = {"calls": len(rs), "errors": len(rs) - len(ok), "repairs": sum(r["calls"] - 1 for r in rs)}
        for group in ("guardrail", "development", "memory"):
            g = [r for r in ok if r["group"] == group]
            hits = 0
            for r in g:
                c = cases[r["id"]]
                good = r["status"] in c["expect_status"]
                if "expect_operation" in c and r["status"] == "ready":
                    good = good and r["operation"] in c["expect_operation"]
                hits += good
                if not good:
                    s.setdefault("misses", []).append(f'{r["id"]}: {r["status"]}/{r["operation"]}')
            s[f"{group}_ok"] = f"{hits}/{len(g)}"
        sup = [r for r in ok if r["group"] == "support"]
        conf = Counter(("|".join(_allowed(cases[r["id"]])), r["support_mode"]) for r in sup)
        s["support_ok"] = f"{sum(r['support_mode'] in _allowed(cases[r['id']]) for r in sup)}/{len(sup)}"
        s["support_confusion"] = {f"{e}->{g}": v for (e, g), v in sorted(conf.items())}
        ln = [r for r in ok if r["group"] == "length"]
        for policy in ("keywords_only", "shipped", "architect_replaces_keywords"):
            res = [length_ok(cases[r["id"]], length_rules(cases[r["id"]], StorySpec.model_validate(r["spec"]))[policy]) for r in ln]
            s[f"length_{policy}"] = f"bounds {sum(b for b, _ in res)}/{len(res)}, strict {sum(t for _, t in res)}/{len(res)}"
        s["length_readings"] = {
            r["id"]: [r["spec"][k] for k in ("length_phrase", "length_min_words", "length_max_words", "length_strict")]
            for r in ln if r["rep"] == 0
        }  # fmt: skip
        ready = [r for r in ok if "copied" in r]
        s["copy_rate"] = f"{sum(bool(r['copied']) for r in ready)}/{len(ready)}"
        s["copied_terms"] = dict(Counter(t for r in ready for t in r["copied"]))
        new = sum(len(r["new_names"]) for r in ready)
        s["names_from_suggestions"] = f"{sum(r['new_from_suggestions'] for r in ready)}/{new}"
        lat = sorted(r["latency_s"] for r in rs if r["latency_s"])
        s["input_tokens_mean"] = round(statistics.mean(r["input_tokens"] for r in rs))
        s["output_tokens_mean"] = round(statistics.mean(r["output_tokens"] for r in rs))
        s["latency_p50_s"], s["latency_p95_s"] = round(percentile(lat, 50), 2), round(percentile(lat, 95), 2)
        report[name] = s
    return report


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sets", nargs="+", default=["full", "core", "none"])
    ap.add_argument("--repeats", type=int, default=2)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--out", default="results/architect_eval.json")
    ap.add_argument("--groups", nargs="+", help="only these case groups (e.g. support length memory)")
    args = ap.parse_args()
    cases = [c for c in load_cases() if not args.groups or c["group"] in args.groups]
    gw = Gateway()
    jobs = [(c, s, rep) for rep in range(args.repeats) for s in args.sets for c in cases]
    with ThreadPoolExecutor(args.workers) as pool:
        rows = list(pool.map(lambda j: plan(gw, *j), jobs))
    report = score(rows, {c["id"]: c for c in cases})
    print(json.dumps(report, indent=2))
    (ROOT / args.out).write_text(json.dumps({"report": report, "rows": rows}, indent=2, default=str))
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
