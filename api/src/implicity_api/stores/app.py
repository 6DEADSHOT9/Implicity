from datetime import datetime, timedelta, timezone

from sqlalchemy import JSON, Column, MetaData, String, Table, delete, select, update
from sqlalchemy.engine import Engine

from implicity_api.db import engine
from implicity_api.models.message_spec import message_specs

UNATTACHED_MESSAGE_SPEC_RETENTION = timedelta(days=1)
TEMPORARY_CHAT_RETENTION = timedelta(days=1)

# Core views of the app module's own tables, so startup cleanup never loads the ORM.
_tables = MetaData()
_conversations = Table(
    "conversations", _tables, Column("id", String), Column("data", JSON)
)
_messages = Table(
    "messages",
    _tables,
    Column("id", String),
    Column("conversation_id", String),
    Column("data", JSON),
)


def expiry_cutoff(now: datetime | None = None) -> datetime:
    return (now or datetime.now(timezone.utc)) - UNATTACHED_MESSAGE_SPEC_RETENTION


def delete_unattached_message_specs_before(
    cutoff: datetime, bind: Engine = engine
) -> int:
    statement = delete(message_specs).where(
        message_specs.c.session_id.is_(None),
        message_specs.c.created_at < cutoff,
    )
    with bind.begin() as connection:
        return connection.execute(statement).rowcount


def discard_unattached_message_specs() -> int:
    return delete_unattached_message_specs_before(expiry_cutoff())


def temporary_chat_cutoff(now: datetime | None = None) -> str:
    return ((now or datetime.now(timezone.utc)) - TEMPORARY_CHAT_RETENTION).isoformat()


def delete_temporary_conversations(
    bind: Engine = engine,
    *,
    conversation_id: str | None = None,
    before: str | None = None,
) -> int:
    """Delete temporary chats, their messages and attached specs, in one transaction.

    Pass one chat to delete when it is left, or a cutoff for the daily cleanup.
    Ordinary chats are never touched.
    """
    with bind.begin() as connection:
        rows = connection.execute(select(_conversations.c.id, _conversations.c.data))
        # The marker and the age never change, so choosing before locking is safe.
        ids = [
            row.id
            for row in rows
            if row.data.get("temporary")
            and (conversation_id is None or row.id == conversation_id)
            and (before is None or row.data["created_at"] < before)
        ]
        if not ids:
            return 0
        # Lock the chats first, on every database: on PostgreSQL this write waits for a
        # send holding the row (FOR SHARE), on SQLite it is the write lock. A send after
        # it finds no chat; a send before it is seen by the reads below.
        connection.execute(
            update(_conversations)
            .where(_conversations.c.id.in_(ids))
            .values(id=_conversations.c.id)
        )
        # Lock the messages before reading what they point at, so an attach is either
        # seen here or finds its message gone.
        messages = connection.execute(
            select(_messages.c.data)
            .where(_messages.c.conversation_id.in_(ids))
            .with_for_update()
        )
        spec_ids = [
            m.data["message_spec_id"] for m in messages if m.data.get("message_spec_id")
        ]
        connection.execute(
            delete(message_specs).where(message_specs.c.id.in_(spec_ids))
        )
        connection.execute(
            delete(_messages).where(_messages.c.conversation_id.in_(ids))
        )
        removed = connection.execute(
            delete(_conversations)
            .where(_conversations.c.id.in_(ids))
            .returning(_conversations.c.id)
        )
        return len(removed.all())


def discard_expired_temporary_chats() -> int:
    return delete_temporary_conversations(before=temporary_chat_cutoff())


def create_app_store():
    from implicity_api.persistence import create_store

    return create_store("app")
