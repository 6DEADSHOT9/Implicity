"""What the Stage 1 acceptance run needs from the event store.

It lives here because only the event source implementation may name PostHog (rule 6).
The run reads back the events a real browser sent and checks them against the contract.
"""

import json
import re
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Callable

from implicity_contracts.codec import SCHEMA
from implicity_engine.evidence import load_feature
from jsonschema import Draft202012Validator, FormatChecker

from implicity_api.modules.event_source import posthog

UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
EVENT = Draft202012Validator(
    {"$schema": SCHEMA["$schema"], "$defs": SCHEMA["$defs"], "$ref": "#/$defs/Event"},
    format_checker=FormatChecker(),
)
# The store adds these to what the browser sent; the contract describes the rest.
ADDED_BY_STORE = {"distinct_id", "token"}
# What the browser SDK generates for the person: a version 7 UUID, one per session.
DISTINCT_ID = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}"
)
# Documented store metadata: the only `$` properties allowed, each in its own shape.
STORE_METADATA = {
    "$ip": re.compile(r"[0-9a-fA-F:.]{3,45}"),
    "$sent_at": re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z"),
}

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
# A run's query key: named for the run before it exists, so it can be removed if its
# output is lost, limited to one project and to reading, and it expires.
MINT_QUERY_KEY = """
from datetime import timedelta
from django.utils import timezone
from posthog.models.personal_api_key import PersonalAPIKey
from posthog.models.utils import (
    generate_random_token_personal, hash_key_value, mask_key_value)

key = generate_random_token_personal()
PersonalAPIKey.objects.create(user=user, label=%r, scopes=%r, scoped_teams=[team.id],
    expires_at=timezone.now() + timedelta(hours=1),
    secure_value=hash_key_value(key), mask_value=mask_key_value(key))
print("ACCEPTANCE_KEY=" + key)
"""
EXISTING_ACCOUNT = """
from posthog.models import Team

team = Team.objects.get(id=%d)
user = team.organization.members.first()
"""
DELETE_KEY = """
from posthog.models.personal_api_key import PersonalAPIKey

PersonalAPIKey.objects.filter(label=%r).delete()
"""
COUNT_KEY = """
from posthog.models.personal_api_key import PersonalAPIKey

print("ACCEPTANCE_LEFT=" + str(PersonalAPIKey.objects.filter(label=%r).count()))
"""
SETUP_SCOPES = [
    "project:read", "project:write", "endpoint:read", "endpoint:write",
    "insight_variable:read", "insight_variable:write",
]  # fmt: skip
Compose = Callable[..., str]


# The event store's published port: its setting, its Compose service and the inner port.
PUBLISHED = {"POSTHOG_PORT": ("posthog-proxy", 8000)}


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


def managed_queries(values: dict[str, str], features: Path) -> dict[str, object]:
    """The saved queries setup registered, by name, as the event store holds them."""
    client = posthog.PostHog(
        f"http://127.0.0.1:{values.get('POSTHOG_PORT', '18000')}",
        values["POSTHOG_PERSONAL_API_KEY"],
    )
    project = int(values["POSTHOG_PROJECT_ID"])
    names = [load_feature(path).id for path in sorted(features.glob("*.yaml"))]
    saved = {
        name: client.get_endpoint(project, name)
        for name in [*names, posthog.SESSION_SUMMARIES]
    }
    return {name: (found or {}).get("query") for name, found in saved.items()}


@contextmanager
def scoped_query_client(compose: Compose, values: dict[str, str]):
    """A client holding a key that can only query, made now and deleted on the way out.

    The key is named for this run before it is made, limited to the project and to
    reading, and expires after an hour. It is removed whether the block passes, fails or
    raises, and
    whether or not minting returned anything. Only this run's own key is looked for, so
    runs that overlap never see each other's.
    """
    project = int(values["POSTHOG_PROJECT_ID"])
    label = f"acc-query-{uuid.uuid4().hex[:24]}"  # the store allows 40 characters
    base = f"http://127.0.0.1:{values.get('POSTHOG_PORT', '18000')}"
    try:
        out = _shell(
            compose,
            EXISTING_ACCOUNT % project + MINT_QUERY_KEY % (label, QUERY_SCOPES),
        )
        found = re.search(r"ACCEPTANCE_KEY=(\S+)", out)
        if not found:
            raise RuntimeError("the event store did not return the query key")
        yield posthog.PostHog(base, found[1]), project
    finally:
        _shell(compose, DELETE_KEY % label)
        left = re.search(r"ACCEPTANCE_LEFT=(\d+)", _shell(compose, COUNT_KEY % label))
        if left is None or int(left[1]):
            raise RuntimeError(
                "the acceptance query key was not removed from the store"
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
    # A completed answer's turn ends at the next action, which sends the summary.
    return names + ["answer_shown", "turn_summary"] * completed_reply


def _declared(meta: str, name: str) -> list[str]:
    found = re.search(rf'"?{name}"?\s*:\s*\[(.*?)\]', meta, re.S)
    return re.findall(r'"([^"]*)"', found[1]) if found else []


def load_vocabulary(directory: Path) -> dict[str, dict[str, list[str]]]:
    """What the registry declares per component: slots, default states and Commands.

    The schema checks only the form of these ids; the contract leaves the vocabulary to
    the registry. Slots come from the generated registry file, the rest from each
    entry's own meta, so nothing is copied by hand.
    """
    registry = directory / "contracts/generated/components/registry.json"
    catalogue = json.loads(registry.read_text())["catalogue"]
    vocabulary = {}
    for entry in catalogue:
        meta = (directory / "web/src/registry" / entry["name"] / "meta.ts").read_text()
        vocabulary[entry["name"]] = {
            "slots": list(entry["slots"]),
            "default_states": _declared(meta, "defaultStates"),
            "commands": _declared(meta, "commands"),
        }
    return vocabulary


def expectations(values: dict[str, str], directory: Path) -> dict:
    """What stored events are held to besides the contract: the project's own token, and
    the component and slot ids the registry declares."""
    return {
        "token": values.get("VITE_POSTHOG_API_KEY", ""),
        "vocabulary": load_vocabulary(directory),
    }


def problems(
    events: list[dict],
    *,
    conversation_id: str,
    completed_reply: bool,
    typed: list[str],
    token: str,
    vocabulary: dict[str, dict[str, list[str]]],
) -> list[str]:
    """What is wrong with the stored events; an empty list means they pass.

    Every event must be a known one with exactly the contract's fields, none may hold
    what was typed or read, and the flow's own events must all be there.
    """
    found = []
    people = {item["properties"].get("distinct_id") for item in events}
    if len(people) > 1:
        found.append(f"distinct_id is not one value for the session: {len(people)}")
    for item in events:
        event, sent = item["event"], item["properties"]
        if not token or sent.get("token") != token:
            found.append(f"{event}: token is not the project's own")
        who = sent.get("distinct_id")
        if not isinstance(who, str) or not DISTINCT_ID.fullmatch(who):
            found.append(f"{event}: distinct_id is not an SDK-generated id")
        component = sent.get("component")
        declared = vocabulary.get(component)
        if component is not None and declared is None:
            found.append(f"{event}: component {component!r} is not declared")
        elif declared is None:
            # The wrapper rejects a slot or default state with no component to own it.
            for field in ("slot", "default_state"):
                if field in sent:
                    found.append(f"{event}: {field} {sent[field]!r} has no component")
        else:
            for field, key in (("slot", "slots"), ("default_state", "default_states")):
                if sent.get(field) not in (None, *declared[key]):
                    found.append(
                        f"{event}: {field} {sent[field]!r} is not declared "
                        f"by {component}"
                    )
        if "command" in sent:
            allowed = (
                declared["commands"]
                if declared
                else [c for v in vocabulary.values() for c in v["commands"]]
            )
            # ShortcutChips may carry any declared built-in Command (docs/contracts.md).
            if component == "ShortcutChips":
                allowed = [c for v in vocabulary.values() for c in v["commands"]]
            if sent["command"] not in allowed:
                found.append(f"{event}: command {sent['command']!r} is not declared")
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
        for key, value in sent.items():
            if not key.startswith("$"):
                continue
            shape = STORE_METADATA.get(key)
            if shape is None:
                found.append(f"{event}: unexpected store property {key}")
            elif not isinstance(value, str) or not shape.fullmatch(value):
                found.append(f"{event}: store property {key} is not shaped like one")
        text = repr(sent)
        found += [f"{event} holds {word!r}" for word in typed if word in text]
    seen = {
        (item["event"], item["properties"].get("conversation_id")) for item in events
    }
    for name in dict.fromkeys(expected_events(completed_reply)):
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
    token: str,
    vocabulary: dict[str, dict[str, list[str]]],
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
            token=token,
            vocabulary=vocabulary,
        )
        only_missing = all(line.startswith("missing ") for line in found)
        if not found or not only_missing or time.monotonic() > deadline:
            return events, found
        time.sleep(pause)
