"""A scriptable stand-in for ``llm.Gateway`` so pipeline tests run without the network."""

import json
import re
from collections.abc import Callable
from typing import Any

from bedtime.config import Component
from bedtime.pipeline.criteria import CORE_CRITERIA
from bedtime.gateway.llm import LLMError
from bedtime.gateway.metrics import MetricsCollector
from bedtime.models import (
    CriterionResult,
    EpisodeSummary,
    JudgeOutput,
    MemoryCharacter,
    MemoryUpdate,
    StoryOutput,
    StorySpec,
)

SCRATCH = "Something was still scratching at the window."
GOOD_STORY = "Orville the fox ran home. " * 72  # 360 words: inside the general_5_10 range; names the hero
BAD_STORY = GOOD_STORY + SCRATCH

READY_SPEC = StorySpec.model_validate(
    {
        "status": "ready",
        "operation": "new_story",
        "audience_profile": "general_5_10",
        "requirements": {"explicit": ["a fox"]},
        "intent": {"primary": "adventure", "secondary": None, "genre": "fantasy", "emotional_goal": "wonder"},
        "characters": [{"name": "Orville", "role": "protagonist"}],
        "setting": "a meadow",
        "narrative_plan": {"beats": ["a"], "emotional_trajectory": ["calm"], "ending_strategy": "home"},
        "style": {"voice": "warm"},
    }
)


def assigned_ids(user: str) -> tuple[list[str], bool]:
    """Read the criterion ids and safety flag out of a judge prompt's assignment block."""
    block = re.search(r"<assignment>\n(.*?)\n</assignment>", user, re.S)
    data = json.loads(block.group(1).replace("&quot;", '"'))  # type: ignore[union-attr]
    return data["criterion_ids"], data["report_safety_status"]


def good_judge(
    system: str, user: str, overrides: dict[str, CriterionResult] | None = None, safety: str = "pass"
) -> JudgeOutput:
    """A judge that approves everything, except where ``overrides`` says otherwise."""
    ids, wants_safety = assigned_ids(user)
    criteria = []
    for cid in ids:
        criteria.append((overrides or {}).get(cid) or CriterionResult(criterion=cid, score=4))
    return JudgeOutput(criteria=criteria, safety_status=safety if wants_safety else None, strengths=["warm voice"])


class FakeGateway:
    """Responders map a schema type to a callable ``(system, user) -> object`` or to a list of
    objects returned in order. An exception instance is raised instead of returned."""

    def __init__(self, responders: dict[type, Any]) -> None:
        self.responders = responders
        self.calls: list[tuple[Component, type, str, str]] = []
        self.kwargs: list[dict[str, Any]] = []
        self.collector = MetricsCollector()
        self.warmed: list[type] = []

    def call_json(self, component: Component, system: str, user: str, schema: type, **kwargs: Any) -> Any:
        self.calls.append((component, schema, system, user))
        self.kwargs.append(kwargs)
        responder = self.responders[schema]
        item = responder(system, user) if isinstance(responder, Callable) else responder.pop(0)  # type: ignore[arg-type]
        if isinstance(item, Exception):
            raise item
        return item

    def fork(self, collector: Any = None) -> "FakeGateway":
        return self

    def warm_up(self, schemas: Any) -> None:
        self.warmed.extend(schemas)

    def count(self, schema: type) -> int:
        return sum(1 for c in self.calls if c[1] is schema)


SAMPLE_MEMORY_UPDATE = MemoryUpdate(
    new_characters=[MemoryCharacter(name="Orville", species="small green dragon", traits=["shy"])],
    world_facts=["A meadow lies beyond the hill"],
    episode=EpisodeSummary(title="Orville and the Fox", summary="Orville met a fox.", established_events=["Orville met a fox"]),
)


def spec_for(operation: str, name: str = "Orville", status: str = "ready") -> StorySpec:
    """A ready spec for the given operation, with one named protagonist."""
    data = READY_SPEC.model_dump()
    data.update(operation=operation, status=status, characters=[{"name": name, "role": "protagonist"}])
    return StorySpec.model_validate(data)


def make_gateway(
    stories: list[StoryOutput] | None = None,
    judge: Callable[[str, str], Any] | None = None,
    spec: Any = None,
    memory_update: Any = None,
) -> FakeGateway:
    return FakeGateway(
        {
            StorySpec: spec if callable(spec) else [spec or READY_SPEC] * 3,
            StoryOutput: list(stories or [StoryOutput(title="T", story=GOOD_STORY)]),
            JudgeOutput: judge or good_judge,
            MemoryUpdate: memory_update if callable(memory_update) else [memory_update or SAMPLE_MEMORY_UPDATE] * 3,
        }
    )


__all__ = ["BAD_STORY", "GOOD_STORY", "READY_SPEC", "SCRATCH", "CORE_CRITERIA", "LLMError", "good_judge", "make_gateway"]
