# Implicity Pre-Stage 2 Spec: Complete Interface

## Goal and scope

Pre-Stage 2 makes Implicity a complete, presentable chat product that adapts nothing yet. It wires the skeletons Stage 1 built into the real app, so that Stage 2's adaptation layer has real things to adapt. It follows `architecture.md` and is written against `contracts.md`. The first release is at the end of Stage 2, not here (ADR 0035).

**Where Stage 1 left the real app.** The chat screen uses five skeletons (AppShell, ConversationNavigation, ChatHeader, Composer, MessageBody) and shows an answer as text only. The stream already carries reasoning and tool steps, and the chat drops them. The workspace is hand-written, not a layout spec, and the renderer is not used by the chat. Settings does nothing. There is no Home.

**Done means six things you can check yourself.**

- [ ] `make setup` runs to the end without stopping for a person, and `make run` starts the app.
- [ ] The first screen shows the Codex sign-in command and notices when the sign-in is complete.
- [ ] Every item in scope works in the real product, on desktop and tablet, in all six looks, in light and dark.
- [ ] Each failure state shows its message.
- [ ] A browser test walks one conversation through reasoning, a rendered component, regenerate and an attachment.
- [ ] The owner has reviewed the real app in all six looks and signed off that it is presentable.

**In scope.**

| Area | What works in the real product |
| --- | --- |
| Workspace | The shell described by a layout spec and drawn by the renderer, with today's arrangement as the baseline |
| Answers | Reasoning in a foldable section and tool steps as an activity list, both stored with the message. Components from the Render tool, replaced by plain text when one fails (ADR 0038). Tables with the chart switch |
| Message actions | Copy. Regenerate, keeping every version, with the switcher; the next message continues from the version showing. Thumbs feedback as one event, `answer_rated`. Whole-answer form rewrite through the model, saved as a new version |
| Sources | Citations and the sources panel, if spike PS2 shows Hermes returns sources |
| Attachments | Images (PNG, JPEG, WebP) and text, Markdown, CSV, JSON and code files; 10 MB each, five per message for now (ADR 0039). Stored on the local volume and sent to the model only with their message |
| Sidebar | Titles written by Hermes in the normal turn. Full-text search over titles and messages. Rename, delete and recent chats. Deleting keeps the conversation's behaviour events (ADR 0036) |
| Home | The app opens on it. A greeting with the composer, Resume (the three most recent conversations) and six fixed Quick prompts. Nothing on it is learned |
| Settings | Look (six presets), light or dark, text size, access, quota detail, and a minimal "Your data": what is collected in plain language, and one control to clear everything |
| Looks | Six presets: default, focused, notebook, and the new editorial, midnight and soft. All pass the automatic look checks in both modes |
| Agent | Web search and reading plus Implicity's own tools. No terminal, file writes or outside connections, so nothing needs approval (ADR 0037) |
| Failure states | Not signed in or sign-in expired; quota exhausted; Hermes not running; an answer failing midway, which keeps the partial answer and offers a retry. The event store being down is silent |
| Stop | After Stop, a short line says the answer is still finishing in the background, until the turn ends |
| Entry | A sign-in screen that shows the command to run. A consent screen with no switches that says what is recorded |
| Setup | `make setup` with no stops. `make run` as an alias for the production start |

**Out of scope.**

- Anything that learns or shows what was learned: the engine in the product, change notices, locks, freeze, kinds, answer style, About you. Those are Stage 2.
- The project panel, "Remembered" and "Noticed" chips, ApprovalRequest, ProposalCard, Nudge, MediaPlayer and the widgets beyond Resume and Quick prompts. Each waits for its feature.
- Export and import, rewriting one block of an answer, signing in from inside the app, upgrades and CI, a license, a privacy page, a feedback entry, a hosted demo. Recorded for later.

## Spikes

Each is limited to half a day and ends with a written finding in `docs/spikes/findings/`.

| Spike | Question | If it fails |
| --- | --- | --- |
| PS1 | Can setup create the PostHog account and personal API key with no person, through PostHog's admin shell inside its container? | Setup keeps its one stop for the PostHog key, and the done check is amended |
| PS2 | What does Hermes return in its stream for a web-search turn, and is it enough for citations and a sources list? | Sources, citations and the sources-panel adaptation move to an update |
| PS3 | How are all behaviour events cleared on a self-hosted PostHog: deleting the person with their events, or recreating the project? | "Clear everything" is held back until a way is found |
| PS4 | Does stopping a turn still leave Hermes running on the current Hermes version? | Nothing changes; the honest Stop line stays |

## Tickets

Twenty-two tickets after the spikes. Each becomes one issue with its blocking links.

### Workspace and answers

| # | Ticket | Delivers | Blocked by |
| --- | --- | --- | --- |
| P1 | Workspace on a layout spec | A baseline layout spec for today's arrangement, drawn by the renderer in the real app. Fallback to the baseline when a spec fails | |
| P2 | Reasoning and tool steps | Both shown in answers and stored with the message, so a reopened conversation looks as it did live | P1 |
| P3 | Rendered components in chat | Render tool output displayed inside the answer, with the plain-text fallback | P1 |
| P4 | Tables and charts | The chart switch on tables in answers, with its event | P1 |
| P5 | Message actions | Copy, regenerate with versions and the switcher, thumbs feedback with the `answer_rated` schema | P1 |
| P6 | Whole-answer form rewrite | The form switcher asks the model and saves the result as a new version | P5 |
| P7 | Sources and citations | Citations in answers and the sources panel | P1, PS2 |
| P8 | Attachments | Upload, limits, local storage, sending with the message, and capture that records type only | P1 |

### Sidebar, Home and Settings

| # | Ticket | Delivers | Blocked by |
| --- | --- | --- | --- |
| P9 | Conversation titles | Written by Hermes inside the normal turn | |
| P10 | Search | SQLite full-text search over titles and messages, behind the Search skeleton | P9 |
| P11 | Rename and delete | In the sidebar. Delete removes content and keeps behaviour events | P1 |
| P12 | Home | The page, the greeting with the composer, Resume, six Quick prompts; the app opens on it | P1, P9 |
| P13 | Three new looks | Editorial, midnight and soft, passing every look check in both modes | |
| P14 | Settings | A working Settings button; look, mode, text size, access and quota detail | P1, P13 |
| P15 | Your data, minimal | What is collected, in plain language, and "Clear everything" | P14, PS3 |

### Agent, states and entry

| # | Ticket | Delivers | Blocked by |
| --- | --- | --- | --- |
| P16 | Agent tool policy | Hermes configured with web search and reading plus Implicity's tools only | |
| P17 | Failure states and honest Stop | The four messages, the retry on a failed answer, and the line after Stop | P1, PS4 |
| P18 | Sign-in screen | Shows the command, checks again, and continues when signed in | |
| P19 | Consent screen | No switches; says what is recorded and where it goes | |
| P20 | Unattended setup and `make run` | `make setup` with no stops, per PS1. `make run` as the production start | PS1, P18 |

### Finish

| # | Ticket | Delivers | Blocked by |
| --- | --- | --- | --- |
| P21 | Tablet and polish | Every screen checked on tablet and in all six looks, both modes; rough edges fixed | P2 to P15, P17 to P19 |
| P22 | Acceptance and sign-off | The done checks run from a fresh clone, the browser test, and the owner's sign-off | All |

**What can run in parallel.** P1 comes first for anything that touches the chat screen. P9, P13, P16, P18 and P19 need nothing and can start at once.

## Recorded for later

These were decided or raised while planning this stage and are not built in it.

- **Rewriting one block of an answer** as a table or list. Wanted; the whole answer is rewritten until then.
- **Signing in to Codex from inside the app.** The command is shown and run in a terminal for now.
- **Removing the five-attachment limit** (ADR 0039).
- **Other ways to handle a failed rendered component** (ADR 0038).
- **Upgrades and CI**, a license, a public privacy page, a feedback entry, a hosted demo, and an API-key path for people without a Codex subscription.

## Working standards

The Stage 1 standards apply unchanged: one branch and one pull request per ticket, tests with every ticket, review against the ticket and the contracts, and the glossary's terms used exactly. Skeletons stay token-only and work on desktop and tablet. No new event, Command or component is added outside the contracts: `answer_rated` gets its schema in P5.
