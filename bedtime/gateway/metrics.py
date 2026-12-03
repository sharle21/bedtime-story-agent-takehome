"""Call accounting: latency, token usage and serial-hop counting.

Implements PRD section 12.1 (latency design and reporting) and the observability row of
section 3 C1. Every model call produces one ``CallRecord``; a ``MetricsCollector``
gathers the records for one pipeline run and summarises them.

Why count "serial hops" instead of calls: parallel judges add tokens but not wall-clock,
so the number of calls overstates latency. A hop is a group of calls that overlap in
time, so four judges running together count as one hop.
"""

import math
import threading
from collections import defaultdict
from dataclasses import dataclass

from bedtime.config import Component


@dataclass(frozen=True)
class CallRecord:
    """One model call, as measured by the gateway.

    ``start_s`` and ``end_s`` come from ``time.perf_counter()``. ``critical_path`` is
    False for work that happens after the story is returned (e.g. memory extraction):
    it still costs tokens but does not delay the user.
    """

    component: Component
    start_s: float
    end_s: float
    input_tokens: int
    output_tokens: int
    attempts: int = 1
    ok: bool = True
    critical_path: bool = True
    cache_read_tokens: int = 0  # prompt tokens served from the cache (input_tokens includes them)
    cache_creation_tokens: int = 0  # prompt tokens written to the cache (input_tokens includes them)

    @property
    def latency_s(self) -> float:
        return self.end_s - self.start_s


@dataclass(frozen=True)
class ComponentStats:
    """Totals for one component (e.g. all judge calls in a run)."""

    calls: int
    total_latency_s: float
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int = 0


@dataclass(frozen=True)
class RunSummary:
    """Numbers for ONE run of the pipeline (one story request).

    The README reports these per execution path (PRD 12.1, section 4): the experiment
    script groups many RunSummary objects by path (e.g. "new story, accepted first
    time") and takes p50/p95 of ``wall_clock_s`` across them with ``percentile``.
    """

    wall_clock_s: float  # critical-path calls only
    serial_hops: int  # critical-path calls only
    calls: int  # all calls: this is the cost view
    input_tokens: int
    output_tokens: int
    by_component: dict[Component, ComponentStats]
    cache_read_tokens: int = 0
    cache_creation_tokens: int = 0


def count_serial_hops(intervals: list[tuple[float, float]]) -> int:
    """Count groups of time-overlapping intervals.

    Sort by start time. An interval that starts at or after the current group's end opens
    a new hop; otherwise it overlaps and extends the current group.
    """
    hops = 0
    group_end: float | None = None
    for start, end in sorted(intervals):
        if group_end is None or start >= group_end:
            hops += 1
            group_end = end
        else:
            group_end = max(group_end, end)
    return hops


def percentile(values: list[float], q: float) -> float:
    """Percentile ``q`` (0-100) with linear interpolation, e.g. p50 and p95 across runs."""
    if not values:
        raise ValueError("percentile of an empty list")
    ordered = sorted(values)
    rank = (len(ordered) - 1) * q / 100
    low, high = math.floor(rank), math.ceil(rank)
    return ordered[low] + (ordered[high] - ordered[low]) * (rank - low)


class MetricsCollector:
    """Thread-safe store of ``CallRecord`` objects for one run.

    Thread safety matters because the specialist judges run concurrently (PRD 12.1).
    """

    def __init__(self) -> None:
        self._records: list[CallRecord] = []
        self._lock = threading.Lock()

    def record(self, rec: CallRecord) -> None:
        """Add one call record."""
        with self._lock:
            self._records.append(rec)

    @property
    def records(self) -> list[CallRecord]:
        """A copy of the records so far."""
        with self._lock:
            return list(self._records)

    def summary(self) -> RunSummary:
        """Summarise the run. Wall-clock and hops use critical-path calls; tokens use all."""
        records = self.records
        path = [r for r in records if r.critical_path]
        wall = max((r.end_s for r in path), default=0.0) - min(
            (r.start_s for r in path), default=0.0
        )
        grouped: dict[Component, list[CallRecord]] = defaultdict(list)
        for r in records:
            grouped[r.component].append(r)
        by_component = {
            comp: ComponentStats(
                calls=len(rs),
                total_latency_s=sum(r.latency_s for r in rs),
                input_tokens=sum(r.input_tokens for r in rs),
                output_tokens=sum(r.output_tokens for r in rs),
                cache_read_tokens=sum(r.cache_read_tokens for r in rs),
            )
            for comp, rs in grouped.items()
        }
        return RunSummary(
            wall_clock_s=wall,
            serial_hops=count_serial_hops([(r.start_s, r.end_s) for r in path]),
            calls=len(records),
            input_tokens=sum(r.input_tokens for r in records),
            output_tokens=sum(r.output_tokens for r in records),
            cache_read_tokens=sum(r.cache_read_tokens for r in records),
            cache_creation_tokens=sum(r.cache_creation_tokens for r in records),
            by_component=by_component,
        )
