"""A temporary chat leaves nothing behind: not in a backup, not after a racing send."""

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
from sqlalchemy import create_engine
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


@pytest.mark.parametrize("how", ["leave", "daily cleanup"])
def test_a_send_overlapping_a_leave_leaves_no_message(tmp_path, how):
    _, app_store, _ = make_stores(tmp_path / "race.db")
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


def test_messages_of_a_temporary_chat_are_marked_temporary(tmp_path):
    _, app_store, _ = make_stores(tmp_path / "marked.db")
    temporary = create_conversation(app_store, temporary=True)
    ordinary = create_conversation(app_store)
    marked = save_message(app_store, temporary.id, SESSION_ID, "user", "a")
    plain = save_message(app_store, ordinary.id, SESSION_ID, "user", "b")
    assert marked.data["temporary"] is True
    assert "temporary" not in plain.data


def test_attaching_a_spec_after_the_chat_was_left_leaves_no_spec_attached(tmp_path):
    _, app_store, _ = make_stores(tmp_path / "attach.db")
    conversation = create_conversation(app_store, temporary=True)
    answer = save_message(app_store, conversation.id, SESSION_ID, "assistant", "a")
    spec_id = save_message_spec(SPEC, app_store)
    delete_temporary_conversation(app_store, conversation.id)
    with pytest.raises(ValueError, match="Message does not exist"):
        attach_message_spec(answer.id, spec_id, app_store)
    assert [spec.session_id for spec in app_store.list(MessageSpec)] == [None]


def test_a_leave_takes_the_write_lock_before_it_reads(tmp_path):
    bind, app_store, _ = make_stores(tmp_path / "lock.db")
    conversation = create_conversation(app_store, temporary=True)
    statements = []

    from sqlalchemy import event

    @event.listens_for(bind, "before_cursor_execute")
    def record(_connection, _cursor, statement, *_rest):
        statements.append(statement.split()[0] + " " + statement.split()[1])

    delete_temporary_conversation(app_store, conversation.id)
    # Reading first would let a send commit between the read and the delete.
    assert statements[0] == "BEGIN IMMEDIATE"


def test_a_leave_between_an_attach_reading_and_writing_attaches_nothing(tmp_path):
    from implicity_api.modules.app import MessageNotFoundError
    from sqlalchemy import event

    bind, app_store, _ = make_stores(tmp_path / "attach-race.db")
    conversation = create_conversation(app_store, temporary=True)
    answer = save_message(app_store, conversation.id, SESSION_ID, "assistant", "a")
    spec_id = save_message_spec(SPEC, app_store)
    left = []

    @event.listens_for(bind, "before_cursor_execute")
    def leave_before_the_claim(_connection, _cursor, statement, *_rest):
        if statement.upper().startswith("UPDATE MESSAGE_SPECS") and not left:
            left.append(delete_temporary_conversation(app_store, conversation.id))

    with pytest.raises(MessageNotFoundError):
        attach_message_spec(answer.id, spec_id, app_store)
    assert left == [True]
    assert app_store.list(Message) == []
    assert [spec.session_id for spec in app_store.list(MessageSpec)] == [None]
