from fastapi.testclient import TestClient
from implicity_api.app import create_app
from implicity_api.models.app import Conversation, Message
from implicity_api.models.metadata import METADATA
from implicity_api.modules.app.chat import create_conversation, save_message
from implicity_api.persistence import create_store
from sqlalchemy import create_engine, text
from test_chat_api import SESSION_ID, FakeAgent


def make_client(tmp_path, agent=None):
    bind = create_engine(f"sqlite:///{tmp_path / 'temporary.db'}")
    for metadata in METADATA.values():
        metadata.create_all(bind)
    return TestClient(
        create_app(
            chat_agent=agent or FakeAgent(),
            app_store_override=create_store("app", bind),
        )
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


def test_leaving_a_temporary_chat_asks_the_agent_to_delete_its_session(tmp_path):
    agent = FakeAgent()
    with make_client(tmp_path, agent) as client:
        temporary = client.post("/api/conversations", json={"temporary": True}).json()
        send(client, temporary["id"])
        assert agent.deleted == []
        assert client.delete(f"/api/conversations/{temporary['id']}").status_code == 204
        assert agent.deleted == [temporary["id"]]


def test_an_ordinary_chat_keeps_its_agent_session(tmp_path):
    agent = FakeAgent()
    with make_client(tmp_path, agent) as client:
        ordinary = client.post("/api/conversations").json()
        send(client, ordinary["id"])
        assert client.delete(f"/api/conversations/{ordinary['id']}").status_code == 404
        # A repeated or wrong leave never reaches the agent either.
        assert client.delete(f"/api/conversations/{ordinary['id']}").status_code == 404
        assert agent.deleted == []


def test_an_agent_that_cannot_accept_the_cleanup_does_not_keep_the_chat(tmp_path):
    class Failing(FakeAgent):
        def delete_conversation(self, conversation_id):
            super().delete_conversation(conversation_id)
            raise RuntimeError("the agent store is unavailable")

    agent = Failing()
    with make_client(tmp_path, agent) as client:
        temporary = client.post("/api/conversations", json={"temporary": True}).json()
        send(client, temporary["id"])
        # The chat is deleted at once; only its id is kept, for the Agent to take later.
        assert client.delete(f"/api/conversations/{temporary['id']}").status_code == 204
        assert client.get(f"/api/conversations/{temporary['id']}").status_code == 404
        assert stored_rows(tmp_path, "conversations") == []
        assert stored_rows(tmp_path, "messages") == []
        assert [row[0] for row in stored_rows(tmp_path, "pending_agent_handoffs")] == [
            temporary["id"]
        ]


def test_leaving_fails_honestly_when_the_apps_own_write_fails_too(tmp_path):
    class Failing(FakeAgent):
        def delete_conversation(self, conversation_id):
            raise RuntimeError("the agent store is unavailable")

    bind = create_engine(f"sqlite:///{tmp_path / 'temporary.db'}")
    for metadata in METADATA.values():
        metadata.create_all(bind)
    client = TestClient(
        create_app(chat_agent=Failing(), app_store_override=create_store("app", bind))
    )
    with client:
        temporary = client.post("/api/conversations", json={"temporary": True}).json()
        send(client, temporary["id"])
        with bind.begin() as connection:
            connection.exec_driver_sql(
                "CREATE TRIGGER reject_handoff BEFORE INSERT ON pending_agent_handoffs "
                "BEGIN SELECT RAISE(ABORT, 'rejected'); END"
            )
        # Neither write was saved, so the leave is not reported as done.
        assert client.delete(f"/api/conversations/{temporary['id']}").status_code == 503
        assert len(stored_rows(tmp_path, "conversations")) == 1
        assert len(stored_rows(tmp_path, "messages")) == 2
        assert stored_rows(tmp_path, "pending_agent_handoffs") == []
        with bind.begin() as connection:
            connection.exec_driver_sql("DROP TRIGGER reject_handoff")
        assert client.delete(f"/api/conversations/{temporary['id']}").status_code == 204
        assert stored_rows(tmp_path, "conversations") == []


def cleanup_store(tmp_path, now):
    from datetime import timedelta

    bind = create_engine(f"sqlite:///{tmp_path / 'cleanup-agent.db'}")
    for metadata in METADATA.values():
        metadata.create_all(bind)
    app_store = create_store("app", bind)
    made = {}
    for name, age, temporary in [
        ("old-temporary", timedelta(days=1, minutes=1), True),
        ("new-temporary", timedelta(hours=23), True),
        ("old-ordinary", timedelta(days=30), False),
    ]:
        made[name] = create_conversation(app_store, now - age, temporary).id
    return app_store, made


def test_the_daily_cleanup_asks_the_agent_to_delete_each_leftover(tmp_path):
    from datetime import datetime, timezone

    from implicity_api.modules.app import discard_expired_temporary_chats

    now = datetime(2026, 6, 10, 12, tzinfo=timezone.utc)
    app_store, made = cleanup_store(tmp_path, now)
    agent = FakeAgent()
    assert discard_expired_temporary_chats(app_store, now, lambda: agent) == 1
    # Only the leftover: not a recent temporary chat, not an ordinary one.
    assert agent.deleted == [made["old-temporary"]]


def test_the_daily_cleanup_deletes_a_chat_the_agent_could_not_handle(tmp_path):
    from datetime import datetime, timezone

    from implicity_api.modules.app import discard_expired_temporary_chats

    now = datetime(2026, 6, 10, 12, tzinfo=timezone.utc)
    app_store, made = cleanup_store(tmp_path, now)
    older = create_conversation(app_store, now.replace(month=5), True).id

    class Failing(FakeAgent):
        def delete_conversation(self, conversation_id):
            super().delete_conversation(conversation_id)
            if conversation_id == older:
                raise RuntimeError("the agent store is unavailable")
            return True

    agent = Failing()
    assert discard_expired_temporary_chats(app_store, now, lambda: agent) == 2
    assert sorted(agent.deleted) == sorted([made["old-temporary"], older])
    # Both leftovers are gone at once; the one the Agent refused is kept as an id.
    remaining = {row.id for row in app_store.list(Conversation)}
    assert remaining == {made["new-temporary"], made["old-ordinary"]}


def test_the_cleanup_removes_chats_without_touching_the_agents_storage(tmp_path):
    from datetime import datetime, timezone

    from implicity_api.models.app import Conversation as AppConversation
    from implicity_api.stores.app import discard_expired_temporary_chats

    now = datetime.now(timezone.utc)
    bind = create_engine(f"sqlite:///{tmp_path / 'app-only.db'}")
    # Only the App's own tables exist: any query of the Agent's would fail.
    METADATA["app"].create_all(bind)
    app_store = create_store("app", bind)
    old = create_conversation(app_store, now.replace(year=2020), True).id
    kept = create_conversation(app_store, now, False).id
    agent = FakeAgent()
    assert discard_expired_temporary_chats(lambda: agent, bind) == 1
    assert agent.deleted == [old]
    assert [row.id for row in app_store.list(AppConversation)] == [kept]


def test_housekeeping_has_the_agent_retry_what_hermes_has_not_confirmed(tmp_path):
    import asyncio

    from implicity_api.app import cleanup_temporary_chats
    from implicity_api.models.agent import PendingDeletion

    bind = create_engine(f"sqlite:///{tmp_path / 'housekeeping.db'}")
    for metadata in METADATA.values():
        metadata.create_all(bind)
    agent = FakeAgent()
    agent.retried = 0
    agent.retry_pending_deletions = lambda: setattr(agent, "retried", agent.retried + 1)
    asyncio.run(cleanup_temporary_chats(lambda: agent, bind))
    assert agent.retried == 0
    create_store("agent", bind).put(
        PendingDeletion(
            id="550e8400-e29b-41d4-a716-446655440700", session_id=None, data={}
        )
    )
    asyncio.run(cleanup_temporary_chats(lambda: agent, bind))
    assert agent.retried == 1


def test_a_temporary_chat_is_started_as_one_and_carries_its_earlier_turns(tmp_path):
    agent = FakeAgent()
    with make_client(tmp_path, agent) as client:
        temporary = client.post("/api/conversations", json={"temporary": True}).json()
        ordinary = client.post("/api/conversations").json()
        assert agent.temporary == {temporary["id"]}
        for conversation in (temporary, temporary, ordinary, ordinary):
            assert send(client, conversation["id"]).status_code == 200
        by_chat = {}
        for conversation_id, message in agent.admitted:
            by_chat.setdefault(conversation_id, []).append(message.history)
        # Hermes keeps nothing for a temporary chat: each turn brings the earlier ones.
        assert by_chat[temporary["id"]] == [
            (),
            (("user", "Hello"), ("assistant", "Hi")),
        ]
        # An ordinary chat is unchanged: Hermes keeps its conversation.
        assert by_chat[ordinary["id"]] == [(), ()]
