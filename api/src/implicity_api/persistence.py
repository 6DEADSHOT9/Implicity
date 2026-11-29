import json
from typing import Any

from sqlalchemy import JSON, event, literal, select, update
from sqlalchemy import delete as sa_delete
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.orm.exc import StaleDataError
from sqlalchemy.sql import visitors
from sqlalchemy.sql.elements import ColumnClause, TextClause
from sqlalchemy.sql.schema import Table
from sqlalchemy.sql.selectable import TableClause

from implicity_api.db import engine as default_engine
from implicity_api.models.agent import AgentSession
from implicity_api.models.app import Conversation, Message, MessageSpec
from implicity_api.models.engine import Decision
from implicity_api.models.metadata import METADATA
from implicity_api.stores.app import (
    delete_temporary_conversations,
    delete_unattached_message_specs_before,
    temporary_conversation_ids,
)

TABLE_OWNERS = {
    table.name: owner
    for owner, metadata in METADATA.items()
    for table in metadata.tables.values()
}
OWNER_BY_METADATA = {metadata: owner for owner, metadata in METADATA.items()}
SESSION_REQUIRED = (Message, AgentSession)


class _OwnedSession(Session):
    @property
    def owner(self) -> str:
        return self.info["owner"]

    def execute(self, statement: Any, *args: Any, **kwargs: Any):
        if isinstance(statement, (str, TextClause)):
            raise PermissionError("Raw SQL bypasses module table ownership")
        return super().execute(statement, *args, **kwargs)

    def get(self, entity, ident, **kwargs):
        _check_model(entity, self.owner)
        return super().get(entity, ident, **kwargs)


@event.listens_for(_OwnedSession, "do_orm_execute")
def _check_statement(execute_state) -> None:
    _check_tables(execute_state.statement, execute_state.session.owner)


@event.listens_for(_OwnedSession, "before_flush")
def _check_writes(session, _flush_context, _instances) -> None:
    for row in session.new.union(session.dirty).union(session.deleted):
        _check_model(type(row), session.owner)


def _check_model(model: type, owner: str) -> None:
    actual_owner = OWNER_BY_METADATA.get(model.__table__.metadata)
    if actual_owner != owner:
        raise PermissionError(
            f"{owner} cannot access {actual_owner}.{model.__tablename__}"
        )


def _check_tables(statement: Any, owner: str) -> None:
    if isinstance(statement, (str, TextClause)):
        raise PermissionError("Raw SQL bypasses module table ownership")
    for element in visitors.iterate(statement):
        if isinstance(element, TextClause) or (
            isinstance(element, ColumnClause) and element.is_literal
        ):
            raise PermissionError("Textual SQL bypasses module table ownership")
        table = element
        if isinstance(table, (Table, TableClause)):
            actual_owner = TABLE_OWNERS.get(table.name)
            if actual_owner != owner:
                raise PermissionError(
                    f"{owner} cannot access {actual_owner or 'unowned'}.{table.name}"
                )


class ModuleStore:
    __slots__ = ("__owner", "__engine")

    def __init__(self, owner: str, bind: Engine = default_engine):
        if owner not in METADATA:
            raise ValueError(f"Unknown module: {owner}")
        self.__owner = owner
        self.__engine = bind

    def get(self, model: type, row_id: str):
        _check_model(model, self.__owner)
        with self._session() as session:
            return session.get(model, row_id)

    def select(self, statement: Any) -> list[Any]:
        _check_tables(statement, self.__owner)
        with self._session() as session:
            return session.execute(statement).all()

    def list(self, model: type) -> list[Any]:
        _check_model(model, self.__owner)
        with self._session() as session:
            return session.scalars(select(model)).all()

    def filter_by(self, model: type, **filters: Any) -> list[Any]:
        _check_model(model, self.__owner)
        with self._session() as session:
            return session.scalars(select(model).filter_by(**filters)).all()

    def insert(self, row: Any):
        self._validate(row)
        with self._session() as session, session.begin():
            session.add(row)
            session.flush()
        return row

    def put(self, row: Any):
        self._validate(row)
        with self._session() as session, session.begin():
            session.merge(row)
            session.flush()
        return row

    def put_many(self, rows: list[Any]) -> list[Any]:
        for row in rows:
            self._validate(row)
        with self._session() as session, session.begin():
            for row in rows:
                session.merge(row)
            session.flush()
        return rows

    def insert_message(self, row: Message) -> Message:
        """Insert a message only if its conversation still exists, in one statement.

        A leave can then never slip between the check and the write.
        """
        if self.__owner != "app":
            raise PermissionError("Only the app store owns messages")
        self._validate(row)
        columns = ("id", "session_id", "conversation_id", "data")
        values = (
            literal(row.id),
            literal(row.session_id),
            literal(row.conversation_id),
            literal(row.data, type_=JSON),
        )
        statement = (
            Message.__table__.insert()
            .from_select(
                columns,
                select(*values).where(
                    select(Conversation.id)
                    .where(Conversation.id == row.conversation_id)
                    .exists()
                ),
            )
            .returning(Message.id)
        )
        with self._session() as session, session.begin():
            # Hold the chat while writing (FOR SHARE; a database without row locks
            # relies on the statement below being atomic). Read the result.
            held = session.execute(
                select(Conversation.id)
                .where(Conversation.id == row.conversation_id)
                .with_for_update(read=True)
            ).first()
            if held is None or session.execute(statement).scalar_one_or_none() is None:
                raise ValueError("Conversation does not exist")
        return row

    def attach_message_spec(self, message_id: str, spec_id: str) -> str | None:
        if self.__owner != "app":
            raise PermissionError("Only the app store owns message specs")
        try:
            return self._attach_message_spec(message_id, spec_id)
        except StaleDataError:
            # The chat was left between the read and the write: the message is gone.
            return "message_missing"

    def _attach_message_spec(self, message_id: str, spec_id: str) -> str | None:
        with self._session() as session, session.begin():
            message = session.get(Message, message_id)
            if message is None:
                return "message_missing"
            spec = session.get(MessageSpec, spec_id)
            if spec is None:
                return "spec_missing"
            if message.data.get("role") != "assistant":
                return "not_assistant"
            existing = message.data.get("message_spec_id")
            if spec.session_id is not None:
                return (
                    "already_attached"
                    if existing != spec_id or spec.session_id != message.session_id
                    else None
                )
            if existing is not None and existing != spec_id:
                return "message_has_spec"
            claimed = session.execute(
                update(MessageSpec)
                .where(MessageSpec.id == spec_id, MessageSpec.session_id.is_(None))
                .values(session_id=message.session_id)
            )
            if claimed.rowcount != 1:
                return "already_attached"
            message.data = {**message.data, "message_spec_id": spec_id}
        return None

    def delete_unattached_message_specs_before(self, cutoff) -> int:
        if self.__owner != "app":
            raise PermissionError("Only the app store owns message specs")
        return delete_unattached_message_specs_before(cutoff, self.__engine)

    def update(self, model: type, row_id: str, change: Any) -> bool:
        """Change an existing row of the module's own table, never create one.

        False when there is no such row, including one deleted while this ran.
        """
        _check_model(model, self.__owner)
        try:
            with self._session() as session, session.begin():
                row = session.execute(
                    select(model).where(model.id == row_id).with_for_update()
                ).scalar_one_or_none()
                if row is None:
                    return False
                change(row)
                session.flush()
        except StaleDataError:
            return False
        return True

    def delete(
        self, model: type, row_id: str, expected: dict | None = None
    ) -> dict | None:
        """Delete one row of the module's own table; its data, or None if none.

        With `expected`, only a row still holding exactly that data goes, so a row
        that changed since it was read is left for the next attempt.
        """
        _check_model(model, self.__owner)
        if expected is None:
            with self._session() as session, session.begin():
                return session.execute(
                    sa_delete(model).where(model.id == row_id).returning(model.data)
                ).scalar_one_or_none()
        try:
            with self._session() as session, session.begin():
                row = session.get(model, row_id, with_for_update=True)
                if row is None or row.data != expected:
                    return None
                data = row.data
                # The statement names the revision it read, so a change that landed
                # after this read (SQLite takes no row lock) makes it match nothing.
                session.delete(row)
                session.flush()
                return data
        except StaleDataError:
            return None

    def move(self, source: type, target: type, row_id: str, merge: Any) -> bool:
        """Move one row's data into another table of the module, in one transaction.

        `merge(source data, existing target data or None)` gives the data the target
        row holds afterwards; the source row is gone in the same commit. A stop at any
        point leaves the data in one place, and two moves of one row serialise: the
        loser finds nothing to move. True when this call moved it.
        """
        _check_model(source, self.__owner)
        _check_model(target, self.__owner)
        for attempt in range(3):
            try:
                with self._session() as session, session.begin():
                    moved = session.execute(
                        select(source).where(source.id == row_id).with_for_update()
                    ).scalar_one_or_none()
                    if moved is None:
                        # Another handoff took it: its commit moved and removed it.
                        return False
                    existing = session.execute(
                        select(target).where(target.id == row_id).with_for_update()
                    ).scalar_one_or_none()
                    data = merge(moved.data, existing.data if existing else None)
                    if existing is None:
                        session.add(target(id=row_id, session_id=None, data=data))
                    else:
                        existing.data = data
                    session.delete(moved)
                    session.flush()
                return True
            except (StaleDataError, IntegrityError):
                # A competing handoff may have committed between our reads and writes
                # (SQLite takes no row locks): look again. If the source is still there
                # afterwards the failure was real, and the last attempt reports it.
                if attempt == 2:
                    raise
        return False

    def temporary_conversation_ids(
        self, *, conversation_ids: list[str] | None = None, before: str | None = None
    ) -> list[str]:
        if self.__owner != "app":
            raise PermissionError("Only the app store owns conversations")
        return temporary_conversation_ids(
            self.__engine, conversation_ids=conversation_ids, before=before
        )

    def delete_temporary_conversations(
        self, *, conversation_ids: list[str] | None = None, before: str | None = None
    ) -> list[str]:
        if self.__owner != "app":
            raise PermissionError("Only the app store owns conversations")
        return delete_temporary_conversations(
            self.__engine, conversation_ids=conversation_ids, before=before
        )

    def _validate(self, row: Any) -> None:
        model = type(row)
        _check_model(model, self.__owner)
        if isinstance(row, SESSION_REQUIRED) and not row.session_id:
            raise ValueError(f"{model.__tablename__} requires session_id")
        if model in (Decision, MessageSpec):
            from implicity_contracts.codec import decode_contract, encode_contract
            from implicity_contracts.generated import Decision as ContractDecision
            from implicity_contracts.generated import Spec as ContractSpec
            from jsonschema.exceptions import (
                ValidationError as JSONSchemaValidationError,
            )

            contract = ContractDecision if model is Decision else ContractSpec
            try:
                value = decode_contract(json.dumps(row.data, allow_nan=False))
                if not isinstance(value, contract):
                    raise ValueError(
                        f"{model.__tablename__} payload has the wrong contract"
                    )
            except (JSONSchemaValidationError, TypeError, ValueError) as error:
                raise ValueError(
                    f"Invalid {model.__tablename__} contract payload"
                ) from error
            if isinstance(value, ContractDecision) and row.id != row.data.get("id"):
                raise ValueError("Decision row id must match its contract id")
            row.data = json.loads(encode_contract(value))

    def _session(self) -> Session:
        return sessionmaker(
            bind=self.__engine,
            class_=_OwnedSession,
            expire_on_commit=False,
            info={"owner": self.__owner},
        )()


def create_store(owner: str, bind: Engine = default_engine) -> ModuleStore:
    return ModuleStore(owner, bind)
