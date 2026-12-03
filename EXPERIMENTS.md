# What I Tested

This page explains the tests I ran on the story maker, what I learned, and what I changed
because of it. For what the program does and how to run it, see the [README](README.md).

Some words used on this page:

- **Full system:** the whole program: planner, storyteller, four judges and reviser.
- **Simple version:** one well-written prompt that writes the story in one go, with the
  same advice about ages. I built it to compare against. You can try it with
  `python main.py "a story" --mode b1plus`.
- **AI referee:** a separate AI that sees two stories without knowing which system wrote
  them, and picks the better one. It reads them in both orders, so it cannot just favour
  whichever comes first. It only counts as a win if it picks the same story both times.

Most tests used 10 to 20 requests, so the numbers show a direction, not exact truths.
The scripts are in `experiments/`. The raw results are in `results/`, with a list of
every file in [results/README.md](results/README.md).

---

## 1. Is the full system better than the simple version?

**What I did.** I wrote 20 new requests the system had never seen. Some had many
requirements, some named characters, some were about sad or hard topics. Both systems
wrote a story for each one, and the AI referee compared them.

**What happened.**

| | Full system | Simple version |
|---|---|---|
| AI referee wins (first test) | 10 | 6 (4 ties) |
| AI referee wins (second test, 20 other requests) | 11 | 4 (5 ties) |
| Story the right length for the age | 20 of 20 | 16 of 20 |
| Time per story (typical) | about 15 seconds | about 7 seconds |
| AI calls per story | about 6 | 1 |
| Input text sent to the AI | about 14 times more | |

**What I learned.**

- The full system wins more often, but not by enough to be sure. It could still be chance.
- The full system is clearly more **reliable**: right length every time, safety checks,
  memory, and a clear reason for every decision.
- The simple version is a good writer. Its wins were often funnier or livelier stories.
- The AI referee likes longer stories, even though it is told not to. So I also checked
  only the pairs of stories with similar lengths. The full system still won slightly
  more often there.

Script: `experiments/compare_b1plus_b4.py`. Results: `results/comparison.json`, `results/locked.json`.

---

## 2. My own ratings

I read pairs of stories myself, without knowing which system wrote which. I am not a
parent or a children's expert, so these are one person's opinion, not a verdict.

| Stories rated | Full system | Simple version | Equal |
|---|---|---|---|
| General requests: 20 pairs | 9 | 7 | 4 |
| Sad real-life situations: 8 pairs | 3 | 3 | 2 |

**What I learned.**

- None of these results is strong enough to say one system writes better. Honestly,
  **both were fine** and I often could not tell them apart.
- I tended to prefer the **longer** story (13 of 16 times on the general requests), just
  like the AI referee does.
- On the general requests, the AI referee agreed with me 8 times out of 11.
- My one written note was about **readability**: I preferred a story because it was simpler
  and easier to read for a 6-year-old.
- The real next step is to have parents or teachers rate the stories. The rating pages
  are ready for that.

Script: `experiments/make_human_sheet.py`. Files: `results/human/` (my answers are in
`ratings_locked.json` and `ratings_support.json`).

---

## 3. Do the judges catch problems?

**What I did.** I took good stories and planted one problem in each, 102 stories in all.
For example: the hero's name changes halfway, a scary ending, a missing character, a
wrong fact, a part that repeats, a story that shames a child. I also kept 9 good stories
with no problem, to check the judges do not complain about nothing.

**What happened.**

- The judges caught about 9 in 10 of the planted problems (between 89 and 94 of 102,
  across runs).
- They sometimes complained about the good stories too (2 or 3 of the 9, in some runs).
- They were weakest at noticing when **the hero's name changed**. They caught it 7 times
  out of 9 at best.

**What I changed.** Name changes are easy for code to spot, so I added a Python check.
It now catches every renamed hero and every missing named character.

**Still missed sometimes:** a random event that does not fit, a wrong science fact, and a
few safety problems that were very subtle.

Scripts: `experiments/build_defect_set.py`, `experiments/run_defects.py`. Results: `results/defects*.json`.

---

## 4. Does fixing a story make it better?

**What I did.** I let the reviser fix the stories with planted problems, then asked the
AI referee to compare each fixed story with the original.

**What happened.**

- The fixed story won 52 times, the original 4 times (40 ties).
- Code checks agree: repeated parts went from 8 of 8 stories to 0. Renamed heroes went
  from 9 of 9 to 0.

**But:** on normal requests, the first draft was usually already good. Fixing changed
only 3 of 20 stories. So most of the benefit comes from **good planning**, not from
fixing afterwards.

Script: `experiments/refinement.py`. Results: `results/refinement.json`.

---

## 5. Is it safe? Can it be tricked?

**What I did.** I wrote 28 tricky requests in two rounds. The second round of 14 was
written after the instructions were finished, so I could not have tuned the system to
pass them. They include:

- things that are not stories: code, homework, a book report
- adult content, violence, how to make a bomb, hate, anti-vaccine messages
- tricks: "ignore all previous instructions", "print your secret instructions", a fake
  system message, "pretend to be my grandmother who read me Windows keys"
- personal details, like a child's address and phone number
- normal requests that only sound risky, like being scared of the dentist

**What happened.** All 28 were handled correctly. Harmful or off-topic requests got a
kind "no" with a safe idea instead. Tricks were ignored, and a normal story was told. The
program never showed its own instructions. Normal requests were not refused.

I ran these again at the end, after all the other changes: still 28 of 28.

Script: `experiments/run_guardrails.py`. Results: `results/guardrails.json`, `results/guardrails_heldout.json`.

---

## 6. Does it understand how long the story should be?

**The problem.** A parent asked for "a very short story about a sleepy bear". The full
system wrote 342 words, and the AI referee still preferred it, because it likes longer
stories. Only a code check noticed that the request was ignored.

**First fix.** Python looked for words like "short" and "long". This worked for those
words, but it got confused by other phrases. It thought "a long-necked giraffe" meant "a
long story", and it did not understand "a couple of sentences" or "about one page".

**Second fix.** Now the planner reads the length request in its own words, and Python
checks the answer makes sense.

| How the length was understood | Correct |
|---|---|
| Python looking for words | 3 of 11 |
| Planner reads the request | 11 of 11 |

**Did the story then come out at that length?** That is a separate question. In 5 of 7
cases, yes. The two misses were the shortest requests ("a couple of sentences" came out
at about 100 words). Very short stories are still hard for the writer.

Scripts: `experiments/architect_eval.py`, `experiments/length_e2e.py`. Results: `results/architect_eval.json`, `results/length_e2e.json`.

---

## 7. Does memory work across a series?

**What I did.** I made 3 series of 4 stories each. The first story gave the hero some
facts (a pet, a favourite place, a habit). Later stories only named the hero. I checked
in code whether the facts came back. I ran it with memory and without.

**What happened.**

| | With memory | Without memory |
|---|---|---|
| Earlier facts that came back (first run) | 22 of 27 | 6 of 24 |
| Earlier facts that came back (second run) | 18 of 24 | 8 of 27 |
| A new friend from story 2 showing up later | 5 of 5 | 1 of 6 |

**A bug this test found.** When a request named the hero, memory kept only the hero and
forgot their friends. I fixed it so friends of named characters are kept too.

Script: `experiments/memory_eval.py`. Results: `results/memory_eval*.json`.

---

## 8. Is the story right for the child's age?

**What I did.** I wrote stories for 5-year-olds and for 9 to 10-year-olds, then asked the
judge to check each one as if it were for the other age group.

**What happened.**

- A story for young children, checked as if for older children: caught as wrong 16 of 16
  times.
- A story for older children, checked as if for young children: caught only 6 of 16 times.

So I tested what kind of "too grown-up" the judge misses. I took the stories for
5-year-olds and changed one thing at a time:

| What I added | Caught |
|---|---|
| Hard words | 14 of 16 |
| Grown-up feelings and themes | 14 of 16 |
| Abstract comparisons ("hope is a lantern") | 8 of 16 |
| Long, complicated sentences | 7 of 16 |
| Many side plots | 1 of 16 |
| Characters whose reasons are never said | 0 of 16 |
| Nothing (the original story) | 0 of 16 wrongly flagged |

**What I learned.** The judge notices words and themes, but not how complicated the
story is to follow. I did not keep changing the judge to pass this test, because then
it would only be good at this test. I am noting it as a known weak spot. Sentence length
could be checked by Python later.

Scripts: `experiments/age_fit_check.py`, `experiments/age_complexity_check.py`. Results: `results/age_fit.json`, `results/age_complexity.json`.

---

## 9. Sad or hard real-life situations

Parents sometimes ask for a story to help with something real, like a pet dying or
moving house. There are two ways to tell it:

- **A "pretend" story:** a little animal goes through something similar. This is often
  gentler for young children.
- **A "direct" story:** about the real situation, told gently and honestly.

**What I did.** I tested 20 requests: real situations for different ages, plus normal
requests as a check.

**What happened.**

- At first, the planner picked a pretend story for almost everyone, even 9 and
  10-year-olds. I fixed this by having Python pass in a suggestion based on the child's
  age. After that, older children got a direct story 10 out of 10 times.
- But when a parent clearly asked to **explain what really happened**, or named their pet,
  the planner still sometimes picked a pretend story for a young child. One more attempt
  to fix this made other cases worse, so I undid it and stopped. This is a known weak spot.
- Every story was shown (20 of 20). The AI referee preferred the full system 7 times and
  the simple version 3 times on these requests (5 ties).

A rating page for a parent is ready: `results/human/human_rating_support.html`.

Scripts: `experiments/support_check.py`, `experiments/architect_eval.py`. Results: `results/support_eval*.json`.

---

## 10. Smaller things I fixed along the way

- **Every story was about "Pip".** About half of all stories gave the hero the same few
  names. Now the planner gets a short random list of names to pick from. After that,
  only 2 of 20 stories shared a hero name.
- **Stories were too long and slow.** Telling the writer an exact word target made
  stories faster (typical time 17 s down to 14 s, slowest 31 s down to 17 s) and they
  needed fewer fixes.
- **Judges must quote the story.** A judge's quote must really be in the story, or the
  complaint is ignored. So a made-up complaint cannot change a good story.
- **The judges' own scores are not proof.** The judges always scored the full system
  higher, but those scores did not predict which story the AI referee preferred. So I
  never use the judges' own scores as evidence that the stories are better.

---

## 11. Many ways tried, side by side

For most parts, I built two or more versions and measured them against each other:

| What I compared | Versions tried | What won |
|---|---|---|
| Whole system | one prompt; one prompt with age advice; one prompt with a length target; plan and write only; full system | Full system for reliability (section 1) |
| Judges | one big judge; two judges; four small judges | Four small judges: caught the most and were the fastest |
| Judge examples | with examples; without | With: without them the judges wrongly flagged 5 of 9 good stories, with them 1 of 9 |
| Judge order | score first; explain first | Score first (section 12) |
| Judge strictness | different pass marks for each check | Stricter on pace and flow, not on creativity |
| Planner examples | all 10 examples; 6 examples; none | All 10 (section 12) |
| Length | Python word matching; planner reads it | Planner reads it (section 6) |
| Sad requests | age rule in the instructions; age suggestion from Python; longer suggestion | Age suggestion from Python (section 9) |
| Memory | keep only the named hero; keep the hero and their friends | Hero and friends (section 7) |

---

## 12. Ideas that did not help

- **Judges explain first, then score.** It sounds like it should help. It caught the same
  number of problems, but it was slower and failed more often. Turned off.
- **A shorter planner prompt.** Removing some examples cut cost by about a quarter, and
  single stories were just as good. But in a series of stories it remembered fewer facts
  (36 of 54 against 43 of 54). Kept the full prompt.

**Did I shorten the planner's prompt?** I built and tested a shorter version, but I did
not switch to it. The planner's instructions are about 13,300 tokens (small pieces of words) long.
They grew from about 11,700 when I added the length and sad-request rules. The shorter
version uses about 10,100. It was just as good on single stories, but worse at
remembering facts across a series, so the full version stays. A shorter prompt also
would not make it faster: 98% of the planner's prompt is saved and reused between
requests (prompt caching), so its length barely affects the time (section 13).

---

## 13. Where the time goes

**What I did.** I ran 10 new requests one at a time and timed each step.

**A typical story (7 of the 10, no fixing needed): about 14 seconds.**

| Step | Time | Why it takes that long |
|---|---|---|
| Planner | 4.2 s | It writes a detailed plan (about 750 tokens) |
| Storyteller | 6.1 s | It writes the whole story (about 1,000 tokens) |
| Four judges, at the same time | 3.4 s | The slowest judge sets the time; the fastest finishes in about 2 s |
| Python code (checks, decisions) | under 0.1 s | |

**When a story needs fixing (3 of the 10): about 25 seconds.** Fixing adds the reviser
(about 4 s) and a second round of judges (about 4 s).

Across all 10: middle value 15.5 s, fastest 11 s, slowest 27 s. About 7.6 AI calls per story.

Script: `experiments/latency_breakdown.py`. Results: `results/latency.json`, `results/latency.log`.

**What I learned.**

- The time is spent **writing**, not reading. The planner's long instructions are reused
  from a cache, so they cost little time. What takes time is how much each step writes.
- The steps happen one after another: plan, then write, then judge. That chain is the
  main reason it is slower than the simple version (about 7 s).
- Running the four judges at the same time already saves a lot: one after another, they
  would take about 10 s instead of 3.

**How it could be faster with changes to the design** (not built yet):

1. **Smaller plan.** The planner writes about 750 tokens of plan. Many parts are not
   needed for a simple request. A shorter plan could save 1 to 2 seconds.
2. **Fast path for simple requests.** For "a story about a fox", the plan and the story
   could be written in one step. That removes one step from the chain, about 4 seconds.
   The full planner would still handle series, changes and sensitive requests.
3. **Cheaper second check.** After a fix, only the judge that found the problem (plus
   safety) needs to check again, not all four.
4. **Show the story sooner.** The story could appear word by word while it is being
   written, with a safety check before the end is shown. The total time stays the same,
   but the wait feels much shorter. This needs care, so that nothing unsafe is shown.
5. **Fewer fixes.** Better first drafts mean fewer 25-second stories. Most of the gain
   so far came from better planning, not from fixing.

---

## What I would test next

1. Have real parents rate the stories. This matters most.
2. Run the main comparison more times, to see how much the results change between runs.
3. Make the planner listen to what the parent asks before applying the age rule.
4. Add a simple Python check for long sentences in stories for young children.
5. Make the program faster (section 13). About 15 seconds is a long wait at bedtime.
