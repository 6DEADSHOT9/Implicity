# Inferences are shown in About you, never asserted in conversation

The rule was that an inference about the person is never stated to them as fact, with a "Noticed" chip as the limit. That rule is now scoped to conversation: the assistant never asserts a state or a trait while answering. About you may show inferences, because the person went there to see what Implicity has concluded, and hiding them there would make the page dishonest about what is known. Each one is worded as an observation, with where it came from.

## Consequences

- Momentary states appear only while in effect, described by their effect ("answers are being kept brief today"). No history of them is kept, which the one-day expiry already requires.
- ADR 0016 is unchanged: the model still receives instructions and never labels, and inferences still live only in SQLite.
- What correcting an inference does afterwards is not yet decided.
