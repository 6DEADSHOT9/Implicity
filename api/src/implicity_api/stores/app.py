import logging
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from sqlalchemy import (
    JSON,
    Column,
    MetaData,
    String,
    Table,
    delete,
    insert,
    inspect,
    select,
    update,
)
from sqlalchemy.engine import Engine

from implicity_api.db import engine
from implicity_api.models.message_spec import message_specs

logger = logging.getLogger(__name__)
UNATTACHED_MESSAGE_SPEC_RETENTION = timedelta(days=1)
TEMPORARY_CHAT_RETENTION = timedelta(days=1)

# Core views of the app module's own tables, so startup cleanup never loads the ORM.
_tables = MetaData()
_conversations = Table(
    "conversations", _tables, Column("id", String), Column("data", JSON)
)
_handoffs = Table(
    "pending_agent_handoffs", _tables, Column("id", String), Column("data", JSON)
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
    hand_off: list[str] | None = None,
) -> list[str]:
    """Delete temporary chats, their messages and attached specs, in one transaction.

    Pass the chats to delete when they are left, or a cutoff for the daily cleanup.
    Ordinary chats are never touched. `hand_off` names chats whose cleanup the Agent has
    not accepted: their ids are saved in the same commit, so the chat is never deleted
    without the id, nor the id saved without the delete. Returns the ids removed.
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
        removed_ids = [row.id for row in removed]
        waiting = [i for i in (hand_off or []) if i in removed_ids]
        if waiting:
            connection.execute(delete(_handoffs).where(_handoffs.c.id.in_(waiting)))
            connection.execute(
                insert(_handoffs), [{"id": i, "data": {}} for i in waiting]
            )
        return removed_ids


def ask_agent_to_delete(
    conversation_ids: list[str], get_agent: Callable | None
) -> list[str]:
    """Ask the Agent, by its public interface, to delete each chat's Hermes session.

    Returns the chats the Agent took over: it has made its own durable record, so a
    Hermes failure is its to retry (a False answer is not a failure here). A chat the
    Agent itself failed on is returned as not taken, and the App keeps its id to hand
    over again later (`retry_agent_handoffs`). The Agent is built only when there is
    something to ask, so startup stays light.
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


def discard_expired_temporary_chats(
    get_agent: Callable | None = None, bind: Engine = engine
) -> int:
    expired = temporary_conversation_ids(bind, before=temporary_chat_cutoff())
    if not expired:
        return 0
    # Deleted at once whatever the Agent says: one it did not accept is kept as an id.
    handled = ask_agent_to_delete(expired, get_agent)
    refused = [i for i in expired if i not in handled]
    return len(
        delete_temporary_conversations(bind, conversation_ids=expired, hand_off=refused)
    )


def retry_agent_handoffs(get_agent: Callable | None, bind: Engine = engine) -> int:
    """Hand the Agent each chat it has not accepted yet, until it does.

    An entry has no expiry and goes only once the Agent has accepted it. The Agent is
    built only when something is waiting, so startup stays light. Returns how many.
    """
    with bind.connect() as connection:
        waiting = [row.id for row in connection.execute(select(_handoffs.c.id))]
    if not waiting:
        return 0
    accepted = ask_agent_to_delete(waiting, get_agent)
    if accepted:
        with bind.begin() as connection:
            connection.execute(delete(_handoffs).where(_handoffs.c.id.in_(accepted)))
    return len(accepted)


def discard_handoffs(bind: Engine) -> list[str]:
    """Empty the list in a copy of the database: a backup holds none of it.

    Returns the chats that were waiting, so the backup can have the Agent drop their
    mappings too: the Agent may not have accepted them, and its row is not an ids-only
    record.
    """
    if not inspect(bind).has_table(_handoffs.name):
        return []
    with bind.begin() as connection:
        return [
            row.id
            for row in connection.execute(delete(_handoffs).returning(_handoffs.c.id))
        ]


def create_app_store():
    from implicity_api.persistence import create_store

    return create_store("app")
