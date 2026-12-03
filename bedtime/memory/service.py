"""Story service: the memory-aware layer around the orchestrator (PRD C2, C9, section 6).

    tell():   find the series -> load a compact memory -> run the pipeline -> return the story
    commit(): afterwards, extract facts from the accepted story and save them to the bible

Splitting the two means the user has their story before any memory work happens, so memory
extraction is off the critical path (PRD 12.1). Only accepted stories are committed: never
declines, failures, replays or gentle fallbacks, so rejected drafts cannot contaminate the
canon (PRD 6.3).
"""

from collections.abc import Callable

from bedtime.pipeline.generation import extract_memory
from bedtime.gateway.llm import Gateway, LLMError
from bedtime.memory.store import (
    MemoryStore,
    apply_update,
    needs_previous_story,
    relevant_memory,
    replace_last_story,
    slugify,
)
from bedtime.models import StoryOutput, StoryRequest, StorySpec
from bedtime.pipeline.orchestrator import PipelineConfig, StoryResult, tell_story


class StoryService:
    """``store=None`` disables memory: every request is a standalone story."""

    def __init__(
        self, gateway: Gateway, store: MemoryStore | None = None, cfg: PipelineConfig | None = None
    ) -> None:
        self.gateway = gateway
        self.store = store
        self.cfg = cfg or PipelineConfig()

    def tell(
        self,
        request: StoryRequest,
        *,
        series_id: str | None = None,
        progress: Callable[[str], None] | None = None,
        seed: int | None = None,
    ) -> StoryResult:
        """Run one request with whatever memory applies to it."""
        bible = None
        memory = None
        avoid: list[str] = []
        if self.store is not None:
            saved = self.store.bibles()  # read once: used for the series lookup and the names
            wants_previous = needs_previous_story(request.text)
            bible = self.store.load(series_id) if series_id else self.store.find_series(request.text, saved)
            if bible is None and wants_previous:
                bible = self.store.last()
            if bible is not None:
                memory = relevant_memory(bible, request.text, include_previous=wants_previous)
            avoid = self.store.all_character_names(saved)
        gateway = self.gateway.fork()
        result = tell_story(gateway, request, self.cfg, memory=memory, seed=seed, progress=progress, avoid_names=avoid)
        result.series_id = bible.series_id if bible else series_id
        return result

    def commit(self, result: StoryResult, request: StoryRequest) -> str | None:
        """Save an accepted story to the bible. Returns the series id, or None if nothing was
        saved. Failures never affect the story the user already has; they are traced."""
        spec: StorySpec | None = result.spec
        if (
            self.store is None
            or spec is None
            or result.status != "success"
            or result.story is None
            or result.title is None
            or result.fallback
            or result.replayed
        ):
            return None
        story = StoryOutput(title=result.title, story=result.story)
        gateway = self.gateway.fork()
        try:
            bible = self.store.load(result.series_id) if result.series_id else None
            if spec.operation == "revision":
                if bible is None or not bible.episodes:
                    return None
                self.store.save(replace_last_story(bible, story))
                return bible.series_id
            existing = relevant_memory(bible, request.text) if bible else None
            update = extract_memory(gateway, story, spec, existing)
            series_id = bible.series_id if bible else self._new_series_id(spec, result.series_id)
            self.store.save(
                apply_update(bible, update, spec, story, series_id=series_id, operation=spec.operation)
            )
        except (LLMError, OSError, ValueError) as exc:
            result.trace.append({"stage": "memory_commit", "error": str(exc)})
            return None
        result.series_id = series_id
        return series_id

    def _new_series_id(self, spec: StorySpec, explicit: str | None) -> str:
        assert self.store is not None
        if explicit:
            return slugify(explicit)
        protagonist = next((c for c in spec.characters if "protagonist" in c.role.lower()), None)
        name = (protagonist or spec.characters[0]).name if spec.characters else "story"
        return self.store.unique_series_id(name)
