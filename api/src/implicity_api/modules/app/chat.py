from datetime import datetime, timezone
from uuid import UUID, uuid4

from implicity_api.models.app import Conversation, Message
from implicity_api.modules.app import store
from implicity_api.stores.app import ask_agent_to_delete


def create_conversation(
    app_store=store, now=None, temporary: bool = False
) -> Conversation:
    conversation_id = str(uuid4())
    created_at = (now or datetime.now(timezone.utc)).isoformat()
    return app_store.insert(
        Conversation(
            id=conversation_id,
            session_id=conversation_id,
            data={
                "title": "New chat",
                "created_at": created_at,
                **({"temporary": True} if temporary else {}),
            },
        )
    )


def list_conversations(app_store=store) -> list[dict]:
    # A temporary chat stays out of history, on every device.
    rows = [
        row for row in app_store.list(Conversation) if not row.data.get("temporary")
    ]
    rows.sort(key=lambda row: row.data["created_at"], reverse=True)
    return [{"id": row.id, **row.data} for row in rows]


def get_conversation(app_store, conversation_id: str) -> dict | None:
    conversation_id = str(UUID(conversation_id))
    conversation = app_store.get(Conversation, conversation_id)
    if conversation is None:
        return None
    messages = app_store.filter_by(Message, conversation_id=conversation_id)
    messages.sort(key=lambda row: (row.data["created_at"], row.id))
    return {
        "id": conversation.id,
        **conversation.data,
        "messages": [{"id": row.id, **row.data} for row in messages],
    }


def temporary_history(app_store, conversation_id: str) -> tuple[tuple[str, str], ...]:
    """A temporary chat's earlier turns, for the Agent to send with the next one.

    Hermes keeps nothing for a temporary chat, so the turns travel with each request.
    An ordinary chat has none to send: Hermes keeps its conversation.
    """
    conversation_id = str(UUID(conversation_id))
    conversation = app_store.get(Conversation, conversation_id)
    if conversation is None or not conversation.data.get("temporary"):
        return ()
    messages = app_store.filter_by(Message, conversation_id=conversation_id)
    messages.sort(key=lambda row: (row.data["created_at"], row.id))
    return tuple((row.data["role"], row.data["content"]) for row in messages)


def conversation_exists(app_store, conversation_id: str) -> bool:
    return app_store.get(Conversation, str(UUID(conversation_id))) is not None


def save_message(
    app_store, conversation_id: str, session_id: str, role: str, content: str
) -> Message:
    conversation_id = str(UUID(conversation_id))
    session_id = str(UUID(session_id))
    if role not in {"user", "assistant"}:
        raise ValueError("Invalid message role")
    conversation = app_store.get(Conversation, conversation_id)
    if conversation is None:
        raise ValueError("Conversation does not exist")
    # The marker never changes after creation. Whether the chat still exists is decided
    # by the write itself, so a leave cannot slip in between.
    return app_store.insert_message(
        Message(
            id=str(uuid4()),
            session_id=session_id,
            conversation_id=conversation_id,
            data={
                "role": role,
                "content": content,
                "created_at": datetime.now(timezone.utc).isoformat(),
                **({"temporary": True} if conversation.data.get("temporary") else {}),
            },
        )
    )


def delete_temporary_conversation(
    app_store, conversation_id: str, get_agent=None
) -> bool:
    """Leaving a temporary chat deletes it. An ordinary chat is never deleted here."""
    ids = app_store.temporary_conversation_ids(
        conversation_ids=[str(UUID(conversation_id))]
    )
    if not ids:
        return False
    # The Agent first, so a stop in between leaves a chat the next attempt finishes.
    # If it cannot accept the cleanup, the chat is deleted anyway and its id is saved
    # in the same commit, for the App to hand over again later.
    handled = ask_agent_to_delete(ids, get_agent)
    refused = [i for i in ids if i not in handled]
    removed = app_store.delete_temporary_conversations(
        conversation_ids=ids, hand_off=refused
    )
    return len(removed) == 1
