# Deleting a conversation keeps its behaviour events

Deleting a conversation removes its content: messages, attachments, stored reasoning and specs. Its behaviour events stay in PostHog. The earlier rule was that deleting any item also removed its matching events. That was reversed because the events hold no content, and they are the evidence everything learned rests on: deleting chats would otherwise quietly unlearn the person. PostHog also has no supported way to delete events selectively.

## Consequences

- Events may refer to conversations that no longer exist. Nothing reads a conversation through an event, so this is harmless.
- "Clear everything" is the way to remove behaviour events. It clears all of them at once.
- A temporary chat is unaffected: it sends no events to begin with.
