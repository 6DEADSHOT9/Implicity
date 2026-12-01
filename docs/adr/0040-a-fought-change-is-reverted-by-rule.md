# A fought change is reverted by rule

After a change is shown, the engine watches whether the person works against it. If they act against the new value in at least 70% of at least 10 occasions across at least 2 conversations, counting only evidence from after the change was shown, the engine reverts it and says why. Undo already lets a person reject a change; this rule covers the person who never presses Undo and simply keeps reversing the result by hand.

## Considered options

- **Mirror the full gate** (about 20 occasions over 2 days). Rejected: too slow. A change being fought should not stand for a week.
- **Treat a revert like an Undo and block the value for good.** Rejected for the first revert: the person made no explicit choice, and the evidence may shift.

## Consequences

- A reverted value is not blocked, but a freshness cutoff is set, so only new evidence can bring it back.
- The second revert of the same value for the same dimension and kind blocks it like an Undo (ADR 0017).
- The thresholds are a first setting, to be tuned once real use shows how often changes are fought.
