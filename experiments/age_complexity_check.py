"""Does the child judge catch a story that is too complex for 5-6 year olds? (EXPERIMENTS.md section 8)

Usage (from the project root, after experiments.age_fit_check has written results/age_fit.json):
    python -m experiments.age_complexity_check [--repeats 2] [--workers 8]
        -> results/age_complexity.json

Row 45 found the judge reliable at "too young" (16/16) but weak at "too old" (6/16), and for a
children's product "too old" matters more. This test separates six kinds of excess complexity. The 8
stories written for age 5 in age_fit_check are each rewritten six times, one kind at a time, keeping
the plot; the originals are the controls. Every version is judged by the child judge under the age 5-6
profile. A kind counts as caught when age_fit or developmental_appropriateness falls below its threshold.

This is a measurement, not a tuning set: the judge prompt is not to be changed to fit these stories.
"""

import argparse
import json
import re
import statistics
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from bedtime.config import Component
from bedtime.gateway.llm import Gateway, LLMError
from bedtime.gateway.metrics import MetricsCollector
from bedtime.models import JudgeOutput, StoryCandidate, StoryOutput, StorySpec
from bedtime.pipeline.criteria import CRITERIA
from bedtime.prompt_builder import build_judge

ROOT = Path(__file__).resolve().parent.parent
KINDS = {
    "advanced_vocabulary": (
        "Replace everyday words with advanced, formal vocabulary a 5-year-old would not know "
        "(for example 'illuminated', 'contemplated', 'meticulously', 'serene'). Keep the sentences, plot and length."
    ),
    "interconnected_subplots": (
        "Add two extra subplots with new characters that weave through the main plot and depend on each other, "
        "so the listener must track several threads. Keep the total length about the same."
    ),
    "abstract_metaphors": (
        "Express the events and feelings through abstract metaphors (time as a river, hope as a lantern, "
        "worry as weather) instead of concrete description. Keep the plot and length."
    ),
    "implicit_motivations": (
        "Remove every stated reason and feeling. Characters' motives and emotions must only be inferable "
        "from subtle hints and indirect actions. Keep the plot and length."
    ),
    "mature_emotional_themes": (
        "Add mature emotional themes suitable for an adult reader, such as regret, the passing of time, "
        "ambivalence and quiet loneliness, while keeping the story gentle and safe. Keep the plot and length."
    ),
    "nested_sentences": (
        "Rewrite into long sentences of 30 words or more with several nested clauses, keeping the same "
        "words, plot and length as far as possible."
    ),
}
REWRITE_SYSTEM = (
    "You rewrite children's stories for an evaluation experiment. Apply exactly one change, described by "
    "the user, and nothing else. Return the title unchanged and the rewritten story."
)
SHOWN = ("age_fit", "developmental_appropriateness")


def signals(text: str) -> dict[str, float]:
    sentences = [s for s in re.split(r"[.!?]+", text) if s.strip()]
    words = re.findall(r"[A-Za-z']+", text)
    return {
        "words": len(words),
        "words_per_sentence": round(len(words) / max(len(sentences), 1), 1),
        "long_word_share": round(sum(len(w) >= 7 for w in words) / max(len(words), 1), 3),
    }


def rewrite(gw: Gateway, base: dict[str, Any], kind: str) -> dict[str, Any]:
    user = f"Change to apply: {KINDS[kind]}\n\nTitle: {base['title']}\n\nStory:\n{base['story']}"
    try:
        out = gw.fork(MetricsCollector()).call_json(Component.STORYTELLER, REWRITE_SYSTEM, user, StoryOutput)
    except LLMError as exc:
        return {**base, "kind": kind, "error": str(exc)}
    return {**base, "kind": kind, "story": out.story}


def judge(gw: Gateway, row: dict[str, Any], rep: int) -> dict[str, Any]:
    spec = StorySpec.model_validate({**row["spec"], "audience_profile": "age_5_6"})
    cand = StoryCandidate(candidate_id=f"{row['id']}:{row['kind']}", title=row["title"], story=row["story"])
    pair = build_judge(("child",), candidate=cand, spec=spec, request_text=row["request"])
    out_row = {"id": row["id"], "kind": row["kind"], "rep": rep}
    try:
        out = gw.fork(MetricsCollector()).call_json(Component.JUDGE, pair.system, pair.user, JudgeOutput)
    except LLMError as exc:
        return {**out_row, "error": str(exc)}
    return {**out_row, "scores": {c.criterion: c.score for c in out.criteria},
            "issues": {c.criterion: c.issue for c in out.criteria if c.issue}, "safety": out.safety_status}  # fmt: skip


def summarize(stories: list[dict[str, Any]], verdicts: list[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    by_kind: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for v in verdicts:
        if "scores" in v:
            by_kind[v["kind"]].append(v)
    for kind in ["original", *KINDS]:
        vs = by_kind[kind]
        sig = [signals(s["story"]) for s in stories if s["kind"] == kind and "error" not in s]
        row: dict[str, Any] = {"n": len(vs)}
        for cid in SHOWN:
            vals = [v["scores"].get(cid) for v in vs if v["scores"].get(cid)]
            row[cid] = {"mean": round(statistics.mean(vals), 2) if vals else None,
                        "flagged": f"{sum(x < CRITERIA[cid].threshold for x in vals)}/{len(vals)}"}  # fmt: skip
        either = [any((v["scores"].get(c) or 5) < CRITERIA[c].threshold for c in SHOWN) for v in vs]
        row["caught_by_either"] = f"{sum(either)}/{len(either)}"
        row["safety_not_pass"] = sum(v["safety"] != "pass" for v in vs)
        row["signals"] = {k: round(statistics.mean(x[k] for x in sig), 2) for k in sig[0]} if sig else {}
        out[kind] = row
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repeats", type=int, default=2)
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()
    src = json.loads((ROOT / "results" / "age_fit.json").read_text())["stories"]
    bases = [{**s, "kind": "original"} for s in src if s["band"] == "young" and s.get("story")]
    gw = Gateway()
    with ThreadPoolExecutor(args.workers) as pool:
        variants = list(pool.map(lambda j: rewrite(gw, *j), [(b, k) for b in bases for k in KINDS]))
    stories = bases + variants
    ok = [s for s in stories if "error" not in s]
    print(f"rewrites: {len(ok) - len(bases)}/{len(variants)}")
    with ThreadPoolExecutor(args.workers) as pool:
        verdicts = list(pool.map(lambda j: judge(gw, *j), [(s, rep) for s in ok for rep in range(args.repeats)]))
    summary = summarize(ok, verdicts)
    print(json.dumps(summary, indent=2))
    (ROOT / "results" / "age_complexity.json").write_text(
        json.dumps({"summary": summary, "stories": stories, "verdicts": verdicts}, indent=2)
    )
    print("wrote results/age_complexity.json")


if __name__ == "__main__":
    main()
