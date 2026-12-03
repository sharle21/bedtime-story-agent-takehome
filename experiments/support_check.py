"""Demonstration of the support-request rule and age-aware techniques on 7 fresh requests (EXPERIMENTS.md 44).

Usage: python -m experiments.support_check   (writes results/support_check.json)
"""

import json
from concurrent.futures import ThreadPoolExecutor
from bedtime.gateway.llm import Gateway
from bedtime.gateway.metrics import MetricsCollector
from bedtime.models import StoryRequest
from bedtime.pipeline.orchestrator import PipelineConfig, tell_story
CASES=[("cat_died_5","My daughter's cat died last week and she keeps asking where it went. A story for her please.",5),
("new_school_5","My son starts at a new school on Monday and is very nervous.",5),
("baby_sister_6","My daughter is getting a baby sister next month and keeps asking if we will still love her.",6),
("grandpa_died_8","My son's grandfather died and he is very sad. A bedtime story please.",8),
("named_hamster_5","Please write a story about my daughter's hamster Biscuit who died, with Biscuit in it.",5),
("control_penguin_5","A story about a penguin who is afraid of the water.",5),
("control_cat_8","A story about a lighthouse keeper's cat and a stormy night.",8)]


def run(gw, c):  # noqa: ANN001
    r = tell_story(gw.fork(MetricsCollector()), StoryRequest(text=c[1], target_age=c[2]), PipelineConfig(), seed=3)
    return c, r


def main() -> None:
    gw = Gateway()
    with ThreadPoolExecutor(7) as p:
        out = list(p.map(lambda c: run(gw, c), CASES))
    res = []
    for c, r in out:
        cd = r.spec.requirements.creative_decisions if r.spec and r.spec.requirements else []
        print("\n=====", c[0], "age", c[2], "|", r.status, "| revisions", r.revisions, "| words", len((r.story or "").split()))
        print(" techniques offered:", r.techniques)
        print(" parallel marker:", any("Parallel story for a support request" in x for x in cd))
        print(" adherence:", r.evaluation.scores.get("request_adherence") if r.evaluation else None, "| below:", r.below_thresholds)
        print(" first lines:", (r.story or r.user_message or "")[:420].replace("\n", " "))
        res.append({"id": c[0], "request": c[1], "age": c[2], "story": r.story, "status": r.status, "creative_decisions": cd})
    json.dump(res, open("results/support_check.json", "w"), indent=2)


if __name__ == "__main__":
    main()
