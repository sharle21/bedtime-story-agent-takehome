"""B1 and B1+ single-prompt baselines (PRD Experiment A).

One model call, no architect, judges or reviser. These are the controls the full pipeline
has to beat to justify its extra calls and latency.
"""

from bedtime.pipeline.audience import LengthSpec
from bedtime.config import Component
from bedtime.gateway.llm import Gateway
from bedtime.models import StoryOutput
from bedtime.prompt_builder import build_baseline


def run_baseline(
    gateway: Gateway,
    request_text: str,
    target_age: int | None = None,
    *,
    plus: bool = False,
    length: LengthSpec | None = None,
) -> StoryOutput:
    """Generate a story with the B1 (``plus=False``) or B1+ (``plus=True``) prompt."""
    pair = build_baseline(request_text, target_age, plus=plus, length=length)
    return gateway.call_json(Component.BASELINE, pair.system, pair.user, StoryOutput)
