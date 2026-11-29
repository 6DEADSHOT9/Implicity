import asyncio
import logging
import os
import re
import sqlite3
import sys
import tempfile
from contextlib import closing
from datetime import date, datetime, time, timedelta
from pathlib import Path

from sqlalchemy import create_engine, inspect
from sqlalchemy.engine import make_url

from implicity_api.db import database_url
from implicity_api.stores.agent_snapshot import discard_agent_records
from implicity_api.stores.app import delete_temporary_conversations, discard_handoffs

logger = logging.getLogger(__name__)
SNAPSHOT_NAME = re.compile(r"^(\d{4}-\d{2}-\d{2})\.db$")


def database_path(url: str | None = None) -> Path:
    parsed = make_url(url or database_url())
    if parsed.get_backend_name() != "sqlite" or parsed.database in (
        None,
        "",
        ":memory:",
    ):
        raise ValueError("A file-backed SQLite database is required for backups")
    path = Path(parsed.database)
    if not path.is_absolute():
        path = Path(__file__).resolve().parents[3] / path
    return path.resolve()


def snapshot_directory(database: Path, root: Path | None = None) -> Path:
    return (root or database.parent / "backups") / database.name


def _scrub(snapshot: Path) -> None:
    """Publish only a rebuilt copy without temporary chats.

    A raw copy carries the live file's free pages, and a chat deleted earlier
    still has its bytes there, so the copy is rebuilt every time.
    """
    engine = create_engine(f"sqlite:///{snapshot}")
    try:
        tables = set(inspect(engine).get_table_names())
        removed = []
        if {"conversations", "messages", "message_specs"} <= tables:
            removed = delete_temporary_conversations(engine)
        # Chats waiting for the Agent are already deleted: the list is left out, and the
        # Agent's mapping of those chats goes too, as for the chats removed above.
        waiting = discard_handoffs(engine)
        discard_agent_records(engine, [*removed, *waiting])
    finally:
        engine.dispose()
    with closing(sqlite3.connect(snapshot)) as copy:
        copy.execute("VACUUM")


def backup_database(
    database: Path, directory: Path | None = None, day: date | None = None
) -> Path:
    database = database.resolve()
    if not database.is_file():
        raise FileNotFoundError(database)
    directory = snapshot_directory(database, directory)
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / f"{(day or date.today()).isoformat()}.db"
    descriptor, temp_name = tempfile.mkstemp(
        prefix=".backup-", suffix=".tmp", dir=directory
    )
    os.close(descriptor)
    temp = Path(temp_name)
    try:
        with closing(
            sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)
        ) as source:
            with closing(sqlite3.connect(temp)) as target:
                source.backup(target)
        _scrub(temp)
        os.replace(temp, destination)
    finally:
        temp.unlink(missing_ok=True)

    snapshots = []
    for candidate in directory.iterdir():
        match = SNAPSHOT_NAME.fullmatch(candidate.name)
        if match and candidate.is_file():
            try:
                snapshots.append((date.fromisoformat(match[1]), candidate))
            except ValueError:
                continue
    for _, old_snapshot in sorted(snapshots, reverse=True)[7:]:
        old_snapshot.unlink()
    return destination


def ensure_daily_backup(database: Path, day: date) -> Path:
    if not database.is_file():
        raise FileNotFoundError(database)
    destination = snapshot_directory(database) / f"{day.isoformat()}.db"
    if not destination.exists():
        return backup_database(database, day=day)
    return destination


async def daily_backups(now=datetime.now, sleep=asyncio.sleep) -> None:
    while True:
        current = now()
        try:
            database = database_path()
            await asyncio.to_thread(ensure_daily_backup, database, current.date())
        except Exception:
            logger.exception("Daily SQLite backup failed")
        tomorrow = datetime.combine(current.date() + timedelta(days=1), time.min)
        await sleep(max(0.0, (tomorrow - current).total_seconds()))


def main() -> None:
    try:
        backup_database(database_path())
    except Exception as error:
        print(f"SQLite backup failed: {error}", file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
