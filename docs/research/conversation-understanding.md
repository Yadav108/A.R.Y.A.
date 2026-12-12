# Conversation understanding: research plan and results

ARYA hears everything said in the room during a conversation, not only what is meant for it. The
first question every follow-up has to answer is *"was that said to me?"*. The second is *"what does
the user mean?"*. This document keeps the plan, the method and the measured results. Everything is
measured on real use, and the data stays on the laptop.

## Problem 1: addressee detection (done, v1)

**Data.** `python -m arya.research.addressee_data` turns `arya.log` into one example per follow-up
(speech heard without the wake word). Each example carries ARYA's previous reply, the seconds since
that reply, and the decision ARYA made.

Labels come from three sources:
- **"It was for you" clicks** (rescues): certain positives, taken from the log.
- **"That wasn't for you"** (new voice command): certain negatives, stored in `research/feedback.jsonl`.
- **Annotation** of the rest: 473 follow-ups, 379 labelled, and 94 left out as ambiguous.

The dataset and labels live in `%LOCALAPPDATA%\ARYA\research`, never in this repository.

**Metric.** Two errors with different costs:
- **False accept (FA):** side talk answered. This is the worse error, because it also pollutes
  history and learned memory.
- **False reject (FR):** a request ignored.

Model selection minimises 2·FA + FR. Evaluation is **leave-one-day-out**, so the same day's phrases
never sit in both training and test.

**Model.** Stage 1, the rules, stay as before: they are high precision (98.5 % when they decide)
and cover 38 % of follow-ups. Stage 2 is new: L2 logistic regression on

- the MiniLM sentence embedding (384 dimensions, already loaded for the knowledge index), plus
- 15 conversation features: similarity to ARYA's last reply, reply age, whether ARYA asked a real
  question, question shape, starts with a verb, you / we / I, repetition, English share.

Stage 3 means ARYA asks the local 3B model only when p is between 0.4 and 0.7.

Training uses scikit-learn. ARYA applies the model with numpy, which takes 40–80 ms on the CPU.

**Results** (379 labelled follow-ups, leave-one-day-out, 21 Nov 2026):

| pipeline | accuracy | FA (side talk answered) | FR (request ignored) | 3B-model calls |
|---|---|---|---|---|
| rules only | 75.2 % | 1.3 % | 41.6 % | 0 |
| rules + 3B model (before) | 78.9 % | 20.3 % | 21.7 % | 233 |
| rules + classifier | 83.4 % | 6.3 % | 24.0 % | 0 |
| **rules + classifier + 3B model in the band** | **86.5 %** | **11.4 %** | **14.9 %** | **71** |

**Continual learning.** Once a day, after the backup, ARYA rebuilds the dataset from the log
(including each "It was for you" and "that wasn't for you" since the last refit) and refits. It
replaces the model only if the leave-one-day-out cost isn't worse.

**Known limits.**
- The labels come from a single annotator.
- The decision band was chosen on the same cross-validation, so the numbers are slightly optimistic.
- The music-playing state isn't in the old logs, so that rule (lyrics are ignored) isn't measured here.
- 84 examples from the oldest part of the log have no timestamps, so their reply age is unknown.

## Problem 2: follow-ups that refer back (done, v1)

**Data.** I mined the history for short follow-ups that refer to an earlier turn, and found 38. The ones
ARYA got wrong fall into four patterns:
- **Complaints after an action:** "No it haven't" after "Resume playing the song".
- **Pronouns for the last thing named:** "switch to it" (a tab), "Delete it." (a photo), "Find it in the
  Windows Explorer." (a document).
- **A detail spread over turns:** "Nico's MCP phase 1 plan" … "It is in downloads."
- **Repeats:** "again", "one more time".

**Benchmark.** `python -m arya.eval --dialogues` runs `arya/eval/dialogues.yaml`: 13 dialogues (26
turns) built from these patterns, in the routing sandbox, without a reset between turns. Two of the
dialogues check that chat and questions are *not* resolved ("explain it again more simply",
"it didn't rain today").

**Method.** `arya/core/dialogue.py` keeps one record:
- **The last action:** which handler answered and the exact request. Only actions safe to repeat count
  (music, tabs, windows, opening apps, sites and files), never a delete, a move, a message or a timer.
- **The entities named:** song, tab, app, window, document and its path.

Before a turn, `resolve()` rewrites a referring sentence into the explicit request, which then goes
through the usual handlers. After the turn, `record()` notes what happened. A chat or question turn in
between clears the last action, and references expire after 10 minutes. File names are now matched
fuzzily as word sets, so "MCP phase one plan" finds `NICOS_MCP_Phase1_Plan.docx`.

**Results** (21 Nov 2026):

| | turns passed | referring turns resolved |
|---|---|---|
| before | 13/26 (50 %) | 1/11 |
| after | **26/26 (100 %)** | **11/11** |

The routing benchmark stays at 159/159, and the golden questions are untouched (none was rewritten).

**Limits.** The benchmark is hand-built from log patterns. It counts which handler answered, not whether
that was the best result, and "the second one" (picking from a list) isn't covered yet.

## Problem 3: learning only from what was said to ARYA (done, v1)

**Failure.** Learning read every saved user line. Side talk that ARYA wrongly *answered* became
evidence for memories. Between 19 and 21 Nov this produced five wrong memories, all deleted:
"spontaneous, doesn't plan ahead" (from song lyrics), "wants to explore the city", "working on a
psychology project", "prefers own work", and an out-of-date reminder.

**Method.**
- Every user line is now saved with **how it reached ARYA**, in the `message_source` table:
  `wake`, `name`, `typed`, `push-to-talk`, `phone`, `follow:rule`, `follow:answer`,
  `follow:classifier` with its p, `follow:model`, `follow:unfiltered`, or `side-talk` (marked by
  "that wasn't for you").
- `learning.said_to_arya()` drops lines that weren't clearly said to ARYA, together with ARYA's
  answer to them, before the model reads the conversation.
- **Trusted** means: wake word, the name, typed, push-to-talk, phone, a rule, a bare answer to
  ARYA's question, or the classifier at p ≥ 0.7.
- Older lines without a recorded source are judged again: the name or a rule, otherwise the
  classifier.

**Measured** (`python -m arya.research.learning_trust_eval`, 379 labelled follow-ups, classifier
probabilities leave-one-day-out):

| | learnable follow-ups | side talk among them | real requests kept |
|---|---|---|---|
| before: everything answered | 222 | 14.0 % | 86.4 % |
| after, p ≥ 0.85 | 128 | 2.3 % | 56.6 % |
| **after, p ≥ 0.7 (chosen)** | **147** | **2.0 %** | **65.2 %** |

Lines said with the wake word, typed, or sent from the phone are always learnable, so most of what
ARYA learns from is unaffected.

The learning benchmark (`--learning`) has three new cases: lyrics answered, a chat with a friend
next to a real fact, and a sure follow-up that must still be learned. Result: 17/17 cases,
0 forbidden memories, recall 100 %.

## Reinforcement learning from your reactions (v1)

**Why a bandit, not RLHF.** Fine-tuning the 3B model with PPO or DPO isn't feasible on a 4 GB GPU with
5.9 GB of RAM, and explicit feedback is rare. In 351 logged turns there were 5 "stop"s and 6
interruptions. So ARYA learns its *own decisions* with **contextual Thompson sampling**: Bayesian,
sample-efficient, and exploring safely, because every option is a reasonable behaviour.

**Decisions (arms).** These apply only to free answers by the model, never to commands or tools.
- `length`: brief / normal (today's behaviour, the prior favourite) / full. This changes both the
  instruction for this reply and how many sentences are spoken.
- `follow_up`: ask one specific question / don't end with a question.

The **context** is the mode plus the kind of message: question, explanation request, or chat.

**Reward** comes from your next move:

| your next move | effect |
|---|---|
| "stop" or talking over the answer | low |
| "tell me more" | low for length, high for the question |
| "no, I meant …" | low |
| thanks, or a new request | high |
| you answer ARYA's question | high for asking |
| silence for 10 minutes | mildly high |

Each decision is logged with its propensity (the probability it had). With a 10 % exploration
floor, fixed policies can be evaluated off-policy (SNIPS) in `python -m arya.research.bandit_report`.
Benchmarks and tests run with `ARYA_BANDITS=0`, so they neither learn nor vary.

**Checks.**
- **Actuators** (`python -m arya.research.bandit_actuators`, 8 prompts against the real model):
  - Length: brief 1.4, normal 2.4, full 3.4 sentences. "Full" first gave 2.6 until its instruction
    explicitly overrode the one-to-three rule.
  - Follow-up: "ask" ends with a question 88 % of the time, "no_ask" 12 %.
- **Learning** (`tests/test_bandit.py`): a simulated user with hidden preferences per context.
  After 400 turns the policy picks the preferred option in at least 75 of the last 100, for every
  context (10 % stay random on purpose).

**Limits.** The rewards are hand-designed (reward model v0). Next step: check them against
outcomes once a few hundred decisions are logged, then fit them.

## Learning from its own mistakes: lessons (v1)

**Gap.** Learned memories (Problem 3) say what is true about the user. Nothing recorded what ARYA got
*wrong*, so the same mistake could come back. In the history, "MCP" was misread as "Master of Computer
Programming" in a brainstorm. The user corrected it ("No, I'm speaking of model context protocol"),
and it came up again in a later conversation. Routes in `routes.yaml` marked "from-log" were added by
hand. That is the same loop, run manually.

**Method** (`arya/memory/lessons.py`). A closed loop around every outer turn, with no model calls:
1. **Journal.** One row per turn in `%LOCALAPPDATA%\ARYA\lessons.db`: what was said, what ARYA
   understood, the route, the reply and the latency.
2. **Outcome.** The next move grades the turn before it:
   - corrected / complained: rules
   - rephrased: MiniLM ≥ 0.72 within 60 s
   - not for ARYA
   - fine: anything else, or silence
   "No" to a question ARYA asked counts as an answer, never as a correction.
3. **Lessons.**
   - *Meaning:* the acronym in the previous request must be spelled by the initials of the correction
     ("MCP" ↔ model context protocol). The meaning is then given to the local model whenever the term
     comes up. "When I say X I mean Y" teaches a meaning directly.
   - *Redo:* a failed request, followed by a fix that worked, through a handler that is safe to run
     again. Next time, nearly the same words (MiniLM ≥ 0.90) with the same numbers run the fix.
4. **Gate.** A redo lesson is rejected if its trigger is ≥ 0.86 similar to a benchmark sentence
   (`routes.yaml` and `dialogues.yaml`) that must go to another route. It needs one explicit
   correction or complaint, or two silent rephrases. Only trusted turns teach (as in Problem 3).
5. **Self-retirement.** Each time a lesson is applied, the next move grades it. A lesson retires
   itself after two misfires, if it has misfired more often than it has worked.
6. **Lessons become tests.** `python -m arya.eval --lessons` replays every active lesson in the
   routing sandbox, on a copy of the database.

**Metric.** The *repeat-mistake rate* is the share of failed turns whose request is ≥ 0.90 similar
to an earlier failed one (`python -m arya.research.lessons_report`).

**Baseline** (`--history`, 1,059 graded user turns, Apr–Dec 2026, before lessons existed): 16 turns
needed fixing (1.5 %: 5 corrected, 3 complained, 8 rephrased), and 1 was a repeat mistake (6.2 %). The
same pass would have learned **MCP = model context protocol** from the first correction, before the
second misreading. This baseline is a lower bound. Old history has no routes, and the conservative
rules miss silent failures.

**Limits.**
- Redo lessons generalise only to near-identical wording; that is deliberate for v1, because
  parameters are copied.
- Outcome rules are untested against a labelled set.

**Next.** Label about 200 journal turns and measure outcome precision. Then move handlers to a skill
registry, so a lesson can target a route and not a sentence.

## Next problems (planned)

4. **Intent routing accuracy.** Extend the routing benchmark from the log's misroutes, and mine
   `python -m arya.report --candidates` weekly.
5. **ASR robustness.** Measure the name variants Whisper produces ("Enjoy", "Andrew", "GMT") and
   initial-prompt biasing for "NJ" / "ARYA", against the 22 recorded wake samples.
6. **Efficiency.** Per-turn latency budget: the addressee check now usually costs under 100 ms
   instead of a 0.1–0.8 s model call. Next: cache prompt prefixes and skip the knowledge lookup for
   chit-chat.
