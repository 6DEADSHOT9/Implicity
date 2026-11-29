from fastapi.testclient import TestClient
from implicity_api.app import create_app
from implicity_api.models.metadata import METADATA
from implicity_api.persistence import create_store
from sqlalchemy import create_engine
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
