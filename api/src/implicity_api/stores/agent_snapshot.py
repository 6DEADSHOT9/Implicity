"""The Agent's records as plain tables, for work that must not load the ORM.

Startup and the backup rebuild use these. Only the Agent's own records are touched,
and only the two operations below.
"""

from sqlalchemy import Column, MetaData, String, Table, delete, inspect, select
from sqlalchemy.engine import Engine

from implicity_api.db import engine

_tables = MetaData()
_sessions = Table("agent_sessions", _tables, Column("id", String))
_pending = Table("pending_hermes_deletions", _tables, Column("id", String))


def has_pending_deletions(bind: Engine = engine) -> bool:
    if not inspect(bind).has_table(_pending.name):
        return False
    with bind.connect() as connection:
        return connection.execute(select(_pending.c.id).limit(1)).first() is not None


def discard_agent_records(bind: Engine, conversation_ids: list[str]) -> None:
    """Remove the Agent's mapping for these chats, from a copy of the database.

    The copy is a backup being rebuilt: the live rows and Hermes are not touched.
    """
    if conversation_ids and inspect(bind).has_table(_sessions.name):
        with bind.begin() as connection:
            connection.execute(
                delete(_sessions).where(_sessions.c.id.in_(conversation_ids))
            )
