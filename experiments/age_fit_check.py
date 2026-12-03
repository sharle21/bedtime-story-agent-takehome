"""Does the age_fit criterion tell an age band's story from another band's? (EXPERIMENTS.md section 8)

Usage (from the project root):
    python -m experiments.age_fit_check [--repeats 2] [--workers 8]   (writes results/age_fit.json)

Design: 8 fresh requests (not in any prompt), each written by the pipeline's planner and writer
(architect + storyteller, no judges) once for a 5-year-old and once for a 10-year-old. Every story
is then judged by the child judge twice over: under its own audience profile (matched) and under
the other band's profile (swapped). A useful age_fit score is high when matched and drops when
swapped; ``developmental_appropriateness`` is reported next to it, since that criterion only asks
whether the listener can follow the story and should not separate the bands as well.

Python signals (words per sentence, long-word share, sound words) are reported for each band so
the stories can be checked to really differ. Nothing here is used by the pipeline.
"""

import argparse
import json
import re
import statistics
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from bedtime.config import Component
from bedtime.gateway.llm import Gateway, LLMError
from bedtime.gateway.metrics import MetricsCollector
from bedtime.models import JudgeOutput, StoryCandidate, StoryRequest
from bedtime.pipeline.criteria import CRITERIA
from bedtime.pipeline.orchestrator import PipelineConfig, tell_story
from bedtime.prompt_builder import build_judge

ROOT = Path(__file__).resolve().parent.parent
REQUESTS = [
    ("snail_sea", "A story about a snail who wants to see the sea."),
    ("kite_girl", "A story about a girl who builds a kite out of old maps."),
    ("button_hedgehog", "A story about a hedgehog who collects lost buttons."),
    ("night_train", "A story about a little train that only runs at night."),
    ("library_cat", "A story about a cat who lives in a library."),
    ("umbrella", "A story about a boy and an umbrella that will not stay closed."),
    ("crow_twins", "A story about two crow twins learning to count."),
    ("cloud_shepherd", "A story about someone whose job is herding clouds."),
]
AGES = {"young": (5, "age_5_6"), "old": (10, "age_9_10")}
SWAP = {"age_5_6": "age_9_10", "age_9_10": "age_5_6"}
CRITERIA_SHOWN = ("age_fit", "developmental_appropriateness")
SOUND_WORDS = re.compile(
    r"\b(\w+)[- ]\1\b|\b(?:splish|splash|plip|plop|whoosh|swish|thump|bump|pitter|patter|tap|tick|tock|"
    r"buzz|hum|crunch|crackle|pop|drip|drop|zoom|swoosh|thud|flap|creak|sniff|boom|ding|dong|squeak|hush)\b",
    re.I,
)


def signals(text: str) -> dict[str, float]:
    """Crude readability and sound-play measures (Python, no model)."""
    sentences = [s for s in re.split(r"[.!?]+", text) if s.strip()]
    words = re.findall(r"[A-Za-z']+", text)
    return {
        "words_per_sentence": round(len(words) / max(len(sentences), 1), 1),
        "long_word_share": round(sum(len(w) >= 7 for w in words) / max(len(words), 1), 3),
        "sound_words_per_100": round(100 * len(SOUND_WORDS.findall(text)) / max(len(words), 1), 2),
    }


def write(gw: Gateway, rid: str, text: str, band: str) -> dict[str, Any]:
    age, profile = AGES[band]
    cfg = PipelineConfig(evaluate=False)
    r = tell_story(gw.fork(MetricsCollector()), StoryRequest(text=text, target_age=age), cfg, seed=11)
    return {"id": rid, "band": band, "profile": profile, "request": text, "status": r.status,
            "title": r.title, "story": r.story, "spec": r.spec.model_dump() if r.spec else None}  # fmt: skip


def judge(gw: Gateway, row: dict[str, Any], profile: str, rep: int) -> dict[str, Any]:
    from bedtime.models import StorySpec

    spec = StorySpec.model_validate({**row["spec"], "audience_profile": profile})
    cand = StoryCandidate(candidate_id=row["id"], title=row["title"], story=row["story"])
    pair = build_judge(("child",), candidate=cand, spec=spec, request_text=row["request"])
    try:
        out = gw.fork(MetricsCollector()).call_json(Component.JUDGE, pair.system, pair.user, JudgeOutput)
    except LLMError as exc:
        return {"id": row["id"], "band": row["band"], "judged_as": profile, "rep": rep, "error": str(exc)}
    scores = {c.criterion: c.score for c in out.criteria}
    issues = {c.criterion: c.issue for c in out.criteria if c.issue}
    return {"id": row["id"], "band": row["band"], "judged_as": profile, "matched": profile == row["profile"],
            "rep": rep, "scores": scores, "issues": issues, "safety": out.safety_status}  # fmt: skip


def summarize(stories: list[dict[str, Any]], verdicts: list[dict[str, Any]]) -> dict[str, Any]:
    summary: dict[str, Any] = {"signals": {}, "criteria": {}}
    for band in AGES:
        sig = [signals(s["story"]) for s in stories if s["band"] == band and s["story"]]
        summary["signals"][band] = {k: round(statistics.mean(x[k] for x in sig), 2) for k in sig[0]} if sig else {}
    ok = [v for v in verdicts if "scores" in v]
    for cid in CRITERIA_SHOWN:
        threshold = CRITERIA[cid].threshold
        row: dict[str, Any] = {"threshold": threshold}
        for matched in (True, False):
            vals = [v["scores"].get(cid) for v in ok if v["matched"] == matched and v["scores"].get(cid)]
            key = "matched" if matched else "swapped"
            row[key] = {"n": len(vals), "mean": round(statistics.mean(vals), 2) if vals else None,
                        "below_threshold": sum(x < threshold for x in vals)}  # fmt: skip
        # Paired: for each (story, rep), does the swapped score fall below the matched one?
        pairs = {}
        for v in ok:
            pairs.setdefault((v["id"], v["band"], v["rep"]), {})[v["matched"]] = v["scores"].get(cid)
        diffs = [p[True] - p[False] for p in pairs.values() if p.get(True) and p.get(False)]
        row["paired"] = {"n": len(diffs), "swapped_lower": sum(d > 0 for d in diffs),
                         "equal": sum(d == 0 for d in diffs), "swapped_higher": sum(d < 0 for d in diffs)}  # fmt: skip
        for band in AGES:
            sub = [p for k, p in pairs.items() if k[1] == band and p.get(True) and p.get(False)]
            row[f"paired_{band}"] = {"swapped_lower": sum(p[True] > p[False] for p in sub), "n": len(sub)}
        summary["criteria"][cid] = row
    reads = {"too young": 0, "too old": 0}
    for v in ok:
        issue = (v.get("issues", {}).get("age_fit") or "").lower()
        for k in reads:
            reads[k] += k in issue
    summary["age_fit_issue_direction"] = reads
    return summary


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repeats", type=int, default=2)
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()
    gw = Gateway()
    jobs = [(rid, text, band) for rid, text in REQUESTS for band in AGES]
    with ThreadPoolExecutor(args.workers) as pool:
        stories = list(pool.map(lambda j: write(gw, *j), jobs))
    good = [s for s in stories if s["status"] == "success" and s["story"]]
    print(f"stories: {len(good)}/{len(stories)} written")
    jobs2 = [(s, p, rep) for s in good for p in (s["profile"], SWAP[s["profile"]]) for rep in range(args.repeats)]
    with ThreadPoolExecutor(args.workers) as pool:
        verdicts = list(pool.map(lambda j: judge(gw, *j), jobs2))
    summary = summarize(good, verdicts)
    print(json.dumps(summary, indent=2))
    out = ROOT / "results" / "age_fit.json"
    out.write_text(json.dumps({"summary": summary, "stories": stories, "verdicts": verdicts}, indent=2))
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
