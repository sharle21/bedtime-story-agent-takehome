"""Tests for llm.py using a fake client (no network)."""

from types import SimpleNamespace
from typing import Any

import anthropic
import httpx2 as httpx  # the installed SDK's HTTP library (needed to build SDK error objects)
import pytest
from pydantic import BaseModel

from bedtime import config
from bedtime.config import Component
from bedtime.gateway.llm import Gateway, InvalidResponse, LLMError, MissingAPIKeyError, ResponseTruncated


class Verdict(BaseModel):
    safe: bool
    reason: str


def _msg(text: str, stop: str = "end_turn") -> Any:
    return SimpleNamespace(
        content=[SimpleNamespace(type="text", text=text)],
        usage=SimpleNamespace(input_tokens=10, output_tokens=5),
        stop_reason=stop,
    )


class FakeClient:
    """Returns queued items in order; an Exception item is raised instead."""

    def __init__(self, *items: Any) -> None:
        self.items = list(items)
        self.calls: list[dict[str, Any]] = []
        self.messages = self

    def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        item = self.items.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _rate_limit() -> anthropic.RateLimitError:
    req = httpx.Request("POST", "https://example.invalid")
    return anthropic.RateLimitError("slow down", response=httpx.Response(429, request=req), body=None)


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("bedtime.gateway.llm.time.sleep", lambda _s: None)


def test_call_uses_component_config_and_records_metrics() -> None:
    client = FakeClient(_msg("Once upon a time"))
    gw = Gateway(client=client)
    resp = gw.call(Component.STORYTELLER, "sys", "user")
    sent = client.calls[0]
    settings = config.COMPONENT_CONFIG[Component.STORYTELLER]
    assert resp.text == "Once upon a time"
    assert sent["max_tokens"] == settings.max_tokens
    assert sent["output_config"] == {"effort": settings.effort}
    assert sent["thinking"] == {"type": "disabled"}  # hidden thinking inflates latency and tokens
    # Haiku 5.5 rejects sampling parameters, so none may be sent.
    assert not {"temperature", "top_p", "top_k", "extra_body"} & sent.keys()
    assert sent["system"] == [{"type": "text", "text": "sys", "cache_control": {"type": "ephemeral"}}]
    assert sent["messages"] == [{"role": "user", "content": "user"}]
    summary = gw.collector.summary()
    assert summary.calls == 1 and summary.input_tokens == 10 and summary.output_tokens == 5


def test_transient_error_is_retried_and_attempts_recorded() -> None:
    gw = Gateway(client=FakeClient(_rate_limit(), _msg("ok")))
    assert gw.call(Component.ARCHITECT, "s", "u").text == "ok"
    assert gw.collector.records[0].attempts == 2


def test_gives_up_after_bounded_retries() -> None:
    gw = Gateway(client=FakeClient(*[_rate_limit() for _ in range(config.MAX_RETRIES + 1)]))
    with pytest.raises(LLMError):
        gw.call(Component.ARCHITECT, "s", "u")
    rec = gw.collector.records[0]
    assert rec.ok is False and rec.attempts == config.MAX_RETRIES + 1


def test_call_json_returns_validated_object() -> None:
    gw = Gateway(client=FakeClient(_msg('{"safe": true, "reason": "gentle"}')))
    assert gw.call_json(Component.JUDGE, "s", "u", Verdict) == Verdict(safe=True, reason="gentle")


def test_call_json_repairs_once_then_succeeds() -> None:
    client = FakeClient(_msg("not json"), _msg('{"safe": false, "reason": "scary"}'))
    gw = Gateway(client=client)
    assert gw.call_json(Component.JUDGE, "s", "u", Verdict).safe is False
    assert "previous reply was invalid" in client.calls[1]["messages"][0]["content"]


def test_call_json_fails_after_repairs_exhausted() -> None:
    gw = Gateway(client=FakeClient(_msg("bad"), _msg("still bad")))
    with pytest.raises(InvalidResponse):
        gw.call_json(Component.JUDGE, "s", "u", Verdict)


def test_truncated_json_is_not_repaired() -> None:
    client = FakeClient(_msg('{"safe": tr', stop="max_tokens"))
    with pytest.raises(ResponseTruncated):
        Gateway(client=client).call_json(Component.JUDGE, "s", "u", Verdict)
    assert len(client.calls) == 1


def test_missing_api_key_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr("bedtime.gateway.llm.load_dotenv", lambda: None)
    with pytest.raises(MissingAPIKeyError):
        Gateway()


# --- Deadline, timeout and warm-up (PRD 12.1) -------------------------------------------------------


def test_expired_deadline_raises_before_any_call() -> None:
    from bedtime.gateway.deadline import Deadline
    from bedtime.gateway.llm import DeadlineExceeded

    client = FakeClient(_msg("never sent"))
    gw = Gateway(client=client)
    with pytest.raises(DeadlineExceeded):
        gw.call(Component.JUDGE, "s", "u", deadline=Deadline(0.0))
    assert client.calls == [] and gw.collector.records == []


def test_call_timeout_is_capped_by_component_and_by_remaining_budget() -> None:
    from bedtime.gateway.deadline import Deadline

    client = FakeClient(_msg("a"), _msg("b"))
    gw = Gateway(client=client)
    gw.call(Component.JUDGE, "s", "u")
    assert client.calls[0]["timeout"] == config.COMPONENT_TIMEOUT_S[Component.JUDGE]
    gw.call(Component.JUDGE, "s", "u", deadline=Deadline(5.0))
    assert client.calls[1]["timeout"] <= 5.0


def test_retry_is_skipped_when_the_budget_is_nearly_gone() -> None:
    from bedtime.gateway.deadline import Deadline

    clock = iter([0.0, 0.0, 9.5, 9.5, 9.5, 9.5]).__next__  # budget 10 s, 9.5 s already used
    deadline = Deadline(10.0, clock=clock)
    client = FakeClient(_rate_limit(), _msg("should not be reached"))
    with pytest.raises(LLMError):
        Gateway(client=client).call(Component.JUDGE, "s", "u", deadline=deadline)
    assert len(client.calls) == 1


def test_max_tokens_override_is_used() -> None:
    client = FakeClient(_msg("a"))
    Gateway(client=client).call(Component.JUDGE, "s", "u", max_tokens=3600)
    assert client.calls[0]["max_tokens"] == 3600


def test_warm_up_is_best_effort_and_not_recorded() -> None:
    client = FakeClient(RuntimeError("boom"), RuntimeError("boom"))
    gw = Gateway(client=client)
    gw.warm_up([Verdict, Verdict]).join(timeout=5)
    assert gw.collector.records == [] and len(client.calls) == 2


def test_caching_can_be_switched_off_and_cache_tokens_are_recorded(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    monkeypatch.setattr(config, "PROMPT_CACHING", False)
    client = FakeClient(_msg("a"))
    Gateway(client=client).call(Component.JUDGE, "plain system", "u")
    assert client.calls[0]["system"] == "plain system"  # no cache marker when disabled

    monkeypatch.setattr(config, "PROMPT_CACHING", True)
    cached = _msg("b")
    cached.usage = SimpleNamespace(input_tokens=120, output_tokens=5, cache_read_input_tokens=11500, cache_creation_input_tokens=0)
    gw = Gateway(client=FakeClient(cached))
    gw.call(Component.ARCHITECT, "s", "u")
    s = gw.collector.summary()
    assert s.input_tokens == 11620 and s.cache_read_tokens == 11500  # total prompt tokens, cached share shown
    assert s.by_component[Component.ARCHITECT].cache_read_tokens == 11500


def test_a_rejected_request_is_not_retried_and_becomes_an_llm_error() -> None:
    req = httpx.Request("POST", "https://example.invalid")
    bad = anthropic.BadRequestError("compiled grammar is too large", response=httpx.Response(400, request=req), body=None)
    gw = Gateway(client=FakeClient(bad, _msg("never reached")))
    with pytest.raises(LLMError, match="request rejected"):
        gw.call(Component.ARCHITECT, "s", "u")
    assert gw.collector.records[0].attempts == 1 and gw.collector.records[0].ok is False
