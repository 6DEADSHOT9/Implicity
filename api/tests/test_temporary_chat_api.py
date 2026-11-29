from fastapi.testclient import TestClient
from implicity_api.app import create_app
from implicity_api.models.app import Conversation, Message
from implicity_api.models.metadata import METADATA
from implicity_api.modules.app.chat import create_conversation, save_message
from implicity_api.persistence import create_store
from sqlalchemy import create_engine, text
from test_chat_api import SESSION_ID, FakeAgent


def make_client(tmp_path):
    bind = create_engine(f"sqlite:///{tmp_path / 'temporary.db'}")
    for metadata in METADATA.values():
        metadata.create_all(bind)
    return TestClient(
        create_app(chat_agent=FakeAgent(), app_store_override=create_store("app", bind))
    )


def send(client, conversation_id):
    return client.post(
        "/api/chat",
        json={
            "id": conversation_id,
            "session_id": SESSION_ID,
            "messages": [
                {"role": "user", "parts": [{"type": "text", "text": "Hello"}]}
            ],
        },
    )


def test_a_temporary_chat_never_appears_in_the_list_of_chats(tmp_path):
    with make_client(tmp_path) as client:
        ordinary = client.post("/api/conversations").json()
        temporary = client.post("/api/conversations", json={"temporary": True}).json()
        assert temporary["temporary"] is True
        assert ordinary.get("temporary", False) is False
        assert send(client, temporary["id"]).status_code == 200
        # Neither a turn nor a reload nor a second browser brings it into history.
        for _browser in range(2):
            listed = [row["id"] for row in client.get("/api/conversations").json()]
            assert listed == [ordinary["id"]]


def test_reopening_a_temporary_chat_says_it_is_temporary(tmp_path):
    with make_client(tmp_path) as client:
        temporary = client.post("/api/conversations", json={"temporary": True}).json()
        send(client, temporary["id"])
        reopened = client.get(f"/api/conversations/{temporary['id']}").json()
        assert reopened["temporary"] is True
        assert [message["content"] for message in reopened["messages"]] == [
            "Hello",
            "Hi",
        ]
        ordinary = client.post("/api/conversations").json()
        loaded = client.get(f"/api/conversations/{ordinary['id']}").json()
        assert loaded.get("temporary", False) is False


def test_the_temporary_flag_must_be_a_boolean(tmp_path):
    with make_client(tmp_path) as client:
        response = client.post("/api/conversations", json={"temporary": "yes"})
        assert response.status_code == 422


def stored_rows(tmp_path, table):
    bind = create_engine(f"sqlite:///{tmp_path / 'temporary.db'}")
    with bind.connect() as connection:
        return connection.execute(text(f"SELECT id FROM {table}")).all()


def test_leaving_a_temporary_chat_deletes_it_and_its_messages(tmp_path):
    with make_client(tmp_path) as client:
        temporary = client.post("/api/conversations", json={"temporary": True}).json()
        send(client, temporary["id"])
        assert len(stored_rows(tmp_path, "messages")) == 2
        assert client.delete(f"/api/conversations/{temporary['id']}").status_code == 204
        assert client.get(f"/api/conversations/{temporary['id']}").status_code == 404
        assert stored_rows(tmp_path, "conversations") == []
        assert stored_rows(tmp_path, "messages") == []


def test_leaving_never_deletes_an_ordinary_chat(tmp_path):
    with make_client(tmp_path) as client:
        ordinary = client.post("/api/conversations").json()
        send(client, ordinary["id"])
        assert client.delete(f"/api/conversations/{ordinary['id']}").status_code == 404
        assert client.get(f"/api/conversations/{ordinary['id']}").status_code == 200
        assert len(stored_rows(tmp_path, "messages")) == 2


def test_the_daily_cleanup_removes_only_temporary_chats_older_than_a_day(tmp_path):
    from datetime import datetime, timedelta, timezone

    from implicity_api.modules.app import discard_expired_temporary_chats

    now = datetime(2026, 6, 10, 12, tzinfo=timezone.utc)
    bind = create_engine(f"sqlite:///{tmp_path / 'cleanup.db'}")
    for metadata in METADATA.values():
        metadata.create_all(bind)
    app_store = create_store("app", bind)
    made = {}
    for name, age, temporary in [
        ("old-temporary", timedelta(days=1, minutes=1), True),
        ("new-temporary", timedelta(hours=23), True),
        ("old-ordinary", timedelta(days=30), False),
    ]:
        conversation = create_conversation(app_store, now - age, temporary)
        save_message(app_store, conversation.id, SESSION_ID, "user", name)
        made[name] = conversation.id
    assert discard_expired_temporary_chats(app_store, now) == 1
    remaining = {row.id for row in app_store.list(Conversation)}
    assert remaining == {made["new-temporary"], made["old-ordinary"]}
    assert {row.data["content"] for row in app_store.list(Message)} == {
        "new-temporary",
        "old-ordinary",
    }
