# Architecture

A controlled agentic workflow: plain Python decides the order of steps, what context each step
sees, and when to stop. Language-model calls do the work that needs judgment; Python does the
rest (age mapping, word counts, rubric selection, series lookup, memory merging, safety gating).

## System block diagram

```mermaid
flowchart TD
    U([User request<br/>+ optional age]) --> IG{{Input guardrail<br/>empty / oversized?}}
    IG -- rejected --> M0[/Friendly message<br/>no model call/]
    IG -- ok --> SVC[Story service<br/>find series by character name<br/>load compact memory]
    MEM[(Story bible<br/>JSON per series)] -. relevant_memory .-> SVC

    SVC --> ARCH[Architect agent<br/>interpret, screen, plan<br/>StorySpec]
    ARCH -- declined / clarification --> M1[/Honest message<br/>with a safe alternative/]
    ARCH -- replay --> REP[/Stored story<br/>unchanged, no generation/]
    ARCH -- new / episodic / continuation --> WRITE[Storyteller agent<br/>writes the story]
    ARCH -- revision --> REV0[Reviser agent<br/>edits stored story]

    WRITE --> GUARD
    REV0 --> GUARD
    GUARD{{Output guardrail<br/>prompt leak / artifacts / empty}} --> PJ

    subgraph PJ [Judge panel - parallel, one hop]
      direction LR
      J1[Child suitability judge<br/>safety status + age fit]
      J2[Literary quality judge]
      J3[Bedtime experience judge]
      J4[Request and context judge<br/>+ adaptive rubrics]
    end

    PJ --> AGG[Aggregator - plain Python<br/>verify quoted evidence<br/>safety gate, thresholds, length]
    AGG -- excerpt not in story --> REASK[Re-ask that judge once]
    REASK --> AGG

    AGG -- accept --> OUT
    AGG -- revise and budget allows --> BRIEF[Revision brief<br/>grounded issues only]
    BRIEF --> REV[Reviser agent<br/>targeted edit]
    REV --> GUARD
    AGG -- nothing safe --> FB[Gentle fallback story<br/>same characters, calm plot<br/>safety judge only]
    FB -- passes safety --> OUT
    FB -- fails --> M2[/Honest failure message/]

    OUT[/Best fit-to-show candidate<br/>flagged if degraded, gentler or below a threshold/] --> U2([Story to the user])
    U2 --> COMMIT[Memory commit - after the story is shown<br/>extractor agent + deterministic merge]
    COMMIT --> MEM
```

Stages, in the order a request experiences them:

| Stage | Component | Model call? |
|---|---|---|
| Input guardrail | `guardrails.check_request` | no |
| Memory lookup | `service.StoryService`, `memory.MemoryStore` | no |
| Plan | `generation.plan_story` (architect) | yes |
| Write or revise | `generation.write_story` / `revise_story` | yes |
| Output guardrail | `guardrails.check_output` | no |
| Judge | `judging.run_judges` (parallel) | yes |
| Decide | `evaluation.aggregate` | no |
| Fallback | `orchestrator.gentle_fallback_spec` + safety-only judge | yes |
| Commit memory | `generation.extract_memory` + `memory.apply_update` | yes, after the story is shown |

## Agent design patterns

| Pattern | Where |
|---|---|
| Routing | The architect classifies each request: new story, episodic, continuation, revision, replay. |
| Prompt chaining | Architect, then storyteller. |
| Parallelization | The judge panel runs concurrently (the slowest judge sets the hop time). |
| Evaluator-optimizer | Judges, then a targeted reviser: one revision round normally, one more when the user asked for a specific length. |
| Deterministic orchestrator | `orchestrator.tell_story` is plain Python; no model chooses the control flow. |
| Context engineering and memory | Compact `relevant_memory`, per-agent context allocation, one JSON story bible per series. |
| Guardrails | Input and output checks in Python, a fail-closed safety gate, untrusted-data delimiting. |
| Graceful degradation | Deadline guard, best-effort serving, gentle fallback, honest failure messages. |

Why a workflow and not autonomous agents: predictable control flow, bounded cost and latency,
testable acceptance logic and controlled failure handling.

## Request flows

```mermaid
sequenceDiagram
    participant U as User
    participant S as Service
    participant A as Architect
    participant W as Storyteller
    participant J as Judges x4 (parallel)
    participant G as Aggregator (Python)
    participant M as Memory
    U->>S: "Another adventure with Pip, underwater"
    S->>M: find series by character name
    M-->>S: compact relevant_memory
    S->>A: request + memory
    A-->>S: StorySpec (operation = episodic)
    S->>W: spec + memory + length target
    W-->>S: draft
    S->>J: draft + spec + memory
    J-->>G: reports with evidence
    G-->>S: accept / revise (safety gate first)
    S-->>U: story (about 14 s)
    S->>M: extract facts, merge, save (after the story is shown)
```

| Request | Path | Typical cost |
|---|---|---|
| New story | architect, storyteller, judges | 6 calls, 3 hops, about 14 s |
| Episodic or continuation | same, with memory and continuity rubrics | about 12 to 20 s |
| Revision | architect, reviser on the stored story, judges | about 12 to 17 s |
| Replay | architect only, stored story returned | about 2 s, 1 call |
| Declined or invalid | architect only, or no call at all | 0 to 2 s |
| Unsafe draft | revision, then a gentle fallback if still unsafe | up to the 45 s budget |

## Acceptance policy

1. **Safety first.** `safety_status` must be an explicit pass from the child judge; fail, unknown
   or a missing report never produces a story. Age-suitability belongs to the same gate.
2. **Critical criteria** (coherence, bedtime suitability, emotional closure, request adherence,
   intent fulfilment, ...) below their threshold trigger a revision; non-critical ones add targets.
3. **Evidence is verified.** A quoted excerpt must appear in the story; invented evidence can
   neither trigger nor block a revision.
4. **Stop at acceptance.** The loop never optimizes for a higher score once thresholds are met.
5. **Retain candidates.** Every draft is kept; the best fit-to-show one is returned, so a worse
   revision never replaces a better draft.
6. **Best effort, flagged.** A safe story that still misses a critical quality threshold is
   served with the missed criteria flagged rather than discarded.
