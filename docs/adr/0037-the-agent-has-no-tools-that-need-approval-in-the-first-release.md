# The agent has no tools that need approval in the first release

For the first release Hermes is configured with web search and reading plus Implicity's own tools, and nothing else: no terminal, no file writes, no outside connections. With that policy nothing the agent does needs the person's approval, so ApprovalRequest stays unwired. A more capable agent would be more useful, and was deferred because approvals are a large piece of interface and safety work, and a first release that can change nothing on the person's machine is the safest one.

## Consequences

- Enabling any tool that runs, writes or sends is a later update, and brings ApprovalRequest and the approval rules in `architecture.md` with it.
- The policy lives in Hermes's configuration, set up by `make setup`.
