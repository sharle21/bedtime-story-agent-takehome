"""How much of each component's prompt is static (cacheable) vs. specific to the request?

Usage (from the project root):
    python -m experiments.token_report

Builds one representative prompt per component from a saved base story and counts tokens of the
system message (instructions, policies, rubrics, examples: identical across requests) and the user
message (request, story, memory: different every time) with the API's token counter. The static
share is what prompt caching could reuse.
"""

import json
from pathlib import Path

from bedtime.config import Component
from bedtime.pipeline.criteria import active_rubric_keys
from bedtime.gateway.llm import Gateway
from bedtime.models import RevisionBrief, RevisionChange, StoryCandidate, StoryOutput, StorySpec
from bedtime.prompt_builder import (
    PromptPair,
    build_architect,
    build_baseline,
    build_judge,
    build_memory_extractor,
    build_reviser,
    build_storyteller,
    sample_techniques,
)

ROOT = Path(__file__).resolve().parent.parent


def main() -> None:
    rows = json.loads((ROOT / "experiments" / "data" / "defect_set.json").read_text())
    base = next(r for r in rows if r["defect_id"] == "control" and r["base_id"] == "zara_swimming")
    spec = StorySpec.model_validate(base["spec"])
    request, age = base["request"], base["target_age"]
    cand = StoryCandidate(candidate_id="draft_001", title=base["title"], story=base["story"])
    brief = RevisionBrief(candidate_id="draft_001", changes=[RevisionChange(criterion="pacing", instruction="Tighten the middle.")], preserve=["warm voice"])
    adaptive = active_rubric_keys(spec)

    prompts: list[tuple[str, PromptPair]] = [
        ("architect", build_architect(request, age, sample_techniques(1))),
        ("storyteller", build_storyteller(spec, request)),
        ("judge: child", build_judge(("child",), candidate=cand, spec=spec, request_text=request, adaptive_keys=adaptive)),
        ("judge: literary", build_judge(("literary",), candidate=cand, spec=spec, request_text=request, adaptive_keys=adaptive)),
        ("judge: bedtime", build_judge(("bedtime",), candidate=cand, spec=spec, request_text=request, adaptive_keys=adaptive)),
        ("judge: context", build_judge(("context",), candidate=cand, spec=spec, request_text=request, adaptive_keys=adaptive)),
        ("reviser", build_reviser(cand, spec, brief, request)),
        ("memory extractor", build_memory_extractor(StoryOutput(title=cand.title, story=cand.story), spec, None)),
        ("baseline B1+", build_baseline(request, age, plus=True)),
    ]
    gw = Gateway()

    def count(system: str, user: str) -> int:
        return gw._client.messages.count_tokens(  # noqa: SLF001
            model=gw.model, system=system, messages=[{"role": "user", "content": user}]
        ).input_tokens

    print(f"{'component':18} {'system (static)':>16} {'user (per request)':>19} {'total':>8} {'static share':>13}")
    total_static = total_all = 0
    for name, pair in prompts:
        full = count(pair.system, pair.user)
        user_only = count("x", pair.user)  # the user part alone (the tiny system placeholder is subtracted below)
        static = max(full - user_only + 1, 0)
        print(f"{name:18} {static:16} {user_only - 1:19} {full:8} {static / full:12.0%}")
        if name != "baseline B1+":
            total_static += static
            total_all += full
    print(f"\npipeline prompts combined (one call each, judges x4): static {total_static} of {total_all} tokens = {total_static / total_all:.0%}")


if __name__ == "__main__":
    main()
