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


TYPING = {"composing_time": 1.2, "mean_key_gap": 0.1, "key_gap_spread": 0.0}
TYPING |= {"burst_count": 1, "pause_count": 0, "backspace_rate": 0}
READING = {"time_on_answer": 2.5, "furthest_point": 1, "scroll_backs": 0}
READING |= {"time_before_next_action": 3.1}
POINTER = {"distance_travelled": 10, "hesitations": 0, "misses_on_small_targets": 0}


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
        summary = copy.deepcopy(SAMPLE["message_sent"])
        for gone in ("attachment_count", "length_bucket"):
            summary.pop(gone)
        summary |= {"name": "turn_summary", "typing": TYPING, "reading": READING}
        summary |= {"pointer": POINTER}
        events.append({"event": "turn_summary", "properties": summary})
    return events


REPOSITORY = Path(__file__).resolve().parents[2]
VOCABULARY = acceptance.load_vocabulary(REPOSITORY)
TOKEN = "phc_test"  # the fixture's project token; real ones are never committed


def check(events, reply=False, token=TOKEN):
    return acceptance.problems(
        events,
        conversation_id=CHAT,
        completed_reply=reply,
        typed=TYPED,
        token=token,
        vocabulary=VOCABULARY,
    )


def test_a_real_flow_passes_with_and_without_a_completed_reply():
    assert check(flow()) == []
    assert check(flow(reply=True), reply=True) == []


def test_a_completed_reply_must_be_followed_by_its_answer_shown_event():
    assert check(flow(), reply=True) == [
        "missing answer_shown for this run's own chat",
        "missing turn_summary for this run's own chat",
    ]


def test_a_completed_turn_without_its_own_summary_fails():
    events = [e for e in flow(reply=True) if e["event"] != "turn_summary"]
    assert check(events, reply=True) == ["missing turn_summary for this run's own chat"]
    other = flow(reply=True)
    other[-1]["properties"]["conversation_id"] = "269f5216-50cf-4492-ba8f-5e839c8264fc"
    assert check(other, reply=True) == ["missing turn_summary for this run's own chat"]


@pytest.mark.parametrize(
    "extra",
    [
        {"$review_filename": "walrus-ledger.txt"},  # a file name under a $ property
        {"$review_key": "a"},  # a raw key
        {"$set": {"text": "Remember zebra-quartz-7741"}},  # typed text, nested
    ],
)
def test_a_dollar_property_is_not_a_hiding_place(extra):
    events = flow()
    events[2]["properties"].update(extra)
    found = check(events)
    assert found and any("store property" in line or "holds" in line for line in found)


def test_only_the_documented_store_metadata_passes_and_it_must_look_right():
    assert check(flow()) == []  # $ip and $sent_at, as the store adds them
    events = flow()
    events[2]["properties"]["$ip"] = "zebra-quartz-7741"
    assert any("$ip" in line for line in check(events))
    events = flow()
    events[2]["properties"]["$sent_at"] = "not a time"
    assert any("$sent_at" in line for line in check(events))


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
        token=TOKEN,
        vocabulary=VOCABULARY,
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
        token=TOKEN,
        vocabulary=VOCABULARY,
        timeout=0,
        pause=0,
    )
    assert found == ["missing message_sent for this run's own chat"]


class Shell:
    """The event store's own Python shell, reduced to the personal keys it holds."""

    def __init__(self, keys=("k0", "k1"), delete_works=True, fail_after_create=False,
                 lose_output=False):  # fmt: skip
        self.keys = list(keys)  # (label) for each key
        self.scripts, self.delete_works = [], delete_works
        self.fail_after_create, self.lose_output = fail_after_create, lose_output

    def __call__(self, *args, input=""):
        self.scripts.append(input)
        label = re.search(r"label='(.*?)'", input)
        if "objects.create" in input:
            self.keys.append(label[1])
            if self.fail_after_create:
                raise RuntimeError("the shell died after writing the key")
            return "" if self.lose_output else "ACCEPTANCE_KEY=phx_secret\n"
        if "ACCEPTANCE_LEFT" in input:
            return f"ACCEPTANCE_LEFT={self.keys.count(label[1])}\n"
        if "objects.filter(label" in input:
            if self.delete_works:
                self.keys = [k for k in self.keys if k != label[1]]
            return ""
        return "ACCEPTANCE_KEYS=" + ",".join(sorted(self.keys)) + "\n"


VALUES = {"POSTHOG_PROJECT_ID": "7", "POSTHOG_PORT": "18999"}


def test_a_query_only_key_is_made_for_the_run_and_deleted_after_it_passes():
    shell = Shell()
    with acceptance.scoped_query_client(shell, VALUES) as (client, project):
        # The label column holds 40 characters; the live store refused a longer one.
        assert len(shell.keys) == 3 and shell.keys[-1].startswith("acc-query-")
        assert len(shell.keys[-1]) <= 40
        assert project == 7 and client.base_url == "http://127.0.0.1:18999"
    assert shell.keys == ["k0", "k1"]


def test_the_key_expires_and_is_scoped_to_the_project_and_to_querying():
    shell = Shell()
    with acceptance.scoped_query_client(shell, VALUES):
        pass
    mint = next(s for s in shell.scripts if "objects.create" in s)
    assert "scopes=['query:read']" in mint
    assert "scoped_teams=[team.id]" in mint
    assert "expires_at=" in mint and "timedelta" in mint


def test_the_key_is_deleted_when_the_run_fails():
    shell = Shell()
    with pytest.raises(ZeroDivisionError):
        with acceptance.scoped_query_client(shell, VALUES):
            1 / 0
    assert shell.keys == ["k0", "k1"]


@pytest.mark.parametrize("failure", ["fail_after_create", "lose_output"])
def test_a_mint_that_fails_or_loses_its_output_still_leaves_no_key(failure):
    shell = Shell(**{failure: True})
    with pytest.raises((RuntimeError, TypeError)):
        with acceptance.scoped_query_client(shell, VALUES):
            pass
    assert shell.keys == ["k0", "k1"]


def test_a_key_that_cannot_be_deleted_is_an_error_not_a_silent_leftover():
    shell = Shell(delete_works=False)
    with pytest.raises(RuntimeError, match="was not removed"):
        with acceptance.scoped_query_client(shell, VALUES):
            pass


def test_overlapping_runs_each_remove_only_their_own_key_without_false_leaks():
    shell = Shell()
    with acceptance.scoped_query_client(shell, VALUES):
        with acceptance.scoped_query_client(shell, VALUES):
            assert len(shell.keys) == 4
        assert (
            len(shell.keys) == 3
        )  # the inner run left, the outer run's key is still there
    assert shell.keys == ["k0", "k1"]


@pytest.mark.parametrize(
    "hidden",
    ["walrus-ledger-5528.txt", "api_key=sk-live-abc123", "Remember zebra-quartz-7741"],
)
def test_a_file_name_or_key_cannot_hide_in_the_distinct_id(hidden):
    events = flow()
    events[2]["properties"]["distinct_id"] = hidden
    assert any("distinct_id" in line for line in check(events))


def test_every_event_of_a_session_has_the_one_sdk_generated_distinct_id():
    events = flow()
    other = "01a227ee-a810-7dd2-b549-599b5f642212"
    events[2]["properties"]["distinct_id"] = other  # a well-formed id, but a second one
    assert any("distinct_id" in line for line in check(events))


@pytest.mark.parametrize("token", ["phc_other", "", None])
def test_the_token_must_be_the_projects_own(token):
    events = flow()
    assert any("token" in line for line in check(events, token="phc_wrong"))
    events[1]["properties"]["token"] = token
    assert any("token" in line for line in check(events))


def test_a_component_or_slot_the_registry_does_not_declare_fails():
    shown = copy.deepcopy(SAMPLE["component_shown"])
    declared = [{"event": "component_shown", "properties": shown}]
    assert check(flow() + declared) == []  # AppShell is declared
    for component, slot in (("Bogus", None), ("AppShell", "nope")):
        bad = copy.deepcopy(SAMPLE["component_seen"])
        bad["component"] = component
        if slot:
            bad["slot"] = slot
        found = check(flow() + [{"event": "component_seen", "properties": bad}])
        assert any("declare" in line for line in found), found
    good = copy.deepcopy(SAMPLE["component_seen"])
    good |= {"component": "AppShell", "slot": "main"}
    assert check(flow() + [{"event": "component_seen", "properties": good}]) == []


def test_a_default_state_or_command_the_component_does_not_declare_fails():
    shown = copy.deepcopy(SAMPLE["component_shown"])
    assert check(flow() + [{"event": "component_shown", "properties": shown}]) == []
    for state in ("bogus", "zebra-quartz-7741"):
        bad = copy.deepcopy(shown) | {"default_state": state}
        found = check(flow() + [{"event": "component_shown", "properties": bad}])
        assert any("default_state" in line and "declare" in line for line in found)
    # Commands: ShortcutChips declares copy_answer; nothing declares launch_missiles.
    sent = copy.deepcopy(SAMPLE["message_sent"]) | {"command": "copy_answer"}
    sent |= {"component": "ShortcutChips"}
    assert check(flow() + [{"event": "message_sent", "properties": sent}]) == []
    sent["command"] = "launch_missiles"
    found = check(flow() + [{"event": "message_sent", "properties": sent}])
    assert any("command" in line and "declare" in line for line in found)


def test_the_vocabulary_comes_from_the_registry_not_a_list_in_the_check():
    assert "AppShell" in VOCABULARY and "main" in VOCABULARY["AppShell"]["slots"]
    assert "copy_answer" in VOCABULARY["ShortcutChips"]["commands"]
    assert VOCABULARY["Nudge"]["default_states"] == ["prompt"]


def test_a_slot_or_default_state_with_no_owning_component_fails():
    # The capture wrapper rejects these (web/src/registry/capture.tsx), so the check must.
    ownerless = copy.deepcopy(SAMPLE["message_sent"])
    for field, value in (("slot", "private_report"), ("default_state", "default")):
        bad = ownerless | {field: value}
        found = check(flow() + [{"event": "message_sent", "properties": bad}])
        assert any(field in line and "no component" in line for line in found), found
    unknown = ownerless | {"slot": "main", "component": "Bogus"}
    found = check(flow() + [{"event": "message_sent", "properties": unknown}])
    assert any("Bogus" in line for line in found)
    declared = copy.deepcopy(SAMPLE["component_seen"]) | {"slot": "main"}
    declared |= {"component": "AppShell"}
    assert check(flow() + [{"event": "component_seen", "properties": declared}]) == []
