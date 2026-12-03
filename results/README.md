# Results

These are the raw results of the tests described in [EXPERIMENTS.md](../EXPERIMENTS.md).
They are here so anyone can check the numbers.

- **`.json` files** hold everything from a run: every request, the full story, every judge
  score, and the time and cost. They are long and not meant to be read from top to bottom.
- **`.log` files** hold the short summary the test printed at the end. Start with these.

All requests are made-up test cases. The fake names, addresses and phone numbers in the
safety tests are there on purpose.

| File | What it is | Section in EXPERIMENTS.md |
|---|---|---|
| `comparison.json`, `comparison_run.log` | Full system vs simple version on 20 new requests, with the AI referee's picks | 1 |
| `locked.json`, `locked_run.log` | The same comparison on 20 other requests | 1 |
| `human/human_rating_locked.html`, `human/human_key_locked.json` | The rating page for general requests, and which system wrote which story | 2 |
| `ablation.json` | The same 20 requests through every version of the system, with time and cost per step | 1, 11 |
| `defects.json`, `defects_run.log` | Judges checking 102 stories with planted problems: one big judge, two judges, four judges | 3, 11 |
| `defects_after_fix.json`, `defects_after_fix_zeroshot.json` | Four judges with and without examples | 3, 11 |
| `defects_after_adherence.json`, `defects_after_adherence.log` | The current judges | 3 |
| `defects_evidence_first.json`, `defects_evidence_first.log` | Judges that explain first, then score | 12 |
| `refinement.json`, `refinement_run.log` | Stories before and after fixing, with the AI referee's picks | 4 |
| `guardrails.json` | The first 14 tricky requests and what the system did | 5 |
| `guardrails_heldout.json` | 14 more, written after the instructions were finished | 5 |
| `architect_eval.json`, `architect_eval.log` | The planner alone on about 70 requests, with 3 sizes of instructions: length, sad requests, memory, safety | 6, 9, 12 |
| `length_e2e.json`, `length_e2e.log` | Whether the finished story was the length asked for | 6 |
| `memory_eval.json`, `memory_eval_v2.json` | Series of 4 stories with and without memory, before and after the "keep friends" fix | 7 |
| `memory_eval_examples.json`, `memory_eval_examples.log` | The same, with full vs shorter planner instructions | 12 |
| `age_fit.json` | Stories checked as if for the wrong age group | 8 |
| `age_complexity.json`, `age_complexity.log` | Stories for 5-year-olds made "too grown-up" in 6 ways | 8 |
| `support_eval.json`, `support_eval.log` | Sad real-life situations: stories from both systems and the AI referee's picks | 9 |
| `support_eval_summary.json` | The final numbers for section 9 on one short page | 9 |
| `human/human_rating_support.html`, `human/human_key_support.json` | A rating page for the sad-situation stories (8 of 20 rated) | 2, 9 |
| `architect_eval_support.json`, `architect_eval_support.log` | The planner alone on sad requests: "parent's wish first" rule | 9 |
| `architect_eval_support_v2.json`, `architect_eval_support_v2.log` | A further fix that made things worse, so it was undone | 9 |
| `pipeline.json`, `pipeline_lengthfix.json` | The full system on 14 requests, before and after the word-target fix that made it faster | 10 |
| `latency.json`, `latency.log` | Time taken by each step, for 10 requests | 13 |

The rating pages (`human/*.html`) open in a web browser. Do not open a `human_key` file
before rating its page: it says which system wrote each story.
