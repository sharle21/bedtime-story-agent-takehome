"""Experiment E: does narrative memory keep a series consistent?

Usage (from the project root):
    python -m experiments.memory_eval [--workers 6] [--out results/memory_eval.json]

Three fresh series (experiments/data/memory_series.json), four episodes each, told twice:

    WITH memory     one StoryService with a story book: every episode is committed after it is told
    WITHOUT memory  the same four requests, each as a standalone story (no story book)

Episode 1 states the hero's established facts. Episodes 2 to 4 name only the hero, so any established
fact that shows up again must have come from memory. Episode 2 also introduces a NEW fact (a pet),
which only the saved story can carry into episodes 3 and 4.

Measured in Python, with no judge (so it cannot be gamed by the pipeline's own scorers):
- retention: share of the established facts found in episodes 2 to 4;
- new-fact retention: the pet introduced in episode 2, found in episodes 3 and 4;
- hero named: the hero's name appears in the story;
- the operation the architect chose (episodes 2 to 4 should be episodic or continuation).
A fact counts as present when any of its listed spellings appears (e.g. "star" or "stars").
"""

import argparse
import json
import re
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from bedtime.gateway.llm import Gateway
from bedtime.memory.store import MemoryStore
from bedtime.gateway.metrics import MetricsCollector
from bedtime.models import StoryRequest
from bedtime.pipeline.orchestrator import PipelineConfig, tell_story
from bedtime.memory.service import StoryService

ROOT = Path(__file__).resolve().parent.parent


def present(story: str, spellings: list[str]) -> bool:
    low = story.lower()
    return any(re.search(rf"\b{re.escape(s.lower())}", low) for s in spellings)


def run_track(
    base: Gateway, series: dict[str, Any], with_memory: bool, examples: str = "full", rep: int = 0
) -> dict[str, Any]:
    cfg = PipelineConfig(warm_up=False, architect_examples=examples)  # type: ignore[arg-type]
    store = MemoryStore(tempfile.mkdtemp()) if with_memory else None
    service = StoryService(base, store, cfg)
    episodes = []
    for n, text in enumerate(series["episodes"], start=1):
        request = StoryRequest(text=text, target_age=series["age"])
        if with_memory:
            result = service.tell(request, series_id=series["id"])
            if result.status == "success":
                service.commit(result, request)
        else:
            result = tell_story(base.fork(MetricsCollector()), request, cfg)
        story = result.story or ""
        episodes.append({
            "episode": n, "request": text, "status": result.status, "operation": result.operation,
            "words": len(story.split()), "story": story,
            "hero_named": present(story, [series["hero"]]),
            "established": {k: present(story, v) for k, v in series["facts"].items()},
            "new_fact": present(story, series["new_fact"]["spellings"]) if n >= 3 else None,
        })
    return {"series": series["id"], "with_memory": with_memory, "examples": examples, "rep": rep, "episodes": episodes}


def summarize(tracks: list[dict[str, Any]], series_list: list[dict[str, Any]]) -> None:
    print(f"\n{'':22} {'WITH memory':>14} {'WITHOUT':>10}")

    def rate(with_memory: bool, getter: Any, episodes_from: int) -> str:
        hits = total = 0
        for t in tracks:
            if t["with_memory"] != with_memory:
                continue
            for e in t["episodes"]:
                if e["episode"] >= episodes_from and e["status"] == "success":
                    for v in getter(e):
                        total += 1
                        hits += bool(v)
        return f"{hits}/{total}" if total else "n/a"

    est = lambda e: e["established"].values()  # noqa: E731
    print(f"{'established facts, ep 2-4':22} {rate(True, est, 2):>14} {rate(False, est, 2):>10}")
    new = lambda e: [e["new_fact"]]  # noqa: E731
    print(f"{'new pet from ep 2, ep 3-4':22} {rate(True, new, 3):>14} {rate(False, new, 3):>10}")
    hero = lambda e: [e["hero_named"]]  # noqa: E731
    print(f"{'hero named, ep 2-4':22} {rate(True, hero, 2):>14} {rate(False, hero, 2):>10}")
    print("\nOperation chosen for episodes 2-4 (with memory):",
          sorted({e["operation"] or "none" for t in tracks if t["with_memory"] for e in t["episodes"] if e["episode"] >= 2}))
    print("Statuses:", {(t["series"], t["with_memory"]): [e["status"] for e in t["episodes"]] for t in tracks})
    print("\nPER SERIES (facts found in ep 2-4 / possible):")
    for s in series_list:
        row = []
        for wm in (True, False):
            t = next(x for x in tracks if x["series"] == s["id"] and x["with_memory"] == wm)
            ok = sum(v for e in t["episodes"] if e["episode"] >= 2 for v in e["established"].values())
            row.append(f"{'with' if wm else 'without'} {ok}/{3 * len(s['facts'])}")
        print(f"  {s['id']:12}", "  ".join(row))


def compare_examples(tracks: list[dict[str, Any]], sets: list[str]) -> None:
    """Memory retention per architect example set (episodes 2-4, successful stories only)."""
    print(f"{'set':6} {'established facts':>18} {'new pet, ep 3-4':>16} {'hero named':>11} {'failed eps':>10}")
    for ex in sets:
        eps = [e for t in tracks if t["examples"] == ex for e in t["episodes"]]
        ok = [e for e in eps if e["episode"] >= 2 and e["status"] == "success"]
        facts = [v for e in ok for v in e["established"].values()]
        pet = [e["new_fact"] for e in ok if e["episode"] >= 3]
        hero = [e["hero_named"] for e in ok]
        print(f"{ex:6} {f'{sum(facts)}/{len(facts)}':>18} {f'{sum(pet)}/{len(pet)}':>16} "
              f"{f'{sum(hero)}/{len(hero)}':>11} {sum(e['status'] != 'success' for e in eps):>10}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--out", default="results/memory_eval.json")
    parser.add_argument("--compare-examples", nargs="+", metavar="SET",
                        help="memory tracks only, once per architect example set (e.g. full core): EXPERIMENTS.md 47")
    parser.add_argument("--repeats", type=int, default=1)
    args = parser.parse_args()
    series_list = json.loads((ROOT / "experiments" / "data" / "memory_series.json").read_text())
    base = Gateway()
    if args.compare_examples:
        jobs = [(s, True, ex, rep) for ex in args.compare_examples for rep in range(args.repeats) for s in series_list]
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            tracks = list(pool.map(lambda j: run_track(base, *j), jobs))
        (ROOT / args.out).write_text(json.dumps(tracks, indent=2, ensure_ascii=False))
        compare_examples(tracks, args.compare_examples)
        return
    jobs = [(s, wm) for s in series_list for wm in (True, False)]
    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        tracks = list(pool.map(lambda j: run_track(base, j[0], j[1]), jobs))
    print(f"{len(jobs)} tracks of {len(series_list[0]['episodes'])} episodes in {time.perf_counter() - started:.0f}s")
    out = ROOT / args.out
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(tracks, indent=2, ensure_ascii=False))
    summarize(tracks, series_list)


if __name__ == "__main__":
    main()
