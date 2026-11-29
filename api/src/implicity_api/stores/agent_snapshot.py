"""The Agent's own records as plain tables, for work that must not load the ORM.

Startup housekeeping and the backup rebuild reach the Agent through these, never
through the App's storage. Only the Agent's records are touched.
"""

import logging
from collections.abc import Callable

from sqlalchemy import Column, MetaData, String, Table, delete, inspect, select
from sqlalchemy.engine import Engine

from implicity_api.db import engine

logger = logging.getLogger(__name__)
_tables = MetaData()
_sessions = Table("agent_sessions", _tables, Column("id", String))
_pending = Table("pending_hermes_deletions", _tables, Column("id", String))


def has_pending_deletions(bind: Engine = engine) -> bool:
    if not inspect(bind).has_table(_pending.name):
        return False
    with bind.connect() as connection:
        return connection.execute(select(_pending.c.id).limit(1)).first() is not None


def retry_pending_hermes_deletions(
    get_agent: Callable | None, bind: Engine = engine
) -> None:
    """The Agent's housekeeping entry point: retry its unconfirmed Hermes deletes.

    The Agent checks its own table first, so nothing is built or loaded when
    there is nothing pending, and startup stays light.
    """
    if get_agent is None or not has_pending_deletions(bind):
        return
    try:
        get_agent().retry_pending_deletions()
    except Exception:
        logger.exception("The Agent could not retry its pending Hermes deletions")


def discard_agent_records(bind: Engine, conversation_ids: list[str]) -> None:
    """Remove the Agent's mapping for these chats, from a copy of the database.

    The copy is a backup being rebuilt: the live rows and Hermes are not touched.
    """
    if conversation_ids and inspect(bind).has_table(_sessions.name):
        with bind.begin() as connection:
            connection.execute(
                delete(_sessions).where(_sessions.c.id.in_(conversation_ids))
            )
