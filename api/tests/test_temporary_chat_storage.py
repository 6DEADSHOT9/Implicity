"""A temporary chat leaves nothing behind: not in a backup, not after a racing send.

The overlap tests run on SQLite always, and on PostgreSQL when
IMPLICITY_TEST_POSTGRES_URL is set (make postgres-storage-check starts one).
"""

import os
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from implicity_api.backup import backup_database
from implicity_api.models.app import Conversation, Message, MessageSpec
from implicity_api.models.memory import Consent
from implicity_api.models.metadata import METADATA
from implicity_api.modules.app import (
    attach_message_spec,
    discard_expired_temporary_chats,
    save_message_spec,
)
from implicity_api.modules.app.chat import (
    create_conversation,
    delete_temporary_conversation,
    save_message,
)
from implicity_api.persistence import create_store
from sqlalchemy import create_engine, event
from test_chat_api import SESSION_ID

SPEC = {
    "registry_version": 2,
    "root": "card",
    "elements": {"card": {"type": "Card", "props": {"title": "Private card"}}},
}


def make_stores(path: Path):
    bind = create_engine(f"sqlite:///{path}")
    for metadata in METADATA.values():
        metadata.create_all(bind)
    return bind, create_store("app", bind), create_store("memory", bind)


def talk(app_store, conversation, text):
    save_message(app_store, conversation.id, SESSION_ID, "user", text)
    answer = save_message(app_store, conversation.id, SESSION_ID, "assistant", text)
    spec_id = save_message_spec(SPEC, app_store)
    attach_message_spec(answer.id, spec_id, app_store)


def test_a_backup_taken_with_a_temporary_chat_open_restores_without_it(tmp_path):
    live = tmp_path / "live.db"
    _, app_store, memory_store = make_stores(live)
    ordinary = create_conversation(app_store)
    temporary = create_conversation(app_store, temporary=True)
    talk(app_store, ordinary, "ordinary words")
    talk(app_store, temporary, "temporary words")
    memory_store.put(
        Consent(
            id="onboarding",
            session_id=None,
            data={"memory": True, "deleted_drafts": False, "state_inference": True},
        )
    )

    snapshot = backup_database(live, tmp_path / "backups", date(2026, 6, 1))

    # The live chat is untouched: the person is still in it.
    assert app_store.get(Conversation, temporary.id) is not None
    # Restoring is opening the snapshot as the database.
    _, restored_app, restored_memory = make_stores(snapshot)
    assert [row.id for row in restored_app.list(Conversation)] == [ordinary.id]
    assert {row.data["content"] for row in restored_app.list(Message)} == {
        "ordinary words"
    }
    assert len(restored_app.list(MessageSpec)) == 1
    assert restored_memory.get(Consent, "onboarding").data["deleted_drafts"] is False
    # Deleted rows must not linger in the file's free pages either.
    raw = snapshot.read_bytes()
    assert b"temporary words" not in raw and b"Private card" in raw


@pytest.mark.parametrize("how", ["leave", "expiry"])
def test_a_later_backup_holds_none_of_a_temporary_chat_that_is_already_gone(
    tmp_path, how
):
    live = tmp_path / "live.db"
    bind = create_engine(f"sqlite:///{live}")

    @event.listens_for(bind, "connect")
    def overwrite_nothing(connection, _record):
        # SQLite's default: deleted pages keep their bytes until the file is rebuilt.
        connection.execute("PRAGMA secure_delete = OFF")

    for metadata in METADATA.values():
        metadata.create_all(bind)
    app_store, memory_store = create_store("app", bind), create_store("memory", bind)
    ordinary = create_conversation(app_store)
    temporary = create_conversation(app_store, temporary=True)
    talk(app_store, ordinary, "ordinary words")
    talk(app_store, temporary, "temporary words")
    memory_store.put(
        Consent(
            id="onboarding",
            session_id=None,
            data={"memory": True, "deleted_drafts": True, "state_inference": False},
        )
    )
    if how == "leave":
        assert delete_temporary_conversation(app_store, temporary.id)
    else:
        later = datetime.now(timezone.utc) + timedelta(days=2)
        assert discard_expired_temporary_chats(app_store, later) == 1
    assert app_store.get(Conversation, temporary.id) is None
    # The rows are gone from the live file, but its free pages still carry the bytes.
    bind.dispose()
    assert b"temporary words" in live.read_bytes()

    snapshot = backup_database(live, tmp_path / "backups", date(2026, 6, 2))

    raw = snapshot.read_bytes()
    assert b"temporary words" not in raw and b"Private card" in raw
    _, restored_app, restored_memory = make_stores(snapshot)
    assert [row.id for row in restored_app.list(Conversation)] == [ordinary.id]
    assert {row.data["content"] for row in restored_app.list(Message)} == {
        "ordinary words"
    }
    assert len(restored_app.list(MessageSpec)) == 1
    assert restored_memory.get(Consent, "onboarding").data["state_inference"] is False


def test_a_backup_of_a_database_without_chats_is_still_taken(tmp_path):
    live = tmp_path / "plain.db"
    with create_engine(f"sqlite:///{live}").begin() as connection:
        connection.exec_driver_sql("CREATE TABLE saved (value TEXT)")
        connection.exec_driver_sql("INSERT INTO saved VALUES ('kept')")
    snapshot = backup_database(live, tmp_path / "backups", date(2026, 6, 1))
    with create_engine(f"sqlite:///{snapshot}").connect() as connection:
        assert connection.exec_driver_sql("SELECT value FROM saved").all() == [
            ("kept",)
        ]


POSTGRES = os.getenv("IMPLICITY_TEST_POSTGRES_URL")


@pytest.fixture(
    params=[
        "sqlite",
        pytest.param(
            "postgres",
            marks=pytest.mark.skipif(not POSTGRES, reason="no PostgreSQL configured"),
        ),
    ]
)
def stores(request, tmp_path):
    """(engine, app store, memory store) on a fresh database of each kind."""
    if request.param == "sqlite":
        yield make_stores(tmp_path / "chat.db")
        return
    bind = create_engine(POSTGRES)
    for metadata in METADATA.values():
        metadata.drop_all(bind)
        metadata.create_all(bind)
    yield bind, create_store("app", bind), create_store("memory", bind)
    for metadata in METADATA.values():
        metadata.drop_all(bind)
    bind.dispose()


class LeavesDuringSend:
    """Runs `leave` once, after the send has looked its chat up and before it writes."""

    def __init__(self, real, leave):
        self.real, self.leave, self.left = real, leave, False

    def __getattr__(self, name):
        return getattr(self.real, name)

    def get(self, model, row_id):
        found = self.real.get(model, row_id)
        if model is Conversation and not self.left:
            self.left = True
            self.leave()
        return found


def leave_by_hand(app_store, conversation):
    return lambda: delete_temporary_conversation(app_store, conversation.id)


def leave_by_daily_cleanup(app_store):
    later = datetime.now(timezone.utc) + timedelta(days=2)
    return lambda: discard_expired_temporary_chats(app_store, later)


def test_an_ordinary_send_stores_its_message_and_marker(stores):
    _, app_store, _ = stores
    temporary = create_conversation(app_store, temporary=True)
    ordinary = create_conversation(app_store)
    marked = save_message(app_store, temporary.id, SESSION_ID, "user", "a")
    plain = save_message(app_store, ordinary.id, SESSION_ID, "user", "b")
    assert marked.data["temporary"] is True
    assert "temporary" not in plain.data
    assert {row.data["content"] for row in app_store.list(Message)} == {"a", "b"}


@pytest.mark.parametrize("how", ["leave", "daily cleanup"])
def test_a_send_after_the_chat_was_left_leaves_no_message(stores, how):
    _, app_store, _ = stores
    conversation = create_conversation(app_store, temporary=True)
    leave = (
        leave_by_hand(app_store, conversation)
        if how == "leave"
        else leave_by_daily_cleanup(app_store)
    )
    racing = LeavesDuringSend(app_store, leave)
    with pytest.raises(ValueError, match="Conversation does not exist"):
        save_message(racing, conversation.id, SESSION_ID, "user", "too late")
    assert racing.left
    assert app_store.list(Conversation) == []
    assert app_store.list(Message) == []


def test_attaching_a_spec_after_the_chat_was_left_leaves_no_spec_attached(stores):
    _, app_store, _ = stores
    conversation = create_conversation(app_store, temporary=True)
    answer = save_message(app_store, conversation.id, SESSION_ID, "assistant", "a")
    spec_id = save_message_spec(SPEC, app_store)
    delete_temporary_conversation(app_store, conversation.id)
    with pytest.raises(ValueError, match="Message does not exist"):
        attach_message_spec(answer.id, spec_id, app_store)
    assert [spec.session_id for spec in app_store.list(MessageSpec)] == [None]


class Overlap:
    """Holds one operation mid-transaction while another runs, then lets it finish."""

    def __init__(self, bind, when):
        self.reached, self.release, self.thread = (
            threading.Event(),
            threading.Event(),
            None,
        )
        self.errors = {}

        @event.listens_for(bind, "before_cursor_execute")
        def pause(_connection, _cursor, statement, *_rest):
            if (
                threading.current_thread() is self.thread
                and when(statement.upper())
                and not self.reached.is_set()
            ):
                self.reached.set()
                assert self.release.wait(10), "the held operation was never released"

    def run(self, held, intruder):
        def call(name, operation):
            try:
                operation()
            except Exception as error:  # the outcome is judged by what is stored
                self.errors[name] = error

        first = threading.Thread(target=call, args=("held", held))
        self.thread = first
        first.start()
        assert self.reached.wait(10), "the held operation never reached its pause"
        second = threading.Thread(target=call, args=("intruder", intruder))
        second.start()
        # The intruder finishes untouched, or is blocked on the held operation's lock
        # (PostgreSQL); only then is the held operation let go.
        second.join(1.0)
        self.blocked = second.is_alive()
        self.release.set()
        first.join(20)
        second.join(20)
        assert not first.is_alive() and not second.is_alive(), "deadlock"
        return self.errors


def leave_or_cleanup(how, app_store, conversation):
    return (
        leave_by_hand(app_store, conversation)
        if how == "leave"
        else leave_by_daily_cleanup(app_store)
    )


def nothing_left(app_store):
    assert app_store.list(Conversation) == []
    assert app_store.list(Message) == []
    # A spec nobody can reach, but still claimed by a deleted message, is the leak.
    assert [spec.session_id for spec in app_store.list(MessageSpec)] == [None] * len(
        app_store.list(MessageSpec)
    )


@pytest.mark.parametrize("how", ["leave", "daily cleanup"])
def test_a_send_overlapping_a_leave_leaves_no_message(stores, how):
    bind, app_store, _ = stores
    conversation = create_conversation(app_store, temporary=True)
    overlap = Overlap(
        bind, lambda statement: statement.startswith("INSERT INTO MESSAGES")
    )
    errors = overlap.run(
        lambda: save_message(app_store, conversation.id, SESSION_ID, "user", "x"),
        leave_or_cleanup(how, app_store, conversation),
    )
    assert "intruder" not in errors
    assert isinstance(errors.get("held", ValueError()), ValueError)
    nothing_left(app_store)


@pytest.mark.parametrize("how", ["leave", "daily cleanup"])
def test_an_attach_overlapping_a_leave_leaves_no_claimed_spec(stores, how):
    bind, app_store, _ = stores
    conversation = create_conversation(app_store, temporary=True)
    answer = save_message(app_store, conversation.id, SESSION_ID, "assistant", "a")
    spec_id = save_message_spec(SPEC, app_store)
    overlap = Overlap(
        bind, lambda statement: statement.startswith("UPDATE MESSAGE_SPECS")
    )
    errors = overlap.run(
        lambda: attach_message_spec(answer.id, spec_id, app_store),
        leave_or_cleanup(how, app_store, conversation),
    )
    assert "intruder" not in errors
    nothing_left(app_store)


# Where the leave is held while an attach runs: before it reads its messages, and after
# the read but before it deletes their specs (the window the messages' lock closes).
@pytest.mark.parametrize(
    "held_at", ["SELECT MESSAGES.DATA", "DELETE FROM MESSAGE_SPECS"]
)
@pytest.mark.parametrize("how", ["leave", "daily cleanup"])
def test_a_leave_overlapping_an_attach_leaves_no_claimed_spec(stores, how, held_at):
    bind, app_store, _ = stores
    conversation = create_conversation(app_store, temporary=True)
    answer = save_message(app_store, conversation.id, SESSION_ID, "assistant", "a")
    spec_id = save_message_spec(SPEC, app_store)
    overlap = Overlap(bind, lambda statement: statement.startswith(held_at))
    errors = overlap.run(
        leave_or_cleanup(how, app_store, conversation),
        lambda: attach_message_spec(answer.id, spec_id, app_store),
    )
    assert "held" not in errors
    nothing_left(app_store)


@pytest.mark.parametrize("how", ["leave", "daily cleanup"])
def test_a_send_during_the_last_step_of_a_leave_leaves_no_message(stores, how):
    bind, app_store, _ = stores
    conversation = create_conversation(app_store, temporary=True)
    overlap = Overlap(
        bind, lambda statement: statement.startswith("DELETE FROM CONVERSATIONS")
    )
    errors = overlap.run(
        leave_or_cleanup(how, app_store, conversation),
        lambda: save_message(app_store, conversation.id, SESSION_ID, "user", "x"),
    )
    assert "held" not in errors
    assert isinstance(errors.get("intruder", ValueError()), ValueError)
    nothing_left(app_store)


def test_overlapping_leaves_never_lose_the_hermes_ids(stores):
    """Two leaves of one chat, and a retry, in any order: no id is lost."""
    from implicity_api.models.agent import AgentSession, PendingDeletion
    from implicity_api.modules.agent import HermesAgent

    bind, _, _ = stores
    agent_store = create_store("agent", bind)
    # Nothing listens here, so Hermes confirms nothing and every id must stay.
    agent = HermesAgent(agent_store, "http://127.0.0.1:9", "test-key")
    ids = [f"550e8400-e29b-41d4-a716-4466554409{n:02d}" for n in range(12)]
    for conversation_id in ids:
        agent_store.put(
            AgentSession(
                id=conversation_id,
                session_id=conversation_id,
                data={"hermes_session_ids": [f"hermes-{conversation_id}"]},
                instructions=None,
            )
        )
    failures = []

    def worker(action, barrier):
        for conversation_id in ids:
            barrier.wait()
            try:
                action(conversation_id)
            except Exception as error:  # a lost race is a failure here
                failures.append(error)

    barrier = threading.Barrier(3)
    threads = [
        threading.Thread(target=worker, args=(agent.delete_conversation, barrier)),
        threading.Thread(target=worker, args=(agent.delete_conversation, barrier)),
        threading.Thread(
            target=worker,
            args=(lambda _id: agent.retry_pending_deletions(), barrier),
        ),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=120)
    assert failures == []
    for conversation_id in ids:
        assert agent_store.get(AgentSession, conversation_id) is None
        pending = agent_store.get(PendingDeletion, conversation_id)
        assert pending is not None
        assert pending.data == {"hermes_session_ids": [f"hermes-{conversation_id}"]}


def pending_row(bind, ids):
    from implicity_api.models.agent import PendingDeletion

    store = create_store("agent", bind)
    conversation_id = "550e8400-e29b-41d4-a716-446655441000"
    store.put(
        PendingDeletion(
            id=conversation_id,
            session_id=None,
            data={"hermes_session_ids": ids},
        )
    )
    return store, conversation_id


def add_session_id(store, conversation_id, new):
    from implicity_api.models.agent import PendingDeletion

    return store.update(
        PendingDeletion,
        conversation_id,
        lambda row: setattr(
            row, "data", {"hermes_session_ids": [*row.data["hermes_session_ids"], new]}
        ),
    )


def test_a_pending_record_that_changed_since_it_was_read_is_not_deleted(stores):
    from implicity_api.models.agent import PendingDeletion

    bind, _, _ = stores
    store, conversation_id = pending_row(bind, ["a"])
    read = store.get(PendingDeletion, conversation_id).data
    add_session_id(store, conversation_id, "b")
    assert store.delete(PendingDeletion, conversation_id, expected=read) is None
    assert store.get(PendingDeletion, conversation_id).data == {
        "hermes_session_ids": ["a", "b"]
    }
    # Unchanged since it was read, it goes.
    current = store.get(PendingDeletion, conversation_id).data
    assert store.delete(PendingDeletion, conversation_id, expected=current) == current
    assert store.get(PendingDeletion, conversation_id) is None


def test_an_id_written_just_before_the_delete_statement_is_not_lost(tmp_path):
    """SQLite takes no row lock, so the delete itself must check what it deletes."""
    from implicity_api.models.agent import PendingDeletion
    from sqlalchemy import event

    bind, _, _ = make_stores(tmp_path / "race.db")
    store, conversation_id = pending_row(bind, ["a"])
    other = create_store("agent", create_engine(f"sqlite:///{tmp_path / 'race.db'}"))
    fired = []

    @event.listens_for(bind, "before_cursor_execute")
    def write_in_between(_connection, _cursor, text, *_rest):
        if not fired and text.lstrip().upper().startswith(
            "DELETE FROM PENDING_HERMES_DELETIONS"
        ):
            fired.append(True)
            add_session_id(other, conversation_id, "b")

    read = store.get(PendingDeletion, conversation_id).data
    assert store.delete(PendingDeletion, conversation_id, expected=read) is None
    assert fired
    assert store.get(PendingDeletion, conversation_id).data == {
        "hermes_session_ids": ["a", "b"]
    }


def test_an_id_recorded_while_the_mapping_moves_goes_with_it(stores):
    """A session id written just before the move takes the mapping goes with it."""
    from implicity_api.models.agent import AgentSession, PendingDeletion
    from implicity_api.modules.agent import HermesAgent
    from sqlalchemy import event

    bind, _, _ = stores
    agent_store = create_store("agent", bind)
    agent = HermesAgent(agent_store, "http://127.0.0.1:9", "test-key")
    conversation_id = "550e8400-e29b-41d4-a716-446655441100"
    agent_store.put(
        AgentSession(
            id=conversation_id,
            session_id=conversation_id,
            data={"hermes_session_ids": ["a"]},
            instructions=None,
        )
    )
    other = create_store("agent", create_engine(bind.url.render_as_string(False)))
    fired = []

    @event.listens_for(bind, "before_cursor_execute")
    def record_in_between(_connection, _cursor, text, *_rest):
        # After the move has started and before it writes the pending record.
        if not fired and text.lstrip().upper().startswith("DELETE FROM AGENT_SESSIONS"):
            fired.append(True)
            other.update(
                AgentSession,
                conversation_id,
                lambda row: setattr(row, "data", {"hermes_session_ids": ["a", "b"]}),
            )

    assert agent.delete_conversation(conversation_id) is False
    assert fired
    assert agent_store.get(AgentSession, conversation_id) is None
    assert agent_store.get(PendingDeletion, conversation_id).data == {
        "hermes_session_ids": ["a", "b"]
    }


class RefusingAgent:
    def __init__(self):
        self.taken, self.refuse = [], True

    def delete_conversation(self, conversation_id):
        if self.refuse:
            raise RuntimeError("the Agent cannot accept it now")
        self.taken.append(conversation_id)
        return True

    def retry_pending_deletions(self):
        return 0


def handoff_ids(bind):
    with bind.connect() as connection:
        return [
            row[0]
            for row in connection.exec_driver_sql(
                "SELECT id FROM pending_agent_handoffs"
            )
        ]


def test_leaving_when_the_agent_cannot_accept_it_deletes_the_chat_and_keeps_its_id(
    stores,
):
    from implicity_api.stores.app import retry_agent_handoffs

    bind, app_store, _ = stores
    ordinary = create_conversation(app_store)
    temporary = create_conversation(app_store, temporary=True)
    talk(app_store, temporary, "temporary words")
    agent = RefusingAgent()
    assert delete_temporary_conversation(app_store, temporary.id, lambda: agent)
    # Gone at once, messages and specs too; only the id waits for the Agent.
    assert app_store.get(Conversation, temporary.id) is None
    assert app_store.list(Message) == []
    assert app_store.list(MessageSpec) == []
    assert app_store.get(Conversation, ordinary.id) is not None
    assert handoff_ids(bind) == [temporary.id]
    # Still refused: the entry stays, with no expiry.
    assert retry_agent_handoffs(lambda: agent, bind) == 0
    assert handoff_ids(bind) == [temporary.id]
    # The Agent recovers: it takes the handoff and the entry goes.
    agent.refuse = False
    assert retry_agent_handoffs(lambda: agent, bind) == 1
    assert agent.taken == [temporary.id]
    assert handoff_ids(bind) == []

    # Nothing left to do builds no Agent.
    def refuse():
        raise AssertionError("no Agent is needed when nothing is waiting")

    assert retry_agent_handoffs(refuse, bind) == 0


def test_an_expired_chat_the_agent_refused_is_deleted_and_handed_off_later(stores):
    from implicity_api.stores.app import (
        discard_expired_temporary_chats as discard_with_bind,
    )

    bind, app_store, _ = stores
    temporary = create_conversation(
        app_store, datetime.now(timezone.utc) - timedelta(days=2), True
    )
    agent = RefusingAgent()
    assert discard_with_bind(lambda: agent, bind) == 1
    assert app_store.get(Conversation, temporary.id) is None
    assert handoff_ids(bind) == [temporary.id]


def test_leaving_is_not_reported_done_when_the_handoff_cannot_be_saved(stores):
    from sqlalchemy import event

    bind, app_store, _ = stores
    temporary = create_conversation(app_store, temporary=True)
    talk(app_store, temporary, "temporary words")
    armed = [True]

    @event.listens_for(bind, "before_cursor_execute")
    def reject(_connection, _cursor, text, *_rest):
        if armed[0] and text.lstrip().upper().startswith(
            "INSERT INTO PENDING_AGENT_HANDOFFS"
        ):
            raise RuntimeError("the handoff cannot be saved")

    agent = RefusingAgent()
    with pytest.raises(Exception, match="cannot be saved"):
        delete_temporary_conversation(app_store, temporary.id, lambda: agent)
    # One transaction: neither the delete nor the handoff was saved.
    assert app_store.get(Conversation, temporary.id) is not None
    assert len(app_store.list(Message)) == 2
    assert handoff_ids(bind) == []
    armed[0] = False
    assert delete_temporary_conversation(app_store, temporary.id, lambda: agent)
    assert app_store.get(Conversation, temporary.id) is None
    assert handoff_ids(bind) == [temporary.id]


def test_a_backup_holds_no_handoff_entries(tmp_path):
    live = tmp_path / "live.db"
    bind, app_store, _ = make_stores(live)
    temporary = create_conversation(app_store, temporary=True)
    ordinary = create_conversation(app_store)
    agent = RefusingAgent()
    delete_temporary_conversation(app_store, temporary.id, lambda: agent)
    assert handoff_ids(bind) == [temporary.id]
    snapshot = backup_database(live, tmp_path / "backups", date(2026, 6, 1))
    restored_bind, restored_app, _ = make_stores(snapshot)
    assert handoff_ids(restored_bind) == []
    assert [row.id for row in restored_app.list(Conversation)] == [ordinary.id]
    # The live entry is untouched.
    assert handoff_ids(bind) == [temporary.id]
