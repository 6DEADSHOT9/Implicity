# Implicity

Software that learns how to become the right software for each person.

Implicity is a locally hosted conversational platform that adapts to one person in
three layers: **Shape** (how it looks and flows), **Know** (what it understands),
and **Act** (what it does for them).

## Status

Stage 1, foundation: the chat, the component gallery, behaviour capture and the adaptive engine, with no adaptation of the product itself yet (`docs/stage-1-spec.md`).

## Start here

- `CONTEXT.md`: the shared vocabulary. Read it first.
- `CLAUDE.md`: the rules that never bend and how work lands, for coding agents.
- `docs/adr/`: the decisions that are hard to reverse, and why they were made.
- `docs/architecture.md`: the agreed design.
- `docs/contracts.md`: the exact shapes the build is written against.
- `docs/components.md`: the 39 components, their sources and the design tokens.
- `docs/stage-1-spec.md`: the Stage 1 goal, spikes and tickets.
- `docs/spikes/`: the three spike briefs.

## Requirements

- **Machine:** 16 GB of RAM minimum, 32 GB comfortable. Setup checks this first and stops with a
  clear message if the machine has less.
- **Docker:** Docker Engine 28.3.3 or newer (or a Docker Desktop that ships it): older engines
  let other hosts on the same network segment, or after a firewalld reload on Linux, reach ports
  published on `127.0.0.1`, which the passcode rule below relies on not happening. Docker must be
  running, with about 25 GB of disk for its images (22 GB measured).
- **Tools on the host:** `git`, `make`, [uv](https://docs.astral.sh/uv/) 0.11.25 and Node.js 26.13.1
  (see `.node-version`). `make install` fetches the pinned Python, pnpm and browser.
- **A Codex subscription:** every model call goes through Hermes, which signs in to it. Only you can
  do that sign-in.
- **Free ports on this machine:** 5173 (app), 18000 (the event store) and 18642 (Hermes); change them in
  `.env` (`WEB_PORT`, `POSTHOG_PORT`, `HERMES_PORT`).

## Setup

One path, from a fresh clone. `make setup` is safe to run again at any point, and each run ends with one
line, `setup-status: ...`, that says where it stopped.

1. `make setup`. It checks the memory, installs the workspaces, creates `.env` with generated secrets,
   starts the whole stack with Docker Compose, applies the migrations, sets Hermes to the model in
   `deploy/hermes/model.json` and registers Implicity's tool server with it, then checks the event store.
   The first start pulls the images and lets the event store build its databases, which took 25 minutes on
   a machine that already had the images. It stops with `setup-status: event-store-key-needed`.
2. Open the event store at `http://127.0.0.1:18000`, create your account, create a personal API key with the
   scopes setup printed, put it in `.env` as `POSTHOG_PERSONAL_API_KEY`, and run `make setup` again. Setup
   reuses the sole project on a new account, or the project named by `POSTHOG_PROJECT_NAME`, and stores its
   project key in `VITE_POSTHOG_API_KEY` for the app. It stops with `setup-status: sign-in-needed`.
3. Sign Hermes in to the Codex subscription. Only you can do this; setup already pointed Hermes at it.
   Paste this as it is, finish the sign-in in the browser, and run `make setup` once more:

   ```sh
   docker compose exec hermes hermes auth add openai-codex --type oauth
   ```

   It ends with `setup-status: complete`.
4. Open <http://localhost:5173/chat.html> for the chat and <http://localhost:5173/> for the component
   gallery. `make down` stops the stack and keeps its data (Hermes's sign-in lives in a volume).

Setup is the one command. Its first run stops for the two things only a person can do, the event store's
key and the Codex sign-in, and each stop says what to do. A repeat `make setup` that brings every service up
healthy and changes nothing is the proof that it worked.

Setup stops with exit code 2 at both stopping points, so read the `setup-status` line, not the code. The
event store page opens only in an interactive terminal; set `IMPLICITY_SETUP_NO_BROWSER=1` to keep it
closed (also suppressed when `CI` is `1`, `true` or `yes`, case-insensitive).

## Acceptance

`make acceptance` clones the repository fresh into `~/.cache/implicity-acceptance` (set `IMPLICITY_ACCEPTANCE_DIR` to choose another place). It is not a temporary directory, because macOS cleans those by age and can empty a clone's `.venv` and `node_modules` mid-run. Clones there are never pruned automatically; a run that cannot delete its clone says so and names the path.

The run brings up its own Compose project on free ports, uses only that project, and removes only what it made. It then runs the five Stage 1 checks. Run it on a quiet machine. It creates the event store's account and key itself, as you do in step 2.

| Check | How it is proved |
| --- | --- |
| 1. One command brings the whole system up | `make setup` stops at each point it names, every service is healthy after every run, and the repeat run, where this check passes, changes nothing: the same containers started at the same times, the same `.env`, Hermes's model and tool server, migration state and registered event store queries. Acceptance runs the repeat at the sign-in stop, so it needs no one to sign in |
| 2. A chat works through Hermes on Codex | Hermes is set to the configured provider and signed in to it; a real turn completes; a second turn calls Catalogue, which succeeds, and then Render, which succeeds with a spec id in the app's UUID form, and the new stored answer of that turn carries the same id |
| 3. The gallery shows all 39 skeletons in three looks, on desktop and tablet | every skeleton listed in `docs/components.md` and every state it declares has one card with a preview that reports it rendered that very entry and state (a placeholder does not count), visible, in the look's tokens, in light and dark. The one skeleton that draws nothing, the empty `AttachmentTray`, must still have its card, its mounted identity and its accessible "No attachments" group |
| 4. Behaviour events reach the event store with no message content | a real chat in a browser, followed by one more action so a completed answer's turn ends; that session's stored events are read back and each must be a contract event with exactly the contract's fields plus only the store's documented `$ip` and `$sent_at`, none may hold what was typed or answered, and the chat's own `answer_shown` and `turn_summary` must be there |
| 5. The engine demo adapts one dimension from canned counts, with Undo | Playwright drives the real demo: the dimension changes, Undo restores it, and it stays restored after a reload |

Check 4 types text and keys and reads an answer or its failure. Stage 1 chat has attachments off, so no file
name reaches it; file-name and key stripping are covered by the capture tests, and the file-enabled Composer
fixture exercises a real attachment.

Check 2 needs you. Until Hermes is signed in it reports `NEEDS A PERSON`, leaves the stack running, and prints
the commands to run. Every one of them names the stack's own Compose project, file and `.env`, and quotes its
paths, so they work from any directory and whatever `COMPOSE_*` variables your shell has exported. Paste the
sign-in command it prints, then the resume command, which runs checks 2 to 5 again. A directory left running
records its own project in its `.env`, and `make acceptance-stack` there uses that one, not an exported name.
The script exits 0 when every check passed, 1 when one failed and 3 when nothing failed but a check needs a
person; `make` shows 3 as `Error 3` and exits 2 itself.

To stop a stack that acceptance left running and keep its data, or to remove it completely, use the stop and
remove commands it printed; remove the directory afterwards. A run that needed no one removes its own project
and its clone when it finishes, and keeps the clone, saying so, if the removal did not succeed.

`make acceptance-stack` on your own stack runs checks 2 to 5 there. Check 4 reads events back with a key that
can only query, made for the run through the event source and deleted before the run ends, whether it passes
or fails, so the stack ends with exactly the keys it started with.

## Development

The gallery capture is disabled by default. To send gallery events to a throwaway event store project, set
`VITE_GALLERY_CAPTURE_ENABLED=true` and `VITE_POSTHOG_HOST=http://127.0.0.1:18000` in the repository-root `.env`.

Install the pinned workspaces with `make install`; run `make lint` and `make test`.
The TypeScript workspace uses the Node.js version in `.node-version` and npm;
the Python workspace uses uv 0.11.25 with the version in `.python-version`.

To start the stack without running setup, copy `.env.example` to `.env` and
replace its secret placeholders with URI-safe values; retain the port settings
unless they conflict with another local service. Start the containerized stack
with `make up-development` or `make up-production`; each command waits up to
45 minutes for healthy services. Check health with `docker compose --profile development ps`
(or the `production` profile), then run `make down` to stop it. The Compose
project is named `implicity-6deadshot9-local`.

Run `make compose-smoke` to check image pins and required secrets, prove Compose
rejects an unhealthy service, send a synthetic Event through the event store's capture to
the query API, and verify ZooKeeper data survives `make down`/`make up-development`.
The smoke command uses and removes an isolated Compose project.

Hermes keeps its configuration in a named volume; keep that volume to retain the sign-in. Both API
services run the T14 FastAPI app; development mounts `api/src` with Uvicorn reload enabled. Vite proxies
`/api` and `/consent` to the API container.

The engine demo runs on its own with `pnpm --filter @implicity/engine-demo dev`, on ports 5322 (its host) and
5324 (the page).

Access: the app is open from the machine itself, and any other device must send the
passcode from `IMPLICITY_PASSCODE` in `.env` (generated by `make setup`) as the password
of HTTP Basic authentication; a browser asks for it. With no passcode set, other devices
are refused. The passcode is never logged. Stage 1 publishes the app on `127.0.0.1` only and
ships no network ingress, so no other device can reach it; a secure ingress for other devices
is later work (#165). The dev server proves itself to the API with `IMPLICITY_PROXY_SECRET`
(generated) and, because its port is published on loopback alone, tells the API every caller is
this machine. Containers on this machine count as the machine itself, as any local process
does: they reach the published port through `host.docker.internal`, and no gate can tell them
from your browser (ADR 0030). Implicity's tool server (`/mcp`) is reachable only on the stack's
internal network, never through a published port; Hermes calls it there without the passcode.

A temporary chat is deleted when you leave it, and a daily cleanup removes any left older than a
day. The chat and its messages are deleted at once. The app also hands the chat to the Agent, which
deletes the chat's Hermes sessions. If the Agent cannot accept that handoff (its own storage is
failing, say), the chat is still deleted at once and the app keeps only the chat's id in
`pending_agent_handoffs`, saved in the same commit as the delete; it hands the id over again at
startup and in the daily cleanup until the Agent accepts it. Those entries have no expiry and are
left out of backups. If that commit itself fails, the leave is not reported as done and the chat is
still there.

Hermes v0.23.4 lets a request skip its answer storage (`store: false` on the Responses API), and a
temporary chat always does, so Hermes caches no answer for it and keeps no pointer to it; the only
thing it holds is one session per turn. Because Hermes then keeps no conversation to continue, the
app sends a temporary chat's earlier turns with each new message. That continuation is text only:
tool results from an earlier turn are not in context. This is accepted for now, and #170 tracks
carrying them. Sessions are deleted with `DELETE /api/sessions/{id}`; Hermes cannot look them up by
chat, so the Agent keeps the ids it reads from each response. Hermes's own clean-up does not help
(its session auto-prune is off by default, and turning it on would also prune your ordinary chats),
so the app does not rely on it. Instead the Agent keeps a record of every session delete not yet
confirmed in `pending_hermes_deletions` (ids only, no text), and retries it at startup and once a
day while the app runs, until Hermes confirms or says the session is gone. Those records may stay in
backups until the backups expire. While a turn is running Hermes refuses to delete its session
(409), so a chat left during a turn is deleted at the first retry after that turn has ended. Your
ordinary chats are never touched.

When each thing happens. The app deletes its own copy of a temporary chat at once when you leave
it (a chat left open is removed by the daily cleanup once it is a day old), whether or not the Agent
and Hermes are working. The handoff to the Agent is attempted at that moment, and again at every
startup and in every daily cleanup for as long as the Agent has not accepted it. Once the Agent has
accepted a chat, each of its recorded Hermes sessions is deleted at that moment if no turn is
running, and otherwise at every startup and daily cleanup, again and again, until Hermes confirms
the delete or says the session is gone. A running turn, an unreachable Hermes or one that keeps
answering with an error (HTTP 500, say) only delays this: the record stays and the next attempt
tries again. There is no fixed deadline, and nothing is promised for the time Hermes cannot be
reached. A chat left while a turn is being started is covered too when the app stays up: Hermes
starts the turn before it sends the response headers that name its session, and the Agent waits up
to five seconds for them even when the browser has gone. All of this is for the sessions the Agent
has recorded.

Four rare causes can still leave a temporary turn's session in Hermes with no record of it, and
the app cannot find it again, because Hermes's Responses API accepts no session id from the client
(only its separate session API does, and that stream does not carry the tool results the app shows)
and cannot list sessions by chat: the app process stopping at any point before the id has been
written to the Agent's storage (from Hermes starting the turn until that write, not only until the
headers arrive); Hermes admitting the turn and then dropping the connection before it sends a
response, even with the browser still connected and Hermes reachable again; Hermes withholding the
headers for more than five seconds after the browser has gone; and the Agent's own storage failing
at the moment it writes the id. The owner has accepted these as a named exception, and #169 tracks
closing them. Such a session stays in Hermes until Hermes's own clean-up (off by default) or you
delete it. Nothing is promised while Hermes is unreachable, and the bytes are only gone from
Hermes's database file when Hermes reuses its free space. Backups never contain a temporary chat or
its Agent mapping.

PostHog serves plain HTTP only on a loopback-bound port; its secure redirect and
secure cookies are disabled for this local-only endpoint. The capture proxy routes
SDK requests to the pinned capture service. PostHog data services use a private
network separate from Hermes and the app scaffolds. The single-node ClickHouse
configuration and PostgreSQL init script under `deploy/` follow the PostHog
revision used by the S2/S3 findings; ClickHouse UDFs include the export function
required by the matched app image. The app and ingestion images are a matched
build from revision `524bb3f2faa1b2869eefa432575fd144fabd20b4` (2026-11-24):
`posthog/posthog@sha256:e83432bf0072817cf30f90bc1d05c3974a9694bc3fa2e2a27b1505be9f1ed519`
and
`ghcr.io/posthog/posthog-node@sha256:fb496e55708308c9e4cd324e301d0f665c8a4b2403131481c55f2f31b897afc6`.
The closest matching image pair found on or after the S2/S3 spike revision
`be0a6f2a4cb4f9614a7954e01032ca3223bfdbaf` (2026-11-17) was this revision.

Run the Skeleton gallery locally with `pnpm --filter @implicity/web dev`.

Backend commands run from the repository root and use `data/implicity.db` by
default:

```sh
uv run --locked alembic -c api/alembic.ini upgrade head
uv run --locked uvicorn implicity_api.app:app --app-dir api/src
uv run --locked implicity-backup
```

The API saves today's dated backup at startup when it is missing, then once each
day. It retains the seven newest dated copies in `data/backups/implicity.db/`.
Set an absolute `DATABASE_URL` before migration, API startup and backup commands
to use another file; its dated copies live in `backups/<database-filename>/` beside it.
To restore, stop the API and replace `data/implicity.db` with the selected
backup before starting it again. Databases and backup snapshots created before
this pre-release must be rebuilt; they cannot be upgraded.
