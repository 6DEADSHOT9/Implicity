from sqlalchemy import JSON, Integer, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class OwnedRow:
    id: Mapped[str] = mapped_column(String, primary_key=True)
    session_id: Mapped[str | None] = mapped_column(String, nullable=True)
    data: Mapped[dict] = mapped_column(JSON)


class AgentSession(OwnedRow, Base):
    __tablename__ = "agent_sessions"
    session_id: Mapped[str] = mapped_column(String, nullable=False)
    instructions: Mapped[dict | None] = mapped_column(JSON, nullable=True)


class QuotaLog(OwnedRow, Base):
    __tablename__ = "quota_log"


class QuotaSettings(OwnedRow, Base):
    __tablename__ = "quota_settings"


class PendingDeletion(OwnedRow, Base):
    """A conversation whose Hermes session and answers are still to be deleted."""

    __tablename__ = "pending_hermes_deletions"
    # Every change bumps it, and a delete names the one it read: a write in between
    # makes that delete match nothing, on every database.
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    __mapper_args__ = {"version_id_col": revision}
