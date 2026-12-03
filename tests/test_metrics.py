"""Tests for metrics.py: serial-hop counting, critical-path accounting, percentiles."""

import pytest

from bedtime.config import Component
from bedtime.gateway.metrics import CallRecord, MetricsCollector, count_serial_hops, percentile


def _call(component: Component, start: float, end: float, **kw: object) -> CallRecord:
    return CallRecord(component, start, end, input_tokens=100, output_tokens=50, **kw)  # type: ignore[arg-type]


def test_parallel_calls_count_as_one_hop() -> None:
    assert count_serial_hops([(0.0, 4.0), (0.1, 3.0), (0.2, 3.9)]) == 1


def test_sequential_calls_count_as_separate_hops() -> None:
    assert count_serial_hops([(0.0, 1.0), (1.0, 2.0), (2.5, 3.0)]) == 3


def test_empty_has_zero_hops() -> None:
    assert count_serial_hops([]) == 0


def test_happy_path_is_three_hops_with_parallel_judges() -> None:
    m = MetricsCollector()
    m.record(_call(Component.ARCHITECT, 0.0, 4.0))
    m.record(_call(Component.STORYTELLER, 4.0, 10.0))
    for i in range(4):
        m.record(_call(Component.JUDGE, 10.0 + i * 0.01, 14.0))
    s = m.summary()
    assert s.serial_hops == 3
    assert s.calls == 6
    assert s.wall_clock_s == pytest.approx(14.0)
    assert s.by_component[Component.JUDGE].calls == 4


def test_off_critical_path_call_costs_tokens_but_not_latency() -> None:
    m = MetricsCollector()
    m.record(_call(Component.STORYTELLER, 0.0, 6.0))
    m.record(_call(Component.MEMORY, 6.5, 9.0, critical_path=False))
    s = m.summary()
    assert s.wall_clock_s == pytest.approx(6.0)
    assert s.serial_hops == 1
    assert s.calls == 2
    assert s.input_tokens == 200


def test_percentile_interpolates() -> None:
    values = [10.0, 20.0, 30.0, 40.0]
    assert percentile(values, 50) == pytest.approx(25.0)
    assert percentile(values, 100) == pytest.approx(40.0)
    assert percentile([7.0], 95) == pytest.approx(7.0)


def test_percentile_rejects_empty() -> None:
    with pytest.raises(ValueError):
        percentile([], 50)
