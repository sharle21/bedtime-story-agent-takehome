"""Bedtime story generator for ages 5-10 (Hippocratic AI assignment).

The model is Claude Haiku 5.5, as specified in the assignment email; all model access goes
through ``llm.Gateway``.

Usage:
    python main.py                                   # prompts for a request, full pipeline
    python main.py "a story about a fox" --age 6     # with a target age
    python main.py --chat --age 6                    # a conversation: stories remember characters
    python main.py "a story about a fox" --mode b1   # single-prompt baseline (b1 / b1plus)
    python main.py "a story" --metrics --verbose     # latency, tokens and the decision trace
    python main.py --list-series                     # recurring characters saved so far

Stories are remembered in ./data (one JSON "story bible" per series), so you can say
"another adventure with Pip, underwater", "make that story shorter", or "tell it again".
"""

# Before submitting the assignment, describe here in a few sentences what you would have
# built next if you spent 2 more hours on this project:
#
# First, I would make it faster: a typical story takes about 14 seconds because planning,
# writing and judging run one after another. Simple requests could be planned and written
# in one step, and the story could appear word by word while it is checked. Second, I
# would split the planner into two smaller steps (understand the request, then plan the
# story), because it has too many jobs now. Finally, the most important missing check is
# not code: having a few parents rate the stories.

import argparse
import sys
from pathlib import Path

from bedtime.pipeline.audience import is_out_of_range, profile_for_age
from bedtime.pipeline.baseline import run_baseline
from bedtime.gateway.llm import Gateway, LLMError, MissingAPIKeyError
from bedtime.memory.store import MemoryStore
from bedtime.models import StoryRequest
from bedtime.pipeline.orchestrator import PipelineConfig
from bedtime.memory.service import StoryService

example_requests = "A story about a girl named Alice and her best friend Bob, who happens to be a cat."


def _print_metrics(gateway: Gateway) -> None:
    s = gateway.collector.summary()
    print(
        f"[{s.wall_clock_s:.1f}s, {s.serial_hops} hop(s), {s.calls} call(s), "
        f"{s.input_tokens} in / {s.output_tokens} out tokens]",
        file=sys.stderr,
    )


def run_pipeline_request(service: StoryService, text: str, args: argparse.Namespace) -> int:
    """One pipeline request: tell the story, then save it to memory."""
    request = StoryRequest(text=text, target_age=args.age)
    result = service.tell(
        request, series_id=args.series, progress=lambda msg: print(msg, file=sys.stderr)
    )
    if result.status == "success":
        print(f"{result.title}\n\n{result.story}")
        if result.fallback:
            print("\n(I wrote a gentler story than you asked for; safety was confirmed.)", file=sys.stderr)
        elif result.below_thresholds:
            print(
                "\n(This story is safe, but it may not fully match: "
                + ", ".join(c.replace("_", " ") for c in result.below_thresholds) + ".)",
                file=sys.stderr,
            )
        elif result.degraded:
            print("\n(Some quality checks were unavailable; safety was confirmed.)", file=sys.stderr)
        saved = service.commit(result, request)  # after the story is shown: off the critical path
        if saved:
            print(f"(Saved to your story book: {saved})", file=sys.stderr)
    else:
        print(result.user_message)
    if args.verbose:
        for step in result.trace:
            print(f"  trace: {step}", file=sys.stderr)
    if args.metrics and result.metrics:
        m = result.metrics
        print(
            f"[{m.wall_clock_s:.1f}s, {m.serial_hops} hop(s), {m.calls} call(s), "
            f"{m.input_tokens} in / {m.output_tokens} out tokens]",
            file=sys.stderr,
        )
    return 1 if result.status == "failed" else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Tell a bedtime story for children aged 5-10.")
    parser.add_argument("request", nargs="?", help="what kind of story you want")
    parser.add_argument("--age", type=int, help="target age of the child (5-10 works best)")
    parser.add_argument(
        "--mode",
        choices=["pipeline", "b1", "b1plus", "b2"],
        default="pipeline",
        help="pipeline = full system; b1/b1plus = single-prompt baselines; b2 = architect + storyteller only",
    )
    parser.add_argument("--judges", choices=["specialist", "dual", "unified"], default="specialist")
    parser.add_argument("--chat", action="store_true", help="keep going: one request after another")
    parser.add_argument("--series", help="save to and continue this named series")
    parser.add_argument("--memory-dir", default="data", help="where story books are saved")
    parser.add_argument("--no-memory", action="store_true", help="do not read or write story books")
    parser.add_argument("--list-series", action="store_true", help="show saved series and exit")
    parser.add_argument("--metrics", action="store_true", help="print latency and token usage")
    parser.add_argument("--verbose", action="store_true", help="print the decision trace")
    args = parser.parse_args(argv)

    store = None if args.no_memory else MemoryStore(Path(args.memory_dir))
    if args.list_series:
        for series_id in (store.list_series() if store else []):
            bible = store.load(series_id)
            if bible:
                names = ", ".join(c.name for c in bible.characters[:5])
                print(f"{series_id}: {len(bible.episodes)} episode(s); characters: {names}")
        return 0

    if is_out_of_range(args.age):
        print(f"(Age {args.age} is outside 5-10; using the {profile_for_age(args.age)} profile.)", file=sys.stderr)

    try:
        gateway = Gateway()
        if args.mode in ("b1", "b1plus"):
            text = args.request or input("What kind of story do you want to hear? ")
            out = run_baseline(gateway, text, args.age, plus=(args.mode == "b1plus"))
            print(f"{out.title}\n\n{out.story}")
            if args.metrics:
                _print_metrics(gateway)
            return 0
        cfg = PipelineConfig(judge_mode=args.judges, evaluate=(args.mode == "pipeline"), warm_up=True)
        service = StoryService(gateway, store if args.mode == "pipeline" else None, cfg)
        if not args.chat:
            text = args.request or input("What kind of story do you want to hear? ")
            return run_pipeline_request(service, text, args)
        print("Tell me a story idea (blank line to quit).", file=sys.stderr)
        text = args.request
        while True:
            text = text or input("\nYou: ").strip()
            if not text:
                return 0
            try:
                run_pipeline_request(service, text, args)
            except LLMError as exc:  # one failed story must not end the conversation
                print(f"Sorry, I could not tell that story: {exc}")
            text = None
    except MissingAPIKeyError as exc:
        print(f"Setup problem: {exc}")
        return 2
    except LLMError as exc:
        print(f"Sorry, I could not tell a story right now: {exc}")
        return 1
    except (EOFError, KeyboardInterrupt):
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
