# Upgrading is a fresh clone and an import file

There is no in-place upgrade for now. A person moves to a new version by exporting their data to a file, cloning the new version, running setup, and importing the file. An upgrade command, release tags and CI are planned for after everything else in the current plan is built.

The export has two kinds, and the person chooses:

- **Everything**: conversations, attachments, settings, decisions and all learned state, and the behaviour events.
- **Learning only**: settings, decisions, looks and all learned state, and the behaviour events, without conversations or attachments.

Codex credentials, generated secrets, the PostHog key and the access passcode are never in either file; a fresh install makes its own.

## Consequences

- Export and import are built after Stage 2. Until they exist, moving to a new version means starting again.
- Events are imported into PostHog with their original timestamps through its historical route. That route expects timestamps at least 48 hours old, so the most recent two days need the normal route.
- See ADRs 0042 to 0045 for what the file does not yet do.
