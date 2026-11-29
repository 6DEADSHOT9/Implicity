import copy
import json
import re
from pathlib import Path

import pytest
from implicity_api.modules.event_source import acceptance

SAMPLE = json.loads(
    (Path(__file__).parent / "fixtures" / "stored_events.json").read_text()
)
CHAT = "bfea71ba-eca0-43b1-a207-a1da92409f24"
SESSION = SAMPLE["session_started"]["session_id"]
TYPED = ["zebra-quartz-7741"]


def flow(*, reply=False):
    """Events a real browser stored for one chat, taken from a real run."""
    events = []
    for name in ("session_started", "conversation_started", "message_sent"):
        properties = copy.deepcopy(SAMPLE[name])
        if "conversation_id" in properties:
            properties["conversation_id"] = CHAT
        events.append({"event": name, "properties": properties})
    if reply:
        shown = copy.deepcopy(SAMPLE["message_sent"])
        shown |= {"name": "answer_shown", "has_code": False, "has_table": False}
        shown |= {"has_reasoning": False}
        shown.pop("attachment_count")
        events.append({"event": "answer_shown", "properties": shown})
    return events


def check(events, reply=False):
    return acceptance.problems(
        events, conversation_id=CHAT, completed_reply=reply, typed=TYPED
    )


def test_a_real_flow_passes_with_and_without_a_completed_reply():
    assert check(flow()) == []
    assert check(flow(reply=True), reply=True) == []


def test_a_completed_reply_must_be_followed_by_its_answer_shown_event():
    assert check(flow(), reply=True) == ["missing answer_shown for this run's own chat"]


def test_another_chats_events_do_not_stand_in_for_this_ones():
    events = flow()
    events[2]["properties"]["conversation_id"] = "269f5216-50cf-4492-ba8f-5e839c8264fc"
    assert check(events) == ["missing message_sent for this run's own chat"]


@pytest.mark.parametrize(
    "extra",
    [
        {"text": "Remember zebra-quartz-7741"},  # message text
        {"file_name": "walrus-ledger.txt"},  # a file name
        {"key": "a"},  # a raw key
    ],
)
def test_an_event_with_a_field_the_contract_does_not_have_fails(extra):
    events = flow()
    events[2]["properties"].update(extra)
    found = check(events)
    assert found and "message_sent" in found[0]


def test_an_unknown_event_fails():
    events = flow()
    events.append(
        {
            "event": "key_pressed",
            "properties": {**events[2]["properties"], "name": "key_pressed"},
        }
    )
    assert any(line.startswith("key_pressed") for line in check(events))


def test_what_was_typed_fails_even_inside_a_field_the_contract_allows():
    events = flow()
    events[0]["properties"] |= {}
    seen = copy.deepcopy(SAMPLE["component_seen"])
    seen["component"] = "zebra-quartz-7741"
    events.append({"event": "component_seen", "properties": seen})
    assert any("holds 'zebra-quartz-7741'" in line for line in check(events))


class Store:
    def __init__(self, rows):
        self.rows, self.asked = rows, []

    def request(self, method, path, body=None, **kwargs):
        self.asked.append(body["query"]["query"])
        return {
            "results": [[e["event"], json.dumps(e["properties"])] for e in self.rows]
        }


def test_events_are_read_for_the_runs_own_session_only():
    store = Store(flow())
    events = acceptance.stored_events(store, 1, SESSION)
    assert [e["event"] for e in events][0] == "session_started"
    assert f"properties.session_id = '{SESSION}'" in store.asked[0]
    with pytest.raises(ValueError):
        acceptance.stored_events(store, 1, "x' OR 1=1 --")


def test_waiting_ends_at_once_on_a_contract_break_and_at_the_deadline_when_missing():
    broken = flow()
    broken[2]["properties"]["text"] = "hello"
    _, found = acceptance.wait_for_events(
        Store(broken),
        1,
        SESSION,
        conversation_id=CHAT,
        completed_reply=False,
        typed=TYPED,
        timeout=60,
        pause=60,
    )
    assert found and not found[0].startswith("missing")
    _, found = acceptance.wait_for_events(
        Store(flow()[:2]),
        1,
        SESSION,
        conversation_id=CHAT,
        completed_reply=False,
        typed=TYPED,
        timeout=0,
        pause=0,
    )
    assert found == ["missing message_sent for this run's own chat"]


class Shell:
    """The event store's own Python shell, reduced to the personal keys it holds."""

    def __init__(self, keys=("k0", "k1"), delete_works=True):
        self.keys, self.scopes, self.delete_works = list(keys), [], delete_works
        self.counter = 0

    def __call__(self, *args, input=""):
        if "objects.create" in input:
            self.counter += 1
            self.keys.append(f"made{self.counter}")
            self.scopes.append(
                re.search(r"scopes=(\[.*?\])", input.replace("\n", " "))[1]
            )
            return f"ACCEPTANCE_KEY=phx_secret\nACCEPTANCE_KEY_ID=made{self.counter}\n"
        if "objects.filter" in input:
            if self.delete_works:
                self.keys.remove(re.search(r"id='(.*?)'", input)[1])
            return ""
        return "ACCEPTANCE_KEYS=" + ",".join(sorted(self.keys)) + "\n"


VALUES = {"POSTHOG_PROJECT_ID": "7", "POSTHOG_PORT": "18999"}


def test_a_query_only_key_is_made_for_the_run_and_deleted_after_it_passes():
    shell = Shell()
    with acceptance.scoped_query_client(shell, VALUES) as (client, project):
        assert shell.keys == ["k0", "k1", "made1"]
        assert project == 7 and client.base_url == "http://127.0.0.1:18999"
    assert shell.keys == ["k0", "k1"]
    assert shell.scopes == ["['query:read']"]


def test_the_key_is_deleted_when_the_run_fails():
    shell = Shell()
    with pytest.raises(ZeroDivisionError):
        with acceptance.scoped_query_client(shell, VALUES):
            1 / 0
    assert shell.keys == ["k0", "k1"]


def test_a_key_that_cannot_be_deleted_is_an_error_not_a_silent_leftover():
    shell = Shell(delete_works=False)
    with pytest.raises(RuntimeError, match="was not removed"):
        with acceptance.scoped_query_client(shell, VALUES):
            pass
