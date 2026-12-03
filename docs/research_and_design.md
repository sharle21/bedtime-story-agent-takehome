# Where the Rules Came From

The instructions given to the AI were not made up on the spot. I read articles about
bedtime stories and children's reading, plus research papers on writing stories with AI
and on using AI as a judge. I turned what I learned into rules, and then tested those
rules (see [EXPERIMENTS.md](../EXPERIMENTS.md)).

---

## 1. What makes a good bedtime story

| Source | What I took from it |
|---|---|
| [The Art of the Bedtime Story](https://bcls.lib.nj.us/blogs/post/the-art-of-the-bedtime-story/), Burlington County Library | Reading together, the bond between parent and child, bedtime as a calm ritual |
| [What Makes a Great Bedtime Story?](https://www.booknerdmommy.com/what-makes-a-great-bedtime-story/), Book Nerd Mommy (a parent's blog) | A calm feel, a gentle rhythm, and how comforting familiar stories are |
| [The Perfect Bedtime Story](https://medium.com/@hccb/perfect-bedtime-story-9c16a37c0209), HarperCollins Children's Books | Imagination, a meaningful message, and stories that sound good read aloud |

These shaped the **bedtime rules**: the story should be easy to read aloud, the last part
should be calmer than the middle, it should end warm and settled with no scary
cliffhanger, and calm should never mean boring.

## 2. How children understand stories

| Research | What I took from it |
|---|---|
| [The Relationship between Narrative Skills and Executive Functions across Childhood](https://pmc.ncbi.nlm.nih.gov/articles/PMC10453360/) (2023) | Children can follow more complicated stories as they grow |
| [Children's Narrative Elaboration After Reading a Storybook Versus Viewing a Video](https://pmc.ncbi.nlm.nih.gov/articles/PMC7596270/) | How children understand and retell stories |
| [The effects of shared storybook reading on word learning](https://pubmed.ncbi.nlm.nih.gov/29595311/), Flack et al. (2018) | Children learn new words from stories when the meaning is clear from what is happening |
| [Get the Story Straight: Contextual Repetition Promotes Word Learning from Storybooks](https://pmc.ncbi.nlm.nih.gov/articles/PMC3111254/), Horst et al. (2011) | Hearing the same story and characters again helps children learn |
| [The Seuss boost: Rhyme helps children retain words from shared storybook reading](https://doi.org/10.1177/0142723714544410), Read et al. (2014) | Rhyme, rhythm and predictable patterns help young listeners |
| [Benefits of a bedtime routine in young children](https://pubmed.ncbi.nlm.nih.gov/29195725/), Mindell & Williamson (2018) | A calm, regular bedtime gives children a feeling of safety |
| [How Could Children's Storybooks Promote Empathy?](https://pmc.ncbi.nlm.nih.gov/articles/PMC6370723/) | Stories help children understand how others feel |

These shaped the **age rules**:

- **Ages 5 to 6:** clear events, familiar words, new words explained by what is happening,
  a small cast, a simple order of events, and some repetition and predictable patterns.
- **Ages 7 to 8:** richer words, simple guessing about what happens next, and more about
  how characters feel about each other.
- **Ages 9 to 10:** richer words, hints about what is coming, mixed feelings, and nothing
  that feels babyish.

They also shaped the **storytelling tools** offered to the writer (repeated phrases,
gentle wordplay, sound words, showing feelings through actions), and the idea of
**memory**: bringing back familiar characters in a series.

## 3. Writing stories with AI

| Research | What I took from it |
|---|---|
| [Re3: Generating Longer Stories With Recursive Reprompting and Revision](https://arxiv.org/abs/2210.06774) (2022) | Plan first, then write, then revise |
| [DOC: Improving Long Story Coherence With Detailed Outline Control](https://aclanthology.org/2023.acl-long.190/) (2023) | A detailed plan keeps a story on track |
| [TinyStories: How Small Can Language Models Be and Still Speak Coherent English?](https://arxiv.org/abs/2305.07759) (2023) | Simple children's stories, and scoring stories on several separate qualities |
| [Self-Refine: Iterative Refinement with Self-Feedback](https://proceedings.neurips.cc/paper_files/paper/2023/hash/91edff07232fb1b55a505a9e9f6c0ff3-Abstract-Conference.html) (2023) | Get feedback, then fix only what the feedback points at |
| [When Can LLMs Actually Correct Their Own Mistakes?](https://doi.org/10.1162/tacl_a_00713), Kamoi et al. (2024) | AI is not always good at fixing its own work, so limit the number of fixes and keep the earlier draft in case the fix is worse |

These shaped the **design**: a planner, then a storyteller, then judges, then a reviser
with a limit on how many times it can fix a story.

## 4. Using AI as a judge

| Research | What I took from it |
|---|---|
| [G-Eval: NLG Evaluation using GPT-4 with Better Human Alignment](https://aclanthology.org/2023.emnlp-main.153/) (2023) | A clear scoring guide for each quality works better than one overall score |
| [Judging LLM-as-a-Judge with MT-Bench and Chatbot Arena](https://arxiv.org/abs/2306.05685) (2023) | AI judges tend to prefer whichever answer comes first, and longer answers |
| [Judging the Judges: A Systematic Study of Position Bias in LLM-as-a-Judge](https://aclanthology.org/2025.ijcnlp-long.18/) (2025) | How to test whether a judge is fair about order |

These shaped the **judges**: four judges, each with its own scoring guide, who must quote
the story as proof. They also shaped the **AI referee** used in testing: it reads each pair
of stories in both orders, and it is a different AI setup from the judges, so the system
is not graded by the same judges it was built to please.

I saw the length bias myself too: the AI referee preferred longer stories even when told
not to (see EXPERIMENTS.md, section 1).

---

## What came from my own judgement

Some rules were my own decisions, inspired by the reading but **not** taken from any
study. They should not be seen as proven:

- The three age groups (5 to 6, 7 to 8, 9 to 10).
- The word ranges for each age.
- The shape of each kind of story (for example: worry, then support, then feeling safe).
- Using four judges, and the pass marks for each score.
- Telling sad real-life situations as a "pretend" story for younger children and a direct
  story for older ones.
- The limit on how many times a story can be fixed, and the rule that Python, not the AI,
  decides whether a story is shown.

Many of these were then tested and changed. For example, the pass marks were adjusted
after testing them on stories with planted problems (EXPERIMENTS.md, section 3).
