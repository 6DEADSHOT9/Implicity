# An imported conversation continues by replaying its history

## Context

Implicity stores every message, but the assistant's working memory of a conversation lives in a Hermes session. A fresh install has a fresh Hermes with no sessions, so after an import the conversations exist in Implicity and are unknown to Hermes.

## Decision

Imported conversations are fully readable at once: messages, reasoning, tool steps, attachments and rendered components are shown from Implicity's own store, with no call to Hermes.

When the person sends a new message in an imported conversation, the backend starts a new Hermes session for it and supplies the stored messages as context before the new message. From then on that conversation behaves like any other.

## Consequences

- The first new message in an imported conversation costs more quota than usual, in proportion to the conversation's length. Later messages cost the normal amount.
- A very long conversation may not fit as context. It is then supplied from its most recent messages backward until it fits, and the person is told that the earliest part was left out.
- What Hermes held internally in the old session and Implicity never stored is not recovered. The assistant knows what was said, not how it worked it out.
- Reading old conversations never touches Hermes or the quota.

## Planned

A later update will convert imported conversations into native Hermes sessions, so that Hermes treats them as conversations it already had, on any install. That removes the extra cost of the first message and the limit on length. It depends on Hermes offering a way to create a session from an existing transcript, which has not been investigated yet.
