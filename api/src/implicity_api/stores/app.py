import logging
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from sqlalchemy import JSON, Column, MetaData, String, Table, delete, select, update
from sqlalchemy.engine import Engine

from implicity_api.db import engine
from implicity_api.models.message_spec import message_specs
from implicity_api.stores.agent_snapshot import has_pending_deletions

logger = logging.getLogger(__name__)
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


def _temporary_ids(
    connection, conversation_ids: list[str] | None, before: str | None
) -> list[str]:
    rows = connection.execute(select(_conversations.c.id, _conversations.c.data))
    # The marker and the age never change, so choosing before locking is safe.
    return [
        row.id
        for row in rows
        if row.data.get("temporary")
        and (conversation_ids is None or row.id in conversation_ids)
        and (before is None or row.data["created_at"] < before)
    ]


def temporary_conversation_ids(
    bind: Engine = engine,
    *,
    conversation_ids: list[str] | None = None,
    before: str | None = None,
) -> list[str]:
    """The temporary chats that a delete with these filters would remove."""
    with bind.connect() as connection:
        return _temporary_ids(connection, conversation_ids, before)


def delete_temporary_conversations(
    bind: Engine = engine,
    *,
    conversation_ids: list[str] | None = None,
    before: str | None = None,
) -> list[str]:
    """Delete temporary chats, their messages and attached specs, in one transaction.

    Pass the chats to delete when they are left, or a cutoff for the daily cleanup.
    Ordinary chats are never touched. Returns the ids removed.
    """
    with bind.begin() as connection:
        ids = _temporary_ids(connection, conversation_ids, before)
        if not ids:
            return []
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
        return [row.id for row in removed]


def ask_agent_to_delete(
    conversation_ids: list[str], get_agent: Callable | None
) -> list[str]:
    """Ask the Agent, by its public interface, to delete each chat's Hermes session.

    Returns the chats the Agent took over, the only ones the app then deletes: the
    Agent has made its own durable record, so a Hermes failure is its to retry (a
    False answer is not a failure here). A chat the Agent itself failed on stays, and
    the next leave or daily cleanup tries again, so no Agent record is left behind.
    The Agent is built only when there is something to ask, so startup stays light.
    """
    if get_agent is None:
        return list(conversation_ids)
    handled = []
    for conversation_id in conversation_ids:
        try:
            get_agent().delete_conversation(conversation_id)
        except Exception:
            logger.exception("The Agent could not take over a temporary chat's session")
        else:
            handled.append(conversation_id)
    return handled


def retry_pending_hermes_deletions(
    get_agent: Callable | None, bind: Engine = engine
) -> None:
    """Have the Agent retry the Hermes deletes it still holds (startup and daily)."""
    if get_agent is None or not has_pending_deletions(bind):
        return
    try:
        get_agent().retry_pending_deletions()
    except Exception:
        logger.exception("The Agent could not retry its pending Hermes deletions")


def discard_expired_temporary_chats(
    get_agent: Callable | None = None, bind: Engine = engine
) -> int:
    expired = temporary_conversation_ids(bind, before=temporary_chat_cutoff())
    handled = ask_agent_to_delete(expired, get_agent) if expired else []
    removed = (
        delete_temporary_conversations(bind, conversation_ids=handled)
        if handled
        else []
    )
    retry_pending_hermes_deletions(get_agent, bind)
    return len(removed)


def create_app_store():
    from implicity_api.persistence import create_store

    return create_store("app")
