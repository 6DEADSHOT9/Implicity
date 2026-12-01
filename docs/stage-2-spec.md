# Implicity Stage 2 Spec: Adaptation Layer

## Goal and scope

Stage 2 makes the adaptation layer work completely in the real product, on top of the complete interface from Pre-Stage 2. Everything the engine learns by rule from behaviour is in. Anything that needs Hermes to propose, and anything about remembering or inferring things about the person, is later. Stage 2 ends with the first release (ADR 0035).

**Where Pre-Stage 2 leaves things.** The engine is a tested library used only by its demo. The backend's engine module and store are empty, there are no state, notice, settings or decision endpoints, no dimension or feature files for the real product, and no event carries a kind.

**Done means five things you can check yourself.**

- [ ] A full-loop browser test passes: behaviour, evaluation, a change shown, Undo.
- [ ] Each of the seven adaptations has example-driven tests written from its dimension file.
- [ ] A fought change is reverted in a test, and the second revert blocks it.
- [ ] About you shows its four sections with real data.
- [ ] Nothing adapts while frozen, and nothing in a locked area adapts.

**In scope.**

| Area | What works |
| --- | --- |
| Engine in the product | The engine library hosted by the backend, with its store. It evaluates 10 seconds after a session ends and at every session start |
| Seven adaptations | Long answers, reasoning, table or chart, sources panel, shortcut chips, density, and answer style |
| Kinds | The five predefined kinds. Hermes labels a conversation after its first answer and may relabel it once. Events before the first label count toward the global value only |
| Targets | Each dimension names where its value is applied: the layout spec, a component default, a look token or the prompt. The host validates the layout spec that results from the whole proposed State |
| Change notices | One subtle notice at the top of the first screen of a session, with the reason, Keep and Undo. Ignored, it counts as kept |
| Fought changes | Reverted by rule (ADR 0040) |
| Shortcut chips | For regenerate, attach, copy answer and copy code. At most three show |
| Answer style | Length, order and form learned; tone explicit only. A learned change applies from the next conversation. `set_preference` sets one said in chat, with a chip offering Undo |
| Density | The look gives the starting value; a learned or hand-set value overrides it |
| Controls | Three locks (look, layout, answer style) and freeze, in Settings |
| About you | Its own registry entry with four sections: how you like things, how answers are written, what changed and why, your data (ADRs 0031 to 0034) |

**Out of scope.**

- The project panel adaptation, which waits for projects.
- Look offers and anything else on a ProposalCard, the learned light and dark schedule, and Home learning.
- Memory, custom kinds, deleted drafts, states, traits and guest detection.
- Export and import (ADRs 0041 to 0045).

## Tickets

Eighteen tickets. The first dimension is carried end to end before the others, so that every later one is mostly data.

### The loop

| # | Ticket | Delivers | Blocked by |
| --- | --- | --- | --- |
| A1 | Engine in the backend | The engine module and its store on SQLAlchemy, the session context, both evaluation triggers, and the developer fast-learning flag that lowers the gates for development and demos, off by default | |
| A2 | State API | Reading State and notices, reporting a notice shown, Keep and Undo, settings by hand and return to automatic, locks, freeze, history | A1 |
| A3 | Dimension targets | The target field in dimension files, the appliers for each of the four targets, the host validation callback, and "Component default" in the glossary | A2 |
| A4 | Change notice in the product | The subtle notice at session start, with ignored-means-kept | A2 |
| A5 | Long answers, end to end | Its dimension and feature files, registration in PostHog, the applied component default, the notice and Undo, and the full-loop browser test | A3, A4 |

### Kinds and the other adaptations

| # | Ticket | Delivers | Blocked by |
| --- | --- | --- | --- |
| A6 | Kinds | The `label_kind` tool, the labelling rule, the kind on every event, and the header badge | A1 |
| A7 | Reasoning | Dimension, features and tests | A5 |
| A8 | Table or chart | Dimension, features and tests | A5 |
| A9 | Sources panel | Dimension, features and tests. Skipped if Pre-Stage 2 shipped without sources | A5 |
| A10 | Density | Dimension on a scale, its features, and the rule that it overrides the look's starting value | A5 |
| A11 | Shortcut chips | One on/off per eligible Command, three shown at most | A5 |
| A12 | Answer style | The prompt sentence, the three learned dimensions, tone as explicit only, and the timing rule | A5, A6 |
| A13 | Preferences said in chat | The `set_preference` tool and the chip with Undo | A12 |

### Judging, controls and About you

| # | Ticket | Delivers | Blocked by |
| --- | --- | --- | --- |
| A14 | Fought changes | The rule in the engine with its examples, and the revert notice | A5 |
| A15 | Locks and freeze | The three locks and freeze in Settings | A2 |
| A16 | Learning status | The engine call that returns none, learning, learned or explicit, and never counts | A1 |
| A17 | About you | The registry entry, the `open_about_you` Command, `GET /about-you`, the four sections, and "Your data" moved in from Settings | A2, A14, A15, A16 |
| A18 | Stage 2 acceptance | The done checks, including a check that the developer fast-learning flag is off by default | All |

**What can run in parallel.** A1 to A5 are a chain. After A5, tickets A7 to A12 and A14 can run at once.

## Open questions

Nothing is built on these until the owner settles each by interview.

- What correcting an inference does afterwards. Not needed until inferences ship.
- Adding memory items or traits by hand. A later update.
- The exact events behind each feature are fixed by the ticket that builds its dimension, as `contracts.md` already says.

## First use

Before anyone else is pointed at the repository, the owner uses the product daily for two weeks, then a few people they know do the same. The gates need days of real use, so this is the only way to see the adaptations behave as designed. Fast learning stays a developer flag and is never used to judge pacing.
