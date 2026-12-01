# Implicity Contracts

Nov 24, 2026

## Glossary

These are the exact shapes the build is written against. They turn the decisions in `architecture.md` into something precise. Each term has one meaning, used the same way in every document, ticket and file. The glossary lives in `CONTEXT.md` at the repository root, which coding agents read first.

## Repository and generated contracts

A new repository holds five top-level folders, and the `contracts` folder is the single source for every shared shape.

| Folder | Contents |
| --- | --- |
| `web` | The React app: shell, component registry, gallery, capture wrapper |
| `api` | The Python backend: FastAPI, SQLAlchemy with Alembic, the agent, memory and app modules, the MCP server |
| `engine` | The liftable adaptive engine: a Python library, a small React package, and a demo app with no chat |
| `contracts` | JSON Schemas, dimension files, feature definitions, look files |
| `docs` | Design documents, ADRs, spike briefs and findings |

**Generation.**

- JSON Schema in `contracts/schemas` is the source for events, proposals, decisions, specs and API payloads.
- TypeScript types and Pydantic models are generated from it at build time. Neither side hand-writes a shared shape.
- Component schemas are the one exception. Each is written in Zod beside its component and exported to `contracts/generated/components` as JSON Schema, for the backend and for Hermes's catalogue.
- A build fails if generated files are out of date.

**Tooling.** pnpm for JavaScript, uv for Python, one Docker Compose file with a development profile (mounted source, hot reload) and a production profile (built images).

**Versions.** Three version numbers exist and each is carried where it matters: the contracts version on every event, the registry version on every spec, and the dimension version on every decision.

## Events

Every event has the same shared fields and one of three shapes: an action, a turn summary or a session summary.

**Rules.**

- Names follow `object_action`, lowercase with underscores.
- No event ever contains message text, file names, or which keys were pressed.
- Lengths and durations are sent as buckets or statistics, not raw values that could identify content.
- A temporary chat sends no events at all.
- Components never call PostHog. They call the capture wrapper, which validates against the schema and adds the shared fields.
- **How a skeleton emits.** The registry provides a capture context. A skeleton calls `useCapture().emit(name, fields)`, typed so it accepts only events from the closed vocabulary that the skeleton declares in `events.ts`. The default context does nothing; tests use a provider that records what was emitted; the capture wrapper (T18) supplies the real provider. User actions are separate: a control calls a prop callback such as `onAction`, and the app decides what happens.
- **When a component counts as seen.** One shared registry helper, `useSeen()`, measures it for every skeleton: a component is on screen while at least half of it is visible, or, for a component taller than the area it scrolls in, while it covers at least half of that area (an IntersectionObserver whose root is the nearest scrolling container, such as the chat's message list, or the browser window when nothing else scrolls), so an open long answer can be seen, and `component_seen` is emitted once per mount after it has stayed on screen for 3 seconds, carrying the seconds it was actually visible; if it leaves the screen first, the timer resets. A component that is never on screen, such as a hidden toast, is never seen. The half-visible ratio and the 3 seconds are named constants that the capture wrapper (T18) may tune. Skeletons never measure seen time themselves. On screen means the IntersectionObserver reports at least half visible and the browser's `element.checkVisibility({ opacityProperty: true, visibilityProperty: true })` is true, checked when visibility reports arrive and again when the timer fires; `useSeen()` does not watch DOM changes or compute clipping itself. Two limits are accepted: a component hidden and shown again within the same 3 seconds may still count, and `clip-path` is ignored.
- **A choice is recorded when it shows, not when it is asked for.** A control calls its prop callback (such as `onFormChange` or `onOpenChange`) and the app decides. A controlled skeleton emits the event for a choice (`representation_switched`, a panel opening or closing, a tab changing) when its displayed value actually changes, for example when its `form` prop moves from `table` to `chart`, never on the click itself. A refused or unchanged choice records nothing.

**Shared fields.**

| Field | Meaning |
| --- | --- |
| `event_id` | Unique id, for deduplication: a UUID minted in the browser |
| `name` | The event name |
| `timestamp` | When it happened, from the browser: UTC, RFC 3339, to the millisecond |
| `contracts_version` | Version of the contracts it was built against: an integer |
| `session_id` | The session it belongs to: a UUID minted by the app. The browser keeps the current session's id and sends it with every message, so stored messages carry the same id as the events of that session. A message also carries its `conversation_id`, which is what loads a conversation; the two are never the same field |
| `conversation_id` | The conversation, when there is one: a UUID minted by the app |
| `kind` | The kind of chat, when known: a predefined kind name or the opaque id of an accepted custom kind, never its label |
| `component`, `slot` | The registry component and slot it concerns, when relevant |
| `layout_version`, `registry_version` | The workspace the person was looking at: integers, on every event, since the browser has both before it sends anything |
| `device_class`, `input_type` | `desktop` or `tablet`, from the viewport, at a breakpoint T18 documents. `mouse`, `touch`, `pen` or `none`: `mouse` includes trackpads, which browsers cannot tell apart. It starts from the pointer media query (fine gives `mouse`, coarse `touch`, none `none`), then follows the last Pointer Events type, and an unknown type maps to `mouse`. Always present |

A field that does not apply to an event is left out, never sent as null. A suspected guest is not marked on events: the mark is kept in SQLite with the module that owns it. The sessions actually excluded are those currently set aside plus those the owner has excluded; the owning module supplies that set to the host, which passes it to the event source for both feature counts and session summaries (ADR 0016, ADR 0020).

**Actions, sent as they happen.**

| Event | Sent when | Extra fields |
| --- | --- | --- |
| `session_started`, `session_ended` | A session begins, or ends on close or idle. A session continues across a reload. The page cannot tell a reload from a close when it unloads, so `session_ended` is not sent then: the next load, or another open tab, that finds the session idle past the timeout sends one `session_ended`, timestamped at the session's last activity. After a real close it can therefore arrive late, or never if the app is not opened again, and anything that acts when a session ends allows for that | Mode, text scale, local hour bucket (both carry the bucket of the session's start) |
| `conversation_started`, `conversation_ended` | A conversation opens or is left | |
| `message_sent` | The person sends a message | Length bucket, attachment count, the Command if a shortcut sent it |
| `answer_shown` | An answer finishes rendering | Length bucket, has code, has table, has reasoning |
| `component_shown` | A component renders | Its default state, such as folded or open |
| `component_seen` | It stays on screen for a few seconds | Its default state, seconds visible. `slot` is required whenever the occasion is slot-scoped |
| `section_expanded`, `section_collapsed` | A foldable section is toggled | None. `component` and `slot` are required and identify the section |
| `representation_switched` | An answer or data result is switched between forms | Dimension (`data_form` or `answer_form`), from, to: values of that dimension |
| `panel_opened`, `panel_closed`, `panel_docked`, `panel_undocked` | A panel changes | None. `component` is required and identifies the panel. WidgetPicker counts as a panel for opening and closing |
| `answer_copied`, `code_copied` | Content is copied | Share copied: `some`, `most` or `all` |
| `answer_regenerated`, `generation_stopped`, `message_edited` | The person redoes, stops or edits | Seconds since the answer began |
| `shortcut_used` | A shortcut chip or key is used | The Command, never the key pressed |
| `search_used` | Search is opened and used | |
| `attachment_added` | A file or photo is attached | Type: `image`, `document`, `audio`, `video` or `other`. Never the file name |
| `draft_deleted` | A draft of meaningful length is cleared before sending | Length bucket only. The text goes to the backend, never to PostHog |
| `setting_changed` | The person sets something by hand | Dimension, value, and the Command for `shortcut_chips`. A WidgetPicker switch records dimension `home_widgets`, value `on` or `off`, and the widget's component id, when the person moved that widget's Switch, the parent accepted the change (`onWidgetChange` returned or resolved to true), and the widget then shows the requested value, however long the parent takes to show it. A Switch the parent refuses records nothing (ADR 0025), and neither does an accepted change that is never shown, or a change the app makes without the Switch being moved |
| `change_shown`, `change_kept`, `change_undone` | An admitted change is displayed, kept or undone. Only once the arbiter has created a decision | Decision id |
| `proposal_shown`, `proposal_kept`, `proposal_dismissed` | A proposal is shown on a ProposalCard and answered, before any decision exists | Proposal id, proposal type copied from the stored proposal |
| `widget_seen`, `widget_used`, `widget_pinned`, `widget_dismissed` | Home widgets (Stage 4; schema added in Stage 4) | Widget id |
| `media_played`, `media_paused`, `media_seeked`, `media_replayed` | Media playback (Stage 4; schema added in Stage 4) | Position bucket |

**Vocabularies.** Every value an event carries is a closed enum, a typed measurement or an id minted by trusted code, so no field can hold content (ADR 0020).

**Action measurements (T18).** The capture wrapper uses `contracts/actions.json` for the length buckets (messages and drafts: medium at 80 and long at 400 characters; answers: medium at 600 and long at 2,500) and considers a deleted draft meaningful at 40 UTF-16 code units. This is below the 80-unit `medium` boundary, so `draft_deleted` can carry `short` or `medium`; the lower threshold still excludes accidental taps and whitespace-sized drafts. Copy share counts UTF-16 code units in the copied text divided by UTF-16 code units in the full copyable text, using the same text for both counts. A full copy, including a formatted answer, is `all`; under half is `some`, and half or more but less than all is `most`. A zero-length source maps to `all` because a copy action cannot meaningfully copy a fraction of an empty source. Durations are rounded to the nearest 0.1 second. Attachments map by MIME type: `image/*`, `audio/*` and `video/*` map directly; `application/*` and `text/*` map to `document`; all other or empty types map to `other`. File names are never used. `component_seen` uses the ADR 0025 threshold of at least 50% visibility for 3 seconds. Viewports below 1,024 CSS pixels are `tablet`; wider viewports are `desktop`. This matches the gallery's `lg` layout breakpoint of 64rem at its 16px root size. A session becomes idle after 30 minutes without user input, long enough for ordinary breaks while ending abandoned sessions before a later return. Idle is judged from the stored time of the last input against the clock, not only by a timer, so a machine that slept or a frozen tab still ends the session; the first event after idle is stamped with a new session, after its one `session_started`. The wrapper keeps the tab's current session id in `sessionStorage`, so a reload keeps it, and each session's start fields, last input and last event in its own `localStorage` record, written only by the tab that owns the session, so a closed tab's session can still be ended. A tab that inherits a live tab's id, such as a duplicated tab, gets its own. A late `session_ended` is claimed under a Web Lock for that session where the browser has Web Locks. After validation and just before dispatch, the wrapper writes a separate end marker that activity writes cannot overwrite. A session in shared storage needs a durable marker. If that write fails, the end remains available for a later claim. Sessions held entirely in memory can also end there. Without Web Locks a page ends only its own tab's sessions, including a pending retry from before rotation. The event's `timestamp` is the authoritative time of the end, set to the later of the session's last input and its last accepted event. The SDK receives that same time. The collector can adjust the event store's own timestamp for clock skew.

**Summary measurements (T19).** The browser computes `turn_summary` and `session_summary` from `contracts/signals.json` and sends them through the capture wrapper, so a temporary chat sends neither and measures nothing: no summary listener runs and no summary state is written, even where the chat still needs a session id or keeps the normal session open (ADR 0014, ADR 0020). All durations are in seconds: key gaps to the millisecond (3 decimals), every other duration to 0.1 second as in T18. A statistic with no sample is null and a count with nothing observed is 0, per the wire rule above.

- **Keystroke.** An `input` event in the Composer's text field (marked `data-signal="typing"`) whose `inputType` is `insertText`, `insertLineBreak` or `insertParagraph` (a typed character) or `deleteContent`, `deleteWord`, `deleteSoftLine` or `deleteHardLine`, backward or forward (a deletion). Paste, cut, drop, undo and IME composition updates are not keystrokes. Only the event's time and whether it typed or deleted are read; `key`, `code`, `data` and the field's value are never read, stored or sent. A message's keystrokes are the ones typed since the previous message was sent, including deleted drafts.
- **Typing.** A gap is the time between two consecutive keystrokes of one message. A gap of 2 seconds or more is a pause (`pause_count`) and is left out of the rhythm; the rest are the gap sample. `mean_key_gap` and `key_gap_spread` (population standard deviation) are over the gap sample, null with none. A burst is a run of at least 3 keystrokes with no pause between them, counted once when it reaches 3 (`burst_count`). `composing_time` is the first keystroke to the last, each gap capped at 60 seconds so a draft left open does not inflate it: null with no keystroke, 0 with one. `backspace_rate` is deletions divided by keystrokes, 0 to 1, rounded to 3 decimals, null with no keystroke.
- **Reading.** Reading starts when `answer_shown` is seen and ends at the turn's end. The answer is the last `answer-content` element on the page at that moment; if there is none, the answer is unobserved. It is clipped by the window and by the client area (inside the border and any scrollbar) of every ancestor that scrolls or clips (a plain `inline` or `display: contents` box has no client area and clips nothing; `inline-block`, `inline-flex` and the like do), and counts as on screen while the page is visible and at least half of it shows, or, if it is taller than its nearest scroll container, while it covers at least half of that container's area (the ADR 0025 threshold, as `useSeen` applies it). Progress and time both count only while the page is visible. It is measured when the answer is shown, on every scroll of a container that holds it, on window resize and on page visibility changes, and when the answer or its container changes size. `time_on_answer` is the seconds it was on screen: 0 if it was in the page but never on screen, null only if it was unobserved. `furthest_point` is the largest share of the answer's height that reached the bottom of what was visible, 0 to 1, rounded to 0.01; it is 0 with no answer or when none of it was ever visible. `scroll_backs` counts upward scrolls of the answer's own scroll container (the window if none) of at least 80 CSS pixels with no downward move between; the position when the answer was shown is the baseline, a run counts once, and each turn starts afresh. `time_before_next_action` is the seconds from the answer being shown to the next action, whether or not the answer was observed; it is null with no answer, or with no action before the turn ended.
- **Pointer.** `distance_travelled` sums mouse and pen movement in CSS pixels, rounded to a whole pixel; touch moves are scrolls and drags and are ignored. A hesitation is a mouse or pen press on a control after the pointer has stayed within 4 CSS pixels of where it stopped, on that control, for at least 1 second; any larger move, any press, and a move onto another control restart the rest, and a control and its children share one clock. A miss on a small target is a press on something that is not a control, outside the box of an enabled, visible control smaller than 24 CSS pixels in either direction (the WCAG 2.2 minimum target size) and within 8 CSS pixels of it. A press inside the box, or near a control that is disabled (natively, including inside a disabled `fieldset`, or by `aria-disabled`) or inert, is not a miss. Controls are buttons, links, inputs, selects, summaries and the ARIA widget roles.
- **Action.** A press (`pointerdown`), any key press (`keydown`, never which key) or a message sent. Scrolling and moving the pointer are not actions.
- **Turn.** A turn summary is sent when the turn ends: at the first action after its answer has finished rendering (`answer_shown`), or, if no answer finished (it was stopped or failed; the chat leaves a stopped partial answer on screen but does not send `answer_shown` for it), at the next message sent, or with the session's end if neither came; such a turn's reading statistics are all null or 0 as for an unobserved answer. Typing is the message's own; reading and pointer cover the window from the previous turn's end to this one's, so the same movement is never counted in two turns. A turn needs a message sent, and a regenerated answer belongs to that message's turn: it starts no turn of its own and sends no summary of its own. If it replaces an answer the person has not yet acted on, reading carries on with whichever answer is on screen; if the person's press (including the press on Regenerate) already ended the turn, that summary stands and is not repeated. A turn without an answer ends at the next message, so the pointer movement while writing that next message is counted in it. A turn is measured whether or not its `message_sent` was accepted by the wrapper, so an unknown Kind never removes one.
- **Session.** A session summary is sent with its `session_ended`, after the unfinished turn's summary, only by the page that claims the end, so it goes out once however late the end is found; the numbers behind it live in the session's record, so a closed tab's summary is still sent. `duration` is the seconds from the session's start to its end time; `active_time` adds, for each input the session's activity listener hears, the time since the previous input up to 30 seconds, and is null if there was no input. `turns` counts messages sent. `kinds` lists each kind of chat a message was sent in, once; a Kind the sending page or the page that claims the end does not know is left out and the summary is still sent. The typing statistics pool the messages that were sent: a message's typing joins the session's when it is sent, so keystrokes of different messages never share a gap and a draft that was never sent is not counted. A session begun before summaries existed is measured from the first use after the upgrade, so its later turns are summarised, but it ends with `session_ended` and no `session_summary`, because its start time and weekday are unknown: a one-time gap at the upgrade. The turn it was in at the end is still sent.
- **What can be lost.** Whatever the page still holds when a session ends, when the first input after idle starts a new session, or when the page is hidden, is written into the session's record first: the time on screen up to the end time, and the pointer distance. A crash or kill writes nothing, so the pointer distance and on-screen time since the last successful checkpoint (a scroll, resize, visibility change, keystroke, action or page hide) are lost. A persisted turn is still sent by any page that later claims the session's end; it goes unsent only if no page ever can.

**Command ownership (T18).** The wrapper accepts a built-in Command only from its owner. When an event names a `component`, the Command must be one that entry declares, except `ShortcutChips`, which may carry any declared built-in (a shortcut chip carries a declared built-in Command or an app-minted workflow Command). A skeleton that emits without naming a component passes its own registry id to `useCapture(producer)`, and its Command must be one it declares. App code that names neither may send any declared built-in, since `message_sent`, `shortcut_used` and `setting_changed` for `shortcut_chips` all carry a chip's Command. An app-minted workflow Command is accepted in each case once the app confirms the id.

| Field | Values |
| --- | --- |
| Mode | `light` or `dark`: the variant of the look actually displayed |
| Text scale | The look's `text_size` step displayed, 1 to 5 |
| Local hour bucket | `night` [0, 6), `morning` [6, 12), `afternoon` [12, 18), `evening` [18, 24), in local time, taken when the session began, for `session_started`, `session_ended` and `session_summary`. Weekday or weekend is taken at the same moment |
| Length bucket | `short`, `medium` or `long`, for messages, answers and drafts alike. The character cut-offs are a data file in `contracts`, starting at 80 and 400 for messages and drafts, 600 and 2,500 for answers |
| Share copied | `some` (under half), `most` (half or more, not all), `all` |
| Attachment type | `image`, `document`, `audio`, `video`, `other`, from the file's media type in the browser |
| Component, slot, default state, built-in Command | Fixed, reviewed ids declared by the registry. The schema checks the form of the identifier; the capture wrapper rejects any value the registry does not declare. A slot named in a message spec from Hermes is checked against the registry, never taken on trust |
| Workflow Command, custom kind, proposal id, decision id, attachment id, memory item id | Opaque ids minted by the app, never derived from a label, a title or content |
| Command key | Always `command`, on `message_sent`, `shortcut_used` and `setting_changed`. Never the key binding |
| Measurements | Units, thresholds and formulas belong to the capture tickets (T18 for actions, T19 for summaries). The wire rule is below |

**Measurements on the wire.** The contracts publish each statistic's key and type; the capture tickets own what it means.

- The typing, reading and pointer groups are always present on `turn_summary`, and the session's typing statistics always on `session_summary`.
- Counts are whole numbers, 0 or more, and never null.
- Durations, rates and means are numbers, and null when no sample exists: one keystroke gives no gap between keys, a turn with no next action has no wait before it. A count with nothing observed, such as no hesitations, is 0. A measured 0 is a real value. The contracts' table also covers statistics that are neither counts nor durations, such as gap spread, furthest point reached and pointer distance.
- `seconds_since_answer` is null when the message is edited before an answer began.
- The kinds of chat in a session summary are a list of distinct kind ids; an unknown kind is left out.

**Turn summary.** `turn_summary` is sent once per turn and covers the message being written and the answer being read. A turn ends at the person's first action after its answer has finished: any key press, pointer press or the next message. A turn whose answer never finishes, because it was stopped, failed or the session ended first, is summarised at the next message or at session end, with its reading statistics null. Each message has one summary: a regenerated answer belongs to the same turn, its reading covers whichever answer was on screen, and regenerating never sends a second summary.

| Group | Statistics |
| --- | --- |
| Typing | Composing time, mean and spread of gaps between keys, burst count, pause count, backspace rate |
| Reading | Time on the answer, furthest point reached, scroll-backs, time before the next action |
| Pointer | Distance travelled, hesitations before a click, misses on small targets |

**Session summary.** `session_summary` is sent when the session ends or goes idle: duration, active time, turns, kinds of chat used, local hour bucket, weekday or weekend, and the session's typing statistics. A session that began before turn and session summaries existed has no recorded start time or weekday, so it ends with `session_ended` and no `session_summary`; its later turns are still summarised. This is a one-time gap at the upgrade.

## Features and dimensions

Features and dimensions are data files in `contracts`, so adding one needs no engine code.

**A feature** is a pair of daily counts per kind of chat. The setup command registers each one in PostHog as a saved query.

**The setup command** takes a fresh clone to a running system and is safe to re-run: each step reports what it did or skipped. It stops below 16 GB of memory, creates `.env` from `.env.example` without overwriting values, fills `TZ` with the machine's IANA time zone (for example `Asia/Kolkata`) if it is empty, brings up the Compose stack, runs the migrations, and then needs two things only the person can do, each a one-time stop with exact instructions that resumes on the next run:
- **PostHog.** The person creates their own account in the local PostHog and a personal API key with the scopes setup names, and gives setup the key, which goes in `.env` and is never printed. With it, setup finds or creates the project and its project key, then calls the PostHog event source implementation's `register_features()`, which creates or updates each feature's saved query and leaves matching ones unchanged. Setup never creates PostHog users or writes to PostHog's database.
- **Feature registration lives in the event source implementation** (rule 6: PostHog is named only there and in the capture wrapper). `register_features()` loads feature definitions with the engine's feature loader, so there is one reading of them, and builds each saved query from one HogQL query shape that the event source's runtime reads reuse, with room for the date window and excluded sessions. Setup only calls it and reports the result; a failed write stops setup with an error.
- **Codex.** The person signs in inside the Hermes container (`hermes auth add openai-codex`). Setup only checks the sign-in and never handles the credential.

```yaml
# contracts/features/long_answer_expanded.yaml
id: long_answer_expanded
happened:        # the person did it
  event: section_expanded
  where: { component: MessageBody, slot: long_answer }
could_have:      # the chance was there and seen
  event: component_seen
  where: { component: MessageBody, slot: long_answer, default_state: folded }
group_by: [day, kind]
```

A dimension's occasions come from one feature that only counts chances, with no `happened`:

```yaml
# contracts/features/long_answer_seen.yaml
id: long_answer_seen
could_have:
  event: component_seen
  where: { component: MessageBody, slot: long_answer }
group_by: [day, kind]
```

**A dimension** names one thing the engine can adapt.

```yaml
# contracts/dimensions/long_answers.yaml
id: long_answers
version: 1
area: layout              # layout | look | answer_style | home | workflow
values: [folded, open]
default: folded
scope: kind               # kind, with a global fallback
change_policy: automatic  # automatic | proposed
occasion: long_answer_seen # the feature whose could_have counts occasions: a long answer seen, folded or open
evidence:
  open:   { for: long_answer_expanded,  against: long_answer_collapsed }
  folded: { for: long_answer_collapsed, against: long_answer_expanded }
gate:
  occasions: 20           # unweighted
  conversations: 3
  days: 2
  lead: { for: 0.70, against: 0.10 }   # on weighted counts
window_days: 60
half_life_days: 14
```

A dimension on a scale adds `scale: true`, which makes the engine move one value at a time and require fresh evidence after each step.

**The first dimensions.**

| Dimension | Values | An occasion is | Evidence toward a value |
| --- | --- | --- | --- |
| `reasoning` | folded, expanded | An answer with reasoning, seen | Expanding or collapsing the reasoning |
| `long_answers` | folded, open | A long answer, seen: an answer in the `long` length bucket, whose MessageBody `long_answer` slot was seen. Events report what is displayed (ADR 0025), so a live answer seen open counts as open | Expanding or collapsing it |
| `data_form` | table, chart | A data result, seen | Switching form, and time spent on each |
| `sources_panel` | closed, docked | An answer with sources, seen | Opening or closing the sources panel |
| `project_panel` | closed, docked | A conversation inside a project | Opening or closing the project panel |
| `shortcut_chips` | One on/off per Command | The Command being performed by any route | The same Command performed often enough to pass the gate |
| `density` | compact, comfortable, spacious (scale) | A session | Long scrolling through lists and tables, against misses on small targets |
| `answer_length` | short, medium, long | An answer, seen | Stopping early or leaving before the end, against reading to the end and expanding what is folded. Never from the text of a message |
| `answer_order` | answer first, explanation first | An answer with both parts | Skipping the introduction to reach the result |
| `answer_form` | prose, list, table | An answer that could take more than one form | Switching form or asking for another |
| `answer_tone` | normal, warm, terse | An answer | Set from what the person says, since behaviour gives weak evidence for tone |

The exact events behind each feature are fixed when its ticket is written. `answer_tone` starts at normal and is explicit-only: it changes only when the person states a preference or sets it by hand, and is never inferred from behaviour.

## Engine and event source interfaces

The engine is a Python library with no web server. The host app calls it in-process and supplies an event source, a store and a clock.

**Event source.** The only thing the engine needs from outside.

```python
class EventSource(Protocol):
    def daily_counts(
        self, feature: str, start: date, end: date,
        exclude_sessions: Sequence[str] = (),
    ) -> list[DailyCount]: ...
    # DailyCount: day, kind, happened, could_have, conversation_ids (distinct, with at least one occasion that day)
    # An occasion-only feature (no happened selector) reports happened = 0.

    def session_summaries(
        self, start: date, end: date,
        exclude_sessions: Sequence[str] = (),
    ) -> list[SessionSummary]: ...
    # used for baselines and guest detection
```

Three implementations exist: PostHog through saved endpoints, PostHog through the query API as a fallback, and a fake that returns canned numbers for tests.

- **The window.** `start` and `end` are the person's local days, and both are included: a row counts when `start <= day <= end`, as the fake defines it. An implementation whose query takes an exclusive bound passes the day after `end`.
- **Whose day.** A day is the person's local day in the time zone `TZ` names (ADR 0028). The PostHog event source takes that zone when it is constructed, as the fake does, and buckets each event with `toDate(timestamp, '<zone>')`.
- **Session summaries** are read through a saved endpoint too. `register_features()` registers a `session_summaries` endpoint beside the features, with the same start, end and excluded-sessions variables, and reuses its query for runtime reads.
- **When PostHog is down.** A connection failure, timeout or 5xx response raises `EventSourceUnavailable`, defined in the engine beside `EventSource`. The host catches it and skips that evaluation, so learning pauses and chat carries on. A 4xx response means the setup or the key is wrong and raises a plain error carrying PostHog's response.

**Engine.** The Stage 1 interface:

```python
class Engine:
    def __init__(self, dimensions, source: EventSource, store: Store, clock: Clock): ...

    def evaluate(self, session: SessionContext) -> list[Proposal]:
        """Recompute beliefs and return proposals from the rules."""
    def submit(self, proposal: Proposal, session: SessionContext) -> Verdict:
        """Arbiter: admit, defer or reject, with a reason."""
    # SessionContext: session_id, at_boundary. Only the host knows where a session is.

    def state(self, kind: str | None = None) -> State: ...
    def pending_notices(self) -> list[Decision]: ...
    def acknowledge(self, decision_id: str) -> None: ...
    def keep(self, decision_id: str) -> Verdict: ...
    def undo(self, decision_id: str) -> Verdict: ...
    def set_explicit(self, dimension: str, value, kind: str | None = None) -> Verdict: ...
    def return_to_automatic(self, dimension: str, kind: str | None = None) -> Verdict: ...
    def set_lock(self, area: str, locked: bool) -> None: ...
    def freeze(self, frozen: bool) -> None: ...
```

Later stages add session exclusion, offers on ProposalCards with Dismiss, custom kinds and host validation of layouts; see "Later stages" below.

**The arbiter's checks.**

1. The value is one of the dimension's values. For an automatic change, it is also not a value the person undid, it is adjacent to the current value on a scale, and the proposal's `change_policy` matches the dimension's. The person may always set an undone value back by hand (ADR 0017).
2. Nothing is frozen, and the area is not locked.
3. The dimension is not explicit, and the change was not undone before.
4. The gate is met for the judged value: the value with the winning lead (rule 5). On a scale the value applied is the adjacent step toward it, and that step needs no gate of its own.
5. The pace budget has room, and it is a session boundary.

Every change goes through the arbiter. In Stage 1 there are two paths:

| Path | Comes from | Checks |
| --- | --- | --- |
| Automatic rule decision | `evaluate`, then `submit` | 1, 2, 3, 4, 5 |
| The person's control | `set_explicit`, `return_to_automatic`, `undo` | 1, 2 |

On the automatic path a missing session boundary defers before any other check runs. Otherwise the first failing check gives the verdict.

**Store.** The host supplies the store. Each transition is written by one atomic operation, all or nothing: the value, its decision, the pace reservation and the freshness cutoff. The write is conditional: it fails, and the arbiter defers, if anything the arbiter checked changed since it read it (the value, the pace slot, a lock, freeze, or an explicit setting), so a check can never be bypassed by a change in between and two admissions can never take the same slot (ADR 0022). Tests use an in-memory store.

## Engine rules

These rules fix what the Stage 1 engine does in every case the prose above leaves open. Each has a worked example; the engine's tests mirror them (ADR 0022). "Day" always means the person's local day, from the host's time zone-aware clock.

**Counting evidence.**

1. **Conversations.** Each `DailyCount` carries the `conversation_ids` that had at least one occasion that day. The gate's occasions, conversations and days all come from the occasion feature's rows; the evidence features supply only the lead rates. The gate counts distinct ids across the window. *Example: one conversation with occasions on three days counts once, and the gate's 3 is not met; three conversations, one a day, meet it.*
2. **Occasions.** A dimension names one `occasion` feature, and its occasions are that feature's `could_have`. The loader rejects a dimension without one. *Example: `long_answers` uses `long_answer_seen`; 20 long answers seen folded and 20 seen open on a day are 40 occasions, counted once.*
3. **Lead.** *For* is the weighted rate (happened ÷ could_have) of the evidence feature toward the value, at least `gate.lead.for`. *Against* is the weighted rate of the evidence feature away from it, at most `gate.lead.against`. Each uses its own denominator. A feature with no sample (could_have of 0) does not meet the lead, and a rate above 1 is invalid input and rejected. Counting each happened at most once per occasion belongs to the feature's capture ticket. *Example: 18 expansions of 20 folded (0.90) and 1 collapse of 20 open (0.05) is a clear lead toward open. 18 of 20 folded with no open long answers at all is not. 2 of 1 is rejected.*
4. **Weight and window.** A day's counts weigh `0.5 ^ (age_in_days / half_life_days)`, where age is measured from the evaluation day. The window is the evaluation day and the `window_days − 1` days before it. A day counts toward the gate's days only if the occasion feature had at least one occasion that day. *Example: with a 60-day window and 14-day half-life, today weighs 1, 14 days ago weighs 0.5, and 60 days ago is outside the window.*
5. **Choosing a value.** Among the values whose gate is met, the one with the highest *for* rate wins; a tie keeps the current value. On a scale, an automatic change only moves to the adjacent value. *Example: `answer_length` currently medium, with short at 0.80 and long at 0.80, stays medium. `density` at compact with evidence for spacious moves to comfortable.*

**Values per kind.**

6. **Lookup order.** A kind's value is its own explicit setting, then its own learned value, then the global value, then the dimension's default. A value the person undid is never learned or proposed again, so return to automatic can never bring it back; only the person can set it again by hand (ADR 0017). *Example: with coding learned as open and no global value, writing shows the default folded. After the person undoes folded to open, evidence for open is ignored, and returning to automatic keeps folded.*

**Who decides.**

7. **Paths.** Each change uses its path's checks in the table above. The person's control is not bound by the one-step rule for scales. *Example: the person changes an explicit density from compact to spacious: accepted. The same change while everything is frozen: rejected.*
8. **Automatic changes.** A dimension with `change_policy: automatic` admits a rule decision directly and shows it as a ChangeNotice. Stage 1 has no proposed dimensions. *Example: `evaluate` returns a proposal for open from qualifying `long_answers` counts; `submit` admits folded to open; `pending_notices` returns its ChangeNotice.*
9. **Keep.** Keep on a decision is accepted only after it was acknowledged as shown. Keep records that the person agreed and changes nothing else. *Example: Keep on a decision still pending is rejected; after `acknowledge`, it is accepted.*
10. **A change nobody answers** stays in effect, with its decision `shown`, and Undo stays available while it is the active decision. *Example: a ChangeNotice ignored for a week leaves the change in place.*

**Pace.**

11. **One automatic change a day.** Admission reserves the day's slot in the same conditional write as the value. Each engine call reads the clock once, so the date and the timestamp agree. *Example: an admission at 23:59:59 is charged to that day, and a second admission at 00:00:01 is charged to the next. Two admissions racing for the same day's slot: one is admitted, the other deferred.*
12. **Session boundary.** On the automatic path, a missing boundary defers before any other check. *Example: `submit` of an automatic proposal mid-task while layout is locked returns deferred, not rejected.*

**Scales.**

13. **Freshness.** When the effective value of a scale for a kind changes (an automatic admission, an explicit setting, return to automatic, or an Undo), a freshness cutoff is set; only counts from later days count toward the next automatic step. If the effective value does not change, the cutoff stays. *Example: set compact to comfortable by hand, then return to automatic: the older evidence for spacious no longer counts. Return to automatic while the learned value equals the explicit one leaves the cutoff where it was.*

**Undo.**

14. **Undo** works only on the decision currently in effect for that dimension and kind; an older, superseded decision is rejected. Undo restores its `from` value as an explicit setting and blocks its `to` value for good (ADR 0017). *Example: after open, folded, open, undoing the first decision is rejected and undoing the third sets folded as explicit; `evaluate` never proposes open again for that kind.*

**Records.**

15. **Evidence.** A decision stores the gate's inputs: the value the gate judged (which, on a scale, can be beyond the adjacent step applied), each feature's per-day rows with their `conversation_ids`, the freshness cutoff and the evaluation day. T20a defines the evidence entry shape and T20b stores it. *Example: a density decision from compact to comfortable records spacious as the judged value; re-running the gate for spacious on its stored rows gives the same result.*

**Determinism.** Given all of its inputs (the dimensions, the counts, the store's contents, the proposal, the session context and the clock), `evaluate` and `submit` always give the same result.

**When it runs.** The host calls `evaluate` when a session ends or goes idle, and again at the next session start.

**File format.** Dimension and feature files are YAML, loaded with a safe YAML parser.

### Later stages

These rules are the current design for features no Stage 1 ticket builds. Each is finished, with its own worked examples, by the ticket that builds the feature, where its edge cases are concrete. Open questions from the PR #38 review are listed with them.

- **Session exclusion** (Stage 3, guest detection). Excluding a session re-judges automatic decisions without it; only the active decision can revert, to its `from` value; explicit settings and kept changes are never touched; a revert under a lock waits and is re-checked on unlock; reverts are ChangeNotices. *Open:* stored daily totals cannot subtract one session, so the event source or the stored evidence must keep per-session counts; which target a replayed scale step is judged against; the State a revert falls back to.
- **Offers on ProposalCards** (Stage 3, with Hermes proposals; Stage 2 has look choice only and offers nothing). Hermes and person proposals always need Keep; the dimension's `change_policy` wins and a mismatch is rejected; checks run before an offer is shown and again at Keep; showing an offer reserves its session's single proposal slot and Keep confirms it; Keep and Dismiss take the session context, Keep defers off the boundary, and the host's `end_session` expires unanswered offers; a dismissed gated offer needs a fresh gate, and a gate-free one a changed payload or 7 days. *Open:* who owns a reservation at publication and how an offer is withdrawn.
- **Custom kinds** (Stage 3). A custom kind inherits its parent's learned value only, through a host `parent_kind`, between its own learned value and the global value; an inherited change does not reset the child's freshness. *Open:* whether return to automatic on a child that only changes the stored choice resets freshness.
- **Host validation of layouts** (Stage 2). The host validates a whole proposed State, not one value, through a callback. *Open:* the callback receives the full proposed State.
- **Preferences said in chat** (Stage 3, answer style). Set as explicit through the arbiter, with an Undo chip. *Open:* the record that chip's Undo acts on.
- **Judging and self-reverting a fought change** (Stage 2, ADR 0040). After a change is shown, only evidence from later days counts toward judging it. The change is fought when the person acts against its value in at least 70% of at least 10 occasions across at least 2 conversations. The engine then reverts it on the automatic path, with a notice that says why. A reverted value is not blocked the way an undone one is, but a freshness cutoff is set, so it needs new evidence before it can be made again. The second revert of the same value for the same dimension and kind blocks it like an Undo. *Example: long answers changed to open on Monday; by Thursday the person collapsed 9 of 11 long answers across 3 conversations: reverted to folded. Collapsing 4 of 5: nothing yet, too few occasions.*
- **Dimension targets** (Stage 2). A dimension file names where its value is applied: `layout` (the layout spec), `component_default` (how a registry component renders when nothing more specific is given), `look_token`, or `prompt` (answer style). The host validation callback checks the layout spec that results from the whole proposed State.
- **Kinds in Stage 2.** Only the five predefined kinds. Hermes labels a conversation after its first answer through a `label_kind` tool in the normal turn, and may relabel it once. Each event carries the kind in effect when it happened; events before the first label count toward the global value only.
- **Evaluation in the host** (Stage 2). The backend calls `evaluate` when it receives `session_ended`, after a 10-second delay (spike S2), and at every session start as a catch-up.
- **Showing a change** (Stage 2). One subtle notice at the top of the first screen of the session, with the reason, Keep and Undo. Ignored for that session, it counts as kept. The change stays undoable in About you while it is the decision in effect.
- **Shortcut chips** (Stage 2). Eligible Commands are the ones that act on the conversation: regenerate, attach, copy answer, copy code. At most three chips show, most used first.
- **Answer style** (Stage 2). Length, order and form are learned; tone is explicit only. A learned change applies from the next conversation. A change made by hand or said in chat applies from the next answer. `set_preference` is the Hermes tool for a preference said in chat.
- **Density and the look** (Stage 2). A look supplies the starting density. A learned or explicit density overrides it, and choosing another look does not clear the override. Text size is never learned.
- **Locks in Stage 2.** Look, layout and answer style, plus freeze. The Home lock arrives when Home learns.
- **Pre-Stage 2 interface rules** (`docs/pre-stage-2-spec.md`). The workspace is a layout spec rendered by the renderer. Reasoning and tool steps are stored with their message. Regenerate keeps every version, and the next message continues from the version showing. A whole-answer form rewrite asks the model and is saved as a new version. Thumbs feedback is one new event, `answer_rated`, with no content. A rendered component that fails is replaced by plain text (ADR 0038). Attachments are images and text-like files, 10 MB each, five per message for now (ADR 0039). Deleting a conversation keeps its behaviour events (ADR 0036). The agent has web search and reading plus Implicity's tools, and nothing that needs approval (ADR 0037).
- **Export and import** (after Stage 2, ADRs 0041 to 0045). Decided but not built: two kinds of file, events included in both, no encryption at first, same-version import at first.
- **Rewriting one block of an answer** (later). Wanted; the whole answer is rewritten until then.
- **About you** (Stage 2; docs/architecture.md, ADRs 0031 to 0034). A view that stores nothing. The ticket that builds it adds:
  - *Registry.* A shell-role entry `AboutYou`, shown as a full page with its own section navigation, and a shell Command `open_about_you` exposed from the sidebar footer. `render` rejects it in a message spec like every shell-role component. Settings loses its `preferences`, `notices` and `history` tabs, which raises the registry version.
  - *Reading.* `GET /about-you`, in the app module, returns everything the page shows by asking the engine, memory and agent modules through their interfaces. It is read-only and takes no part in admission. Edits use the existing calls (`PUT /settings/{dimension}`, `POST /decisions/{id}/undo`) and the memory module's own.
  - *Engine.* `learning_status(dimension, kind) -> none | learning | learned | explicit`. `learning` means the belief has evidence in the window but no value has passed its gate. The engine never returns counts, shares or the leading value through this call.
  - *Events.* `memory_edited`, `memory_deleted` and `inference_corrected`, each carrying only the item's type and never its content. Each schema is added by the ticket that ships its section. Hand-set dimensions already send `setting_changed`.
  - *Guest-suspected sessions.* `GET /about-you` refuses until the access gate has been passed again in that session.
  - *Open:* what correcting an inference does afterwards; adding memory items or traits by hand (later update).

## Proposals, decisions and the state API

A proposal asks for a change, a decision records one that was admitted, and the browser learns about both by asking.

```jsonc
// Proposal
{
  "id": "prop_…",               // minted by the app when it stores the proposal
  "source": "rule" | "hermes" | "person",
  "dimension": "long_answers",
  "kind": "coding",            // or null for global
  "to": "open",
  "change_policy": "automatic" | "proposed",
  "type": "look" | "widget" | "workflow" | "kind" | "schedule" | "dimension",   // required, set by the app when it stores the proposal
  "reason": "You opened long answers in 18 of the last 21 coding chats.",
  "evidence": { "features": […], "occasions": 21, "conversations": 6, "days": 5 },
  "payload": { }               // a look, widget, workflow, kind or schedule, for proposed changes
}

// Decision
{
  "id": "dec_…",                // minted when the proposal is admitted
  "proposal_id": "prop_…",
  "dimension": "long_answers", "kind": "coding",
  "from": "folded", "to": "open",
  "reason": "…",
  "evidence": { },             // snapshot at the time
  "dimension_version": 1,
  "status": "pending" | "shown" | "kept" | "undone" | "reverted",
  "created_at": "…", "shown_at": "…"
}
```

The contracts define the envelope above. The shape of each `evidence.features` entry belongs to the engine ticket (T20), and each `payload` belongs to the ticket that builds that kind of proposal. `to` is checked against the dimension's values at runtime.

Every offer to the person, including a dimension change under `change_policy: proposed`, is a proposal shown on a ProposalCard, and the proposal events describe it. Keep sends it to the arbiter; only an admitted proposal becomes a decision, and only a decision has change events. Automatic changes are admitted directly and shown with a ChangeNotice.

**State API.** The browser fetches state at session start and when a conversation ends. There is no push channel for adaptation.

| Call | Purpose |
| --- | --- |
| `GET /state?kind=` | The layout spec, look, answer style and Home for this kind, plus registry and layout versions |
| `GET /notices` | Changes to show with Keep and Undo, and proposals to offer |
| `POST /notices/{id}/shown` | The change was actually displayed |
| `POST /decisions/{id}/keep`, `/undo` | The person's answer to a change |
| `POST /proposals/{id}/keep`, `/dismiss` | The person's answer to a proposal |
| `PUT /settings/{dimension}` | Set a value by hand, or return it to automatic. Whether returning to automatic sends `setting_changed`, and how, is decided with this endpoint's body by the Stage 2 Settings ticket |
| `PUT /locks/{area}`, `PUT /freeze` | Lock an area, or freeze everything |
| `GET /history` | Past decisions and their reasons |
| `POST /sessions/{id}/exclude` | Exclude a marked session |
| `POST /drafts` | A deleted draft's text, stored locally for 30 days |
| `GET /consent`, `PUT /consent` | The person's onboarding choices: memory, deleted drafts and state inference. Onboarding is complete only once `PUT` has succeeded, and every browser reads the choices from here |

The request and response bodies of these calls are designed, and added to `contracts`, by the ticket that builds each endpoint.

In Stage 1, admission applies the value and reserves the day's slot; `shown` records that its ChangeNotice was displayed. Withdrawing a pending change before it is shown belongs to a later stage.

## Specs, registry entries and looks

A spec describes components as data, a registry entry defines one component, and a look is a set of token values.

**Spec format.** One format serves layout specs and message specs.

```jsonc
{
  "registry_version": 3,
  "root": "shell",
  "elements": {
    "shell":   { "type": "AppShell", "props": { }, "slots": { "main": ["thread"], "side": ["sources"] } },
    "thread":  { "type": "MessageThread", "props": { } },
    "sources": { "type": "SourcesPanel", "props": { "docked": true } }
  }
}
```

| | Layout spec | Message spec |
| --- | --- | --- |
| Describes | The workspace: shell, panels, Home | Components inside one answer |
| Comes from | The engine's state | Hermes's Render tool |
| Changed by | The arbiter only | Never; it belongs to its message |
| Stored | As versioned state, with every revision | With the message in the conversation |
| On failure | Last good layout, then the baseline | The component is replaced by plain text |

**A registry entry** is one folder.

```text
web/src/registry/DataTable/
  DataTable.tsx     the skeleton, styled with tokens only
  schema.ts         Zod schema for props and slots
  events.ts         the events it emits, including shown and seen
  meta.ts           role (shell | content | panel | home | system), limits, gallery states
  DataTable.test.tsx
```

A widget's `meta.ts` also has a `widget` block declaring where its data comes from and how it refreshes:

```ts
widget: { source: string /* a source id, in slot-id form */, refresh: "on_open" | "interval" | "live", intervalMinutes?: number /* required when refresh is "interval", at least 60 */ }
```

An `interval` refresh is a schedule, so it runs hourly at most (docs/architecture.md): `intervalMinutes` is at least 60, as a minimum in the schema. `on_open` and `live` are not schedules and have no minimum. Every built-in widget declares one; WidgetFrame shows the last update and source from it. Stage 1 declares the block only; fetching and refreshing the data come with the widgets feature.

`meta.ts` also lists the states the gallery must show, such as empty, loading, long content and error. Each gallery state carries the example props, and slot content where the skeleton has slots, that put the skeleton in that state. Registry validation parses each state's example with the entry's `schema.ts` and fails, naming the folder and the state, when one is missing or invalid. The ticket that adds a skeleton supplies its examples, and the gallery renders each state from its example as given. The registry is the list of these folders, and adding one raises the registry version.

An entry is exactly these files: the component is the named export matching its folder, and `schema.ts`, `events.ts` and `meta.ts` provide the rest. Nothing else is exported for the registry. Generation and loading both fail, naming the folder, when a file or its expected export is missing.

**Schema shape and rules.** An entry's Zod schema in `schema.ts` is the source of truth. Rules that relate fields to each other, such as an active tab being one of the tabs or ids being unique, are written as a Zod refinement on that schema, never by narrowing a field to a fixed list to make them checkable. The exported JSON Schema describes shape only. The registry validator and the browser renderer run the full Zod schema, so a spec that breaks a rule is rejected and falls back to plain text like any invalid spec; the server's `render` checks shape only.

**Tabs and other named parts.** A skeleton that holds a list of named parts, such as tabs, takes `{ id, label }` entries: `id` is an identifier in the same form as a slot, `label` is display text. Each part's content arrives through the slot named by its id. Events name a part by its id, never its label, so display text never enters capture (rule 2). A skeleton may fix its ids when its parts are known views; otherwise any ids are allowed.

**Built-in Commands of the shell.** The shell skeletons declare these Command ids, each one the Command it exposes: `search`, `go_home`, `new_chat`, `open_chat`, `open_project`, `open_recent`, `toggle_panel`, `open_settings`. A shortcut chip carries a declared built-in Command or an app-minted workflow Command.

**Registry versions** are recorded in append-only snapshot files, `registry-v1.json`, `registry-v2.json` and so on, each listing that version's components. The check needs no git history: the current components must match the file for the current version, and the current version must be the highest file. Adding or removing a component adds a new snapshot file and raises the version. An existing snapshot file is never edited, which review enforces.

**A look** is one file.

```jsonc
// contracts/looks/focused.json
{
  "id": "focused", "name": "Focused",
  "typeface": { "body": "mono", "heading": "mono" },
  "radius": "square",
  "density": "compact",
  "text_size": 3,                       // step 1 to 5
  "texture": "none",
  "motion": "subtle",
  "light": { "background": "…", "foreground": "…", "primary": "…", "accent": "…" },
  "dark":  { "background": "…", "foreground": "…", "primary": "…", "accent": "…" }
}
```

The light and dark objects contain only shadcn/ui colour keys, including `sidebar` for the sidebar surface; those colour values belong to each look. The shared code and terminal palette is defined once per mode in `contracts/looks/tokens.json`, along with derived CSS values for the root radius, density and text-size choices, spacing and dimensions. Preset tests check the fixed key sets, CSS units and scale completeness, contrast, target and input sizes, palette budget and local fonts. The later backend proposal gate must apply those checks to proposed looks and also assess colour harmony before offering them.

## Hermes: the agent interface and tools

One file in the backend talks to Hermes, and Hermes reaches Implicity only through one MCP server.

**Agent interface.** The rest of the backend sees only this.

```python
class Agent(Protocol):
    def start_conversation(self, conversation_id: str, context: PromptContext, temporary: bool = False) -> None: ...   # a temporary conversation is sent to Hermes with store: false
    def send(self, conversation_id: str, message: UserMessage, turn_type: TurnType = "chat") -> AsyncIterator[StreamPart]: ...
    def admit(self, conversation_id: str, message: UserMessage, turn_type: TurnType = "chat") -> tuple[AsyncIterator[StreamPart], Callable[[], None]]: ...   # send, with the release for the turn's admission
    def cancel(self, conversation_id: str) -> None: ...
    def delete_conversation(self, conversation_id: str) -> bool: ...   # moves the Hermes session ids to a pending record and drops the mapping in one transaction, then tries Hermes; False if Hermes has not confirmed every delete; a storage failure raises
    def retry_pending_deletions(self) -> int: ...   # housekeeping, at startup and daily: tries every unconfirmed Hermes delete again; how many finished
    async def run_skill(self, skill: str, inputs: dict) -> SkillResult: ...   # its own short session, logged as background
    def quota(self) -> Quota: ...
    def quota_settings(self) -> QuotaSettings: ...
    def set_quota_settings(self, settings: QuotaSettings) -> QuotaSettings: ...
    def may_start_background_work(self) -> bool: ...
```

`PromptContext` is built by the app and holds only what may enter a prompt: memory, explicit preferences, the four answer-style settings as one sentence, a deleted draft for that turn, and plain instructions derived from the person's current state. `StreamPart` is relayed to the browser in the format the AI SDK chat hook expects. `PromptContext`, `UserMessage`, `SkillResult`, `Quota` and `QuotaSettings` are typed values, not plain strings or dicts; `TurnType` is `chat` or `background`. A conversation's instructions from `start_conversation` are stored in `agent_sessions` with its Hermes session, so they survive a restart. A temporary conversation is sent to Hermes with `store: false`, so Hermes caches no answer and keeps no pointer for it; it has no Hermes conversation to continue, so the app sends its earlier turns with each message as `UserMessage.history` (an ordinary conversation sends none) and the Agent passes them as `conversation_history`. Each such turn makes a Hermes session of its own, and the Agent keeps its id from the response headers; a disconnect before the headers still waits (bounded) for them, since Hermes has started the turn by then and the Responses API takes no session id from the client. `delete_conversation` moves those ids into a pending record and removes the row in one transaction that takes the row's current data with the delete, so a stop or two leaves at once lose no id, and then asks Hermes to delete each session. Hermes answers 409 while a session's turn is running, so a record stays until that turn has ended and every delete is confirmed (a 404 counts as confirmed); the record is deleted only if it still holds what was read, so an id added meanwhile stays queued. `retry_pending_deletions` goes on trying, and an id that arrives after the leave is added to the pending record, never to a new row. Housekeeping calls the Agent's `retry_pending_deletions` and never reads the Agent's tables. A second `send` on a conversation while one is streaming is refused, so `cancel` always reaches the turn in progress.

**Quota.** `quota()` reads the subscription's usage windows from Hermes and never names a provider (ADR 0023).

```text
Quota {
  state: ok | near_limit | limited | unknown
  windows: [{ label, used_percent, resets_at }]   // as Hermes reports them, account-scoped windows only
  resets_at: RFC 3339 | null                      // when limited: the latest reset among the full windows, or Hermes's limit reset
  checked_at: RFC 3339
}
```

- **Source.** Hermes's `GET /api/model/options`, on the same port and API key as `/v1/responses`, from the provider row marked `is_current`: its `usage.windows` (each `label`, `used_percent` as percent used, `resets_at`, `scope`) and its `limit` (`scope`, `resets_at`) when present. Windows and limits whose `scope` is not `account` are ignored: a limit on one model does not stop the account.
- **State.** `limited` when Hermes reports an account-scoped `limit` or any window is at 100%. `near_limit` when any window is at or above the person's near-limit threshold (default 90%). `unknown` when there are no windows, the read failed, or the last good read is more than 15 minutes old. Otherwise `ok`. A failed read is `unknown`, never an error.
- **When it is read.** On demand (the sidebar footer and Settings) and after each turn ends, at most once a minute; the result is cached. The first read after Hermes starts is usually `unknown`, because Hermes fills its usage cache in the background.
- **Background work** starts only when `state` is `ok` and today's background tokens in `quota_log` are under the person's daily cap (default 200,000 tokens). The person's chat is never blocked by our code.
- **A failed turn.** Hermes ends a failed turn with a generic `response.failed`, so the agent module rereads `Quota` at once; when it is `limited`, the person sees that the limit is reached and when it resets, and otherwise the normal error.
- **Limits the person sets.** The daily background cap and the near-limit threshold are settings in Settings, so a person with a larger plan can raise them. They are stored in the agent module's `quota_settings`, are not dimensions, and send no event.
- **`quota_log`** holds one row per Hermes turn: time, `chat` or `background`, conversation id, and the input, output and total tokens from the turn's final event that carries usage (`response.completed`, `response.incomplete` or `response.failed`). A cancelled turn that Hermes finishes after the relay disconnects (ADR 0019) is not seen and not logged; only background turns count toward the daily cap, and those are rarely cancelled. It stores no `Quota` snapshots.
- **Shape test.** A contract test against a fake Hermes pins the fields read above; the Hermes recheck on every upgrade covers the real route, which is a dashboard route rather than Hermes's documented API.

**MCP tools.** Every tool validates its input against the contracts before doing anything.

**A rendered spec and its message.** `render` stores a valid message spec unattached, through the app module, and returns its id; it never takes a message or conversation id from the model, because only trusted code assigns identifiers (ADR 0020). When the app saves an assistant turn, it attaches the spec ids from the `render` calls and results it saw in that conversation's relayed stream. Specs left unattached are discarded after a fixed retention period.

**Message spec rules.** `render` rejects a spec, storing nothing, when it contains a shell-role component (AppShell, ConversationNavigation, ChatHeader, Composer, Search, Settings: only the app opens or places them; the browser renderer rejects them in a message spec too, so the answer falls back to plain text), when its `registry_version` is not the current one, its root is missing, an element names an unknown component or child, a prop or slot fails its schema, it has a cycle, it has more than 200 elements, or its nesting is deeper than 10. The registry's `limits` are minimum sizes and contrast for adaptations, not content bounds, so these two caps bound a spec. `catalogue` and `render` read the current-version file `registry.json`; the append-only version snapshots keep only `registry_version` and `components`. A spec attaches to exactly one message and is never re-attached or moved; discarding unattached specs is one conditional delete, so it can never remove a spec attached in the meantime. Expiry runs at startup and then daily. Checking that the target is an assistant message waits until messages have a role (T16).

| Tool | Input | Result |
| --- | --- | --- |
| `catalogue` | Optional role filter | The current `registry_version` and, for each component, its `name`, `role`, `props_schema`, `slots`, `slots_schema` and `limits` |
| `render` | A message spec only; no message or conversation id | An id the frontend renders, or a validation error |
| `propose` | A proposal request with `source: hermes` and no id; the app mints the id | The arbiter's verdict |
| `memory_save` | Item type, text, scope, sensitive flag | Saved, or queued for the person's confirmation |
| `label_kind` | Conversation id, kind | Recorded |
| `set_preference` | Dimension, value, the person's own words | Set as explicit, with a chip offering Undo |
| `retrieve` | Query, scope | Matching conversations, memory, artifacts and files |

**Skills.** Each is a short instruction file that calls the tools above and returns a structured proposal: `propose-workflow`, `propose-widget`, `propose-look`, `propose-kind`, `extract-memory`.

**Trust rule.** `memory_save`, `set_preference` and `propose` are accepted only when the triggering text was typed by the person in the current turn, or when the run was started by a rule. Content from files, artifacts, web pages or retrieval can never trigger them.

## Storage: what each module owns

Each module owns its tables in SQLite, and no module reads another's.

| Module | Tables | Notes |
| --- | --- | --- |
| Engine | `decisions`, `explicit_settings`, `locks`, `excluded_sessions`, `layout_revisions` | Beliefs are not stored; they are recomputed |
| Memory | `memory_items`, `projects`, `drafts`, `inferences`, `typing_profiles`, `guest_patterns`, `consent` | Drafts expire after 30 days, states after 1 day, patterns after 30. `consent` holds the person's three onboarding choices, which govern this module's features |
| App | `conversations`, `messages`, `message_specs`, `kinds`, `looks`, `widgets`, `schedules`, `workflows`, `files`, `pending_agent_handoffs` | `files` holds metadata; bodies live on a local volume. Unattached message specs are discarded after 1 day. A temporary chat's conversation and messages are marked temporary, never listed, deleted when the person leaves the chat, and any left older than 1 day are discarded. If the Agent cannot accept the cleanup handoff, the App still deletes the chat and keeps only the conversation id in `pending_agent_handoffs`, retried at startup and by the daily cleanup until the Agent accepts it. That list has no expiry and is left out of backups |
| Agent | `agent_sessions`, `quota_log`, `quota_settings`, `pending_hermes_deletions` | Maps conversations to Hermes sessions with their instructions; logs tokens per turn; holds the person's quota limits. When the App deletes a temporary chat, it asks the Agent through its public interface to delete that conversation's Hermes session and its `agent_sessions` row. Hermes deletions not yet confirmed are kept in `pending_hermes_deletions` (ids only) and retried until confirmed; those records may stay in backups until the backups expire |

**Rules.**

- Every table has a migration. SQLAlchemy and Alembic are used throughout, and no query relies on a SQLite-only feature, so the move to Postgres is a configuration change.
- Every row that came from a session carries its `session_id`, so excluding or deleting a session can find everything it produced. One exception: a message spec stored by `render` has no `session_id` until the app attaches it to its message, because the model passes no ids (ADR 0020); it gets one when attached, and is discarded if never attached.
- Deleting a conversation removes its content and keeps its behaviour events (ADR 0036). Clear everything removes all events.
- A daily copy of the database file is kept, with the last seven retained.
