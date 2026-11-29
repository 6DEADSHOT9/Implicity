"""What the Stage 1 acceptance run needs from the event store.

It lives here because only the event source implementation may name PostHog (rule 6).
The run reads back the events a real browser sent and checks them against the contract.
"""

import json
import re
import time
from contextlib import contextmanager
from typing import Callable

from implicity_contracts.codec import SCHEMA
from jsonschema import Draft202012Validator, FormatChecker

from implicity_api.modules.event_source import posthog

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
made = PersonalAPIKey.objects.create(user=user, team=team, label=%r, scopes=%r,
    secure_value=hash_key_value(key), mask_value=mask_key_value(key))
print("ACCEPTANCE_KEY=" + key)
print("ACCEPTANCE_KEY_ID=" + str(made.id))
"""
EXISTING_ACCOUNT = """
from posthog.models import Team

team = Team.objects.get(id=%d)
user = team.organization.members.first()
"""
LIST_KEYS = """
from posthog.models.personal_api_key import PersonalAPIKey

ids = sorted(str(i) for i in PersonalAPIKey.objects.values_list("id", flat=True))
print("ACCEPTANCE_KEYS=" + ",".join(ids))
"""
DELETE_KEY = """
from posthog.models.personal_api_key import PersonalAPIKey

PersonalAPIKey.objects.filter(id=%r).delete()
"""
SETUP_SCOPES = [
    "project:read", "project:write", "endpoint:read", "endpoint:write",
    "insight_variable:read", "insight_variable:write",
]  # fmt: skip
Compose = Callable[..., str]


def port_setting(port: int) -> dict[str, str]:
    return {"POSTHOG_PORT": str(port)}


def _shell(compose: Compose, script: str) -> str:
    return compose(
        "exec", "-T", "posthog", "python", "manage.py", "shell", input=script
    )


def new_account_with_key(compose: Compose, scopes: list[str]) -> dict:
    """The one-time account and personal key a person makes in the store's own UI.

    Only for a stack this run created, where the key is the one setup needs. `compose`
    runs a Compose command and returns its output. Returns the .env entry for the key.
    """
    out = _shell(compose, ACCOUNT + MINT_KEY % ("Acceptance setup", scopes))
    return {"POSTHOG_PERSONAL_API_KEY": re.search(r"ACCEPTANCE_KEY=(\S+)", out)[1]}


def key_ids(compose: Compose) -> list[str]:
    out = _shell(compose, LIST_KEYS)
    return [i for i in re.search(r"ACCEPTANCE_KEYS=(\S*)", out)[1].split(",") if i]


@contextmanager
def scoped_query_client(compose: Compose, values: dict[str, str]):
    """A client holding a key that can only query, made now and deleted on the way out.

    On any stack, one this run made or a reused one: the key is created for the run and
    deleted before it ends, whether the block passes, fails or raises. The stack must
    end with exactly the keys it started with, and a leftover key is an error.
    """
    project = int(values["POSTHOG_PROJECT_ID"])
    before = key_ids(compose)
    out = _shell(
        compose,
        EXISTING_ACCOUNT % project + MINT_KEY % ("Acceptance query", QUERY_SCOPES),
    )
    key = re.search(r"ACCEPTANCE_KEY=(\S+)", out)[1]
    made = re.search(r"ACCEPTANCE_KEY_ID=(\S+)", out)[1]
    base = f"http://127.0.0.1:{values.get('POSTHOG_PORT', '18000')}"
    try:
        yield posthog.PostHog(base, key), project
    finally:
        _shell(compose, DELETE_KEY % made)
        if key_ids(compose) != before:
            raise RuntimeError(
                "the acceptance query key was not removed from the stack"
            )


def stored_events(
    client: posthog.PostHog, project_id: int, session_id: str
) -> list[dict]:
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
    client: posthog.PostHog,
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
