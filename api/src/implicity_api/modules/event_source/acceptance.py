"""What the Stage 1 acceptance run needs from the event store.

It lives here because only the event source implementation may name PostHog (rule 6).
The run reads back the events a real browser sent and checks them against the contract.
"""

import json
import re
import time
from typing import Callable

from implicity_contracts.codec import SCHEMA
from jsonschema import Draft202012Validator, FormatChecker

from implicity_api.modules.event_source.posthog import PostHog

UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
EVENT = Draft202012Validator(
    {"$schema": SCHEMA["$schema"], "$defs": SCHEMA["$defs"], "$ref": "#/$defs/Event"},
    format_checker=FormatChecker(),
)
# The store adds these to what the browser sent; the contract describes the rest.
ADDED_BY_STORE = {"distinct_id", "token"}

QUERY_SCOPES = ["query:read"]
ACCOUNT = """
import time
from posthog.models import User

_, team, user = User.objects.bootstrap(
    organization_name="Acceptance",
    email=f"acceptance-{time.time_ns()}@example.invalid",
    password="acceptance-password-123", first_name="Acceptance", is_staff=True)
"""
MINT_KEY = """
from posthog.models.personal_api_key import PersonalAPIKey
from posthog.models.utils import (
    generate_random_token_personal, hash_key_value, mask_key_value)

key = generate_random_token_personal()
PersonalAPIKey.objects.create(user=user, team=team, label=%r, scopes=%r,
    secure_value=hash_key_value(key), mask_value=mask_key_value(key))
print("ACCEPTANCE_KEY=" + key)
"""


QUERY_KEY = "ACCEPTANCE_QUERY_KEY"
KEY_NEEDED = (
    f"Reading stored events needs a key that can query them. Create a personal API key "
    f"with the {QUERY_SCOPES[0]} scope in the event store, put it in .env as "
    f"{QUERY_KEY}, then run make acceptance-stack."
)


def port_setting(port: int) -> dict[str, str]:
    return {"POSTHOG_PORT": str(port)}


def new_account_with_key(compose: Callable[..., str], scopes: list[str]) -> dict:
    """The one-time account and personal key a person makes in the store's own UI.

    Only for a stack this run created. One key serves setup and the later reads, so a
    run adds exactly one. `compose` runs a Compose command and returns its output.
    Returns the .env entries that hold the key.
    """
    out = compose(
        "exec", "-T", "posthog", "python", "manage.py", "shell",
        input=ACCOUNT + MINT_KEY % ("Acceptance", scopes),
    )  # fmt: skip
    key = re.search(r"ACCEPTANCE_KEY=(\S+)", out)[1]
    return {"POSTHOG_PERSONAL_API_KEY": key, QUERY_KEY: key}


SETUP_SCOPES = [
    "project:read", "project:write", "endpoint:read", "endpoint:write",
    "insight_variable:read", "insight_variable:write",
]  # fmt: skip


def connect(values: dict[str, str]) -> tuple[PostHog, int] | None:
    """The event store for a stack's .env values, or None without a query key."""
    key = values.get(QUERY_KEY)
    if not key:
        return None
    base = f"http://127.0.0.1:{values.get('POSTHOG_PORT', '18000')}"
    return PostHog(base, key), int(values["POSTHOG_PROJECT_ID"])


def stored_events(client: PostHog, project_id: int, session_id: str) -> list[dict]:
    """Every event the store holds for one browser session, oldest first."""
    if not UUID.fullmatch(session_id):
        raise ValueError("a session id is a UUID")
    query = (
        "SELECT event, properties FROM events "
        f"WHERE properties.session_id = '{session_id}' AND {time.time_ns()} > 0 "
        "ORDER BY timestamp LIMIT 10000"
    )
    response = client.request(
        "POST",
        f"/api/projects/{project_id}/query/",
        {"query": {"kind": "HogQLQuery", "query": query}},
    )
    return [
        {
            "event": event,
            "properties": json.loads(props) if isinstance(props, str) else props,
        }
        for event, props in response["results"]
    ]


def expected_events(completed_reply: bool) -> list[str]:
    names = ["session_started", "conversation_started", "message_sent"]
    return names + ["answer_shown"] * completed_reply


def problems(
    events: list[dict],
    *,
    conversation_id: str,
    completed_reply: bool,
    typed: list[str],
) -> list[str]:
    """What is wrong with the stored events; an empty list means they pass.

    Every event must be a known one with exactly the contract's fields, none may hold
    what was typed or read, and the flow's own events must all be there.
    """
    found = []
    for item in events:
        event, sent = item["event"], item["properties"]
        body = {
            key: value
            for key, value in sent.items()
            if key not in ADDED_BY_STORE and not key.startswith("$")
        }
        if body.get("name") != event:
            found.append(f"{event}: the stored name is {body.get('name')!r}")
        for error in EVENT.iter_errors(body):
            where = ".".join(map(str, error.path)) or "(event)"
            found.append(f"{event}: {where}: {error.message[:160]}")
        text = repr(body)
        found += [f"{event} holds {word!r}" for word in typed if word in text]
    seen = {
        (item["event"], item["properties"].get("conversation_id")) for item in events
    }
    for name in expected_events(completed_reply):
        own = (name, conversation_id) in seen
        if name == "session_started":
            own = any(item["event"] == name for item in events)
        if not own:
            found.append(f"missing {name} for this run's own chat")
    return found


def wait_for_events(
    client: PostHog,
    project_id: int,
    session_id: str,
    *,
    conversation_id: str,
    completed_reply: bool,
    typed: list[str],
    timeout: float = 150,
    pause: float = 3,
) -> tuple[list[dict], list[str]]:
    """Poll until nothing is missing or time is up. A contract break ends it at once."""
    deadline = time.monotonic() + timeout
    while True:
        events = stored_events(client, project_id, session_id)
        found = problems(
            events,
            conversation_id=conversation_id,
            completed_reply=completed_reply,
            typed=typed,
        )
        only_missing = all(line.startswith("missing ") for line in found)
        if not found or not only_missing or time.monotonic() > deadline:
            return events, found
        time.sleep(pause)
