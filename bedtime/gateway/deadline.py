"""Shared end-to-end latency budget for one request (PRD 12.1, deadline guard).

One ``Deadline`` is created per request and passed to every model call, so retries and
timeouts can never push the whole request past its budget.
"""

import time
from collections.abc import Callable


class Deadline:
    """A countdown. ``clock`` is injectable so tests do not need real waiting."""

    def __init__(self, budget_s: float, clock: Callable[[], float] = time.perf_counter) -> None:
        self._clock = clock
        self._end = clock() + budget_s

    def remaining(self) -> float:
        """Seconds left, never negative."""
        return max(0.0, self._end - self._clock())

    def expired(self) -> bool:
        return self.remaining() <= 0.0

    def can_fit(self, seconds: float) -> bool:
        """Whether a task expected to take ``seconds`` still fits in the budget."""
        return self.remaining() >= seconds
