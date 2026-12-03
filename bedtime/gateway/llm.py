"""C1 Model gateway: the only module that talks to the model provider.

Implements PRD section 3 C1 (model configuration, authentication, system/user separation,
per-task effort and token budget, bounded retries, structured output, observability),
section 7.11 (schema-constrained output with parse-validate-retry) and section 12.1
(per-call timeouts, deadline-aware retries, schema warm-up).

Agents never import ``anthropic``. They call ``Gateway.call`` for text or
``Gateway.call_json`` for a validated Pydantic object, so API details live in one place.
"""

import json
import os
import threading
import time
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, TypeVar

import anthropic
from dotenv import load_dotenv
from pydantic import BaseModel, ValidationError

from bedtime import config
from bedtime.config import Component
from bedtime.gateway.deadline import Deadline
from bedtime.gateway.metrics import CallRecord, MetricsCollector

T = TypeVar("T", bound=BaseModel)

# Errors worth retrying: rate limits, 5xx (includes overloaded), network failures, timeouts.
_TRANSIENT = (
    anthropic.RateLimitError,
    anthropic.InternalServerError,
    anthropic.APIConnectionError,
)


class LLMError(Exception):
    """Base class for gateway failures."""


class MissingAPIKeyError(LLMError):
    """ANTHROPIC_API_KEY is not set."""


class ResponseTruncated(LLMError):
    """The model hit max_tokens, so the output is incomplete and must not be trusted."""


class InvalidResponse(LLMError):
    """The model's output could not be parsed or validated against the schema."""


NO_TIME_LEFT = "no time left in the request budget"  # DeadlineExceeded text; the orchestrator matches it


class DeadlineExceeded(LLMError):
    """The request's latency budget ran out before the call could be made."""


@dataclass(frozen=True)
class LLMResponse:
    """Plain-text result of one call."""

    text: str
    input_tokens: int
    output_tokens: int
    stop_reason: str | None


class Gateway:
    """Thin, instrumented wrapper around the Anthropic Messages API.

    ``client`` can be injected so tests run without network access.
    """

    def __init__(
        self,
        collector: MetricsCollector | None = None,
        client: Any = None,
        model: str = config.MODEL_ID,
    ) -> None:
        self.collector = collector or MetricsCollector()
        self.model = model
        if client is None:
            load_dotenv()
            if not os.getenv("ANTHROPIC_API_KEY"):
                raise MissingAPIKeyError(
                    "ANTHROPIC_API_KEY is not set. Export it or put it in .env (see .env.example)."
                )
            # max_retries=0: we run our own bounded retry loop so attempts are recorded.
            client = anthropic.Anthropic(max_retries=0, timeout=config.REQUEST_TIMEOUT_S)
        self._client = client

    def fork(self, collector: MetricsCollector | None = None) -> "Gateway":
        """A gateway sharing this client but with its own metrics collector.

        Used to measure each pipeline run separately, including runs in parallel threads.
        """
        return Gateway(collector=collector or MetricsCollector(), client=self._client, model=self.model)

    def call(
        self,
        component: Component,
        system: str,
        user: str,
        *,
        critical_path: bool = True,
        output_format: dict[str, Any] | None = None,
        deadline: Deadline | None = None,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        """Send one request (with a bounded retry) and record latency and tokens.

        Effort and token budget come from ``config.COMPONENT_CONFIG[component]`` (``max_tokens``
        overrides the budget). No temperature is sent: Haiku 5.5 rejects it. Thinking is
        disabled. Each attempt's timeout is the component's cap or the time left in
        ``deadline``, whichever is smaller. Instructions go in ``system`` and task data in
        ``user`` (PRD 7.11). Raises ``LLMError`` subclasses.
        """
        settings = config.COMPONENT_CONFIG[component]
        output_config: dict[str, Any] = {"effort": settings.effort}
        if output_format is not None:
            output_config["format"] = output_format
        kwargs: dict[str, Any] = {
            "model": self.model,
            "max_tokens": max_tokens or settings.max_tokens,
            # The marker on the system block lets later calls reuse the static prefix (config.PROMPT_CACHING).
            "system": (
                [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]
                if config.PROMPT_CACHING
                else system
            ),
            "messages": [{"role": "user", "content": user}],
            "output_config": output_config,
            "thinking": config.THINKING,
        }
        timeout_cap = config.COMPONENT_TIMEOUT_S[component]
        if deadline is not None and deadline.expired():
            raise DeadlineExceeded(f"{component}: {NO_TIME_LEFT}")

        start = time.perf_counter()
        attempts, ok, msg = 0, False, None
        try:
            for attempt in range(config.MAX_RETRIES + 1):
                attempts += 1
                timeout = min(timeout_cap, deadline.remaining()) if deadline else timeout_cap
                try:
                    msg = self._client.messages.create(**kwargs, timeout=timeout)
                    ok = True
                    break
                except _TRANSIENT as exc:
                    out_of_time = deadline is not None and deadline.remaining() <= config.RETRY_BACKOFF_S
                    if attempt == config.MAX_RETRIES or out_of_time:
                        raise LLMError(f"{component}: gave up after {attempts} attempt(s): {exc}") from exc
                    time.sleep(config.RETRY_BACKOFF_S * 2**attempt)
                except anthropic.APIError as exc:
                    # Not worth retrying (for example a 400 for a schema the API cannot compile),
                    # but still an LLMError, so the pipeline fails with an honest message.
                    raise LLMError(f"{component}: request rejected: {exc}") from exc
        finally:
            usage = getattr(msg, "usage", None)
            cache_read = getattr(usage, "cache_read_input_tokens", 0) or 0
            cache_write = getattr(usage, "cache_creation_input_tokens", 0) or 0
            self.collector.record(
                CallRecord(
                    component=component,
                    start_s=start,
                    end_s=time.perf_counter(),
                    input_tokens=(getattr(usage, "input_tokens", 0) or 0) + cache_read + cache_write,
                    output_tokens=getattr(usage, "output_tokens", 0),
                    cache_read_tokens=cache_read,
                    cache_creation_tokens=cache_write,
                    attempts=attempts,
                    ok=ok,
                    critical_path=critical_path,
                )
            )
        text = "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")
        return LLMResponse(text, msg.usage.input_tokens, msg.usage.output_tokens, msg.stop_reason)

    def call_json(
        self,
        component: Component,
        system: str,
        user: str,
        schema: type[T],
        *,
        critical_path: bool = True,
        max_repairs: int = 1,
        deadline: Deadline | None = None,
        max_tokens: int | None = None,
    ) -> T:
        """Call the model for JSON matching ``schema`` and return a validated object.

        Layers: (1) the API is asked for schema-constrained output, (2) Pydantic validates
        it, (3) on failure we re-ask up to ``max_repairs`` times, quoting the error.
        A truncated response is never repaired: it raises ``ResponseTruncated`` so callers
        can fail closed (e.g. a cut-off safety report must not count as a pass).
        """
        output_format = {"type": "json_schema", "schema": anthropic.transform_schema(schema)}
        prompt = user
        last_error = ""
        for _ in range(max_repairs + 1):
            resp = self.call(
                component,
                system,
                prompt,
                critical_path=critical_path,
                output_format=output_format,
                deadline=deadline,
                max_tokens=max_tokens,
            )
            if resp.stop_reason == "max_tokens":
                raise ResponseTruncated(f"{component}: output hit max_tokens")
            try:
                return schema.model_validate(json.loads(resp.text))
            except (json.JSONDecodeError, ValidationError) as exc:
                last_error = str(exc)
                prompt = (
                    f"{user}\n\nYour previous reply was invalid: {last_error[:500]}\n"
                    "Reply again with valid JSON only."
                )
        raise InvalidResponse(f"{component}: invalid after {max_repairs + 1} attempts: {last_error[:300]}")

    def warm_up(self, schemas: Sequence[type[BaseModel]]) -> threading.Thread:
        """Compile structured-output schemas in the background (PRD 12.1).

        The first call with a never-seen, complex schema can stall for 15-25 s while the API
        prepares it; later calls take about 2 s. Starting these tiny calls early (for example
        while the architect and storyteller run) hides that cost. Best effort: failures are
        ignored, and warm-up calls are not recorded in the run's metrics.
        """

        def one(schema: type[BaseModel]) -> None:
            try:
                self._client.messages.create(
                    model=self.model,
                    max_tokens=16,
                    system="Warm-up request.",
                    messages=[{"role": "user", "content": "Return an empty object."}],
                    thinking=config.THINKING,
                    output_config={
                        "effort": "low",
                        "format": {"type": "json_schema", "schema": anthropic.transform_schema(schema)},
                    },
                    timeout=60.0,
                )
            except Exception:  # noqa: BLE001 - warm-up must never affect the real request
                pass

        def run() -> None:
            with ThreadPoolExecutor(max_workers=max(len(schemas), 1)) as pool:
                list(pool.map(one, schemas))

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        return thread
