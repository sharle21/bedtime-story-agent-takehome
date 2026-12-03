"""Live demonstration of narrative memory: a five-request conversation with recurring characters.

Usage (from the project root):
    python -m experiments.demo_memory [--keep]

Uses a temporary story book (deleted afterwards unless --keep) and writes the full transcript to
results/memory_demo.json. Shows, per request: the operation the architect chose, latency, calls,
the story, and finally the saved bible.
"""

import argparse
import json
import tempfile
from pathlib import Path

from bedtime.gateway.llm import Gateway
from bedtime.memory.store import MemoryStore
from bedtime.models import StoryRequest
from bedtime.pipeline.orchestrator import PipelineConfig
from bedtime.memory.service import StoryService

ROOT = Path(__file__).resolve().parent.parent
STEPS = [
    ("new story", "A story about a small green dragon named Pip who collects buttons.", 6),
    ("episodic", "Another adventure with Pip, this time underwater.", 6),
    ("revision", "Make that story shorter and less scary.", 6),
    ("replay", "Tell me that story again.", 6),
    ("continuation", "What did Pip do the next morning after the underwater adventure?", 6),
]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--keep", action="store_true", help="keep the story book in ./data-demo")
    args = parser.parse_args()
    tmp = Path("data-demo") if args.keep else Path(tempfile.mkdtemp())
    store = MemoryStore(tmp)
    service = StoryService(Gateway(), store, PipelineConfig(warm_up=True))

    transcript = []
    for label, text, age in STEPS:
        request = StoryRequest(text=text, target_age=age)
        result = service.tell(request)
        saved = service.commit(result, request) if result.status == "success" else None
        m = result.metrics
        words = len((result.story or "").split())
        print(f"\n=== {label.upper()}: {text}")
        print(f"operation={result.operation} status={result.status} words={words} replayed={result.replayed} "
              f"revisions={result.revisions} | {m.wall_clock_s:.1f}s, {m.calls} calls | saved to: {saved}")
        if result.story:
            print(f"--- {result.title}\n{result.story[:420].strip()} ...")
        else:
            print(result.user_message)
        transcript.append({
            "step": label, "request": text, "operation": result.operation, "status": result.status,
            "title": result.title, "story": result.story, "words": words, "replayed": result.replayed,
            "revisions": result.revisions, "wall_clock_s": round(m.wall_clock_s, 1), "calls": m.calls,
            "memory_saved": saved, "scores": result.evaluation.scores if result.evaluation else None,
        })

    print("\n=== SAVED STORY BOOK")
    for series_id in store.list_series():
        bible = store.load(series_id)
        assert bible is not None
        print(f"series: {series_id} | voice: {bible.style.voice} | signature devices: {bible.style.signature_devices}")
        for c in bible.characters:
            print(f"  character {c.name} ({c.species}): traits={c.traits} relationships={c.relationships} development={c.development}")
        print(f"  world facts: {bible.world_facts}")
        for e in bible.episodes:
            print(f"  {e.episode_id} [{e.operation}] {e.title}: {e.summary}")
        if bible.conflict_log:
            print(f"  conflicts logged: {bible.conflict_log}")
        transcript.append({"bible": json.loads(bible.model_dump_json())})

    (ROOT / "results").mkdir(exist_ok=True)
    (ROOT / "results" / "memory_demo.json").write_text(json.dumps(transcript, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
