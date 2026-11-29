import json
import logging

import anyio
import httpx
from fastapi.testclient import TestClient
from implicity_api.app import create_app
from implicity_api.models.app import Message, MessageSpec
from implicity_api.models.metadata import METADATA
from implicity_api.modules.agent import Quota, QuotaWindow
from implicity_api.modules.app import attach_message_spec, save_message_spec
from implicity_api.modules.app.chat import create_conversation, save_message
from implicity_api.persistence import create_store
from sqlalchemy import create_engine, event
from starlette.requests import ClientDisconnect

SESSION_ID = "550e8400-e29b-41d4-a716-446655440099"


class FakeAgent:
    def __init__(self):
        self.started = []
        self.deleted = []
        self.temporary = set()
        self.admitted = []

    def start_conversation(self, conversation_id, temporary=False):
        self.started.append(conversation_id)
        if temporary:
            self.temporary.add(conversation_id)

    def delete_conversation(self, conversation_id):
        self.deleted.append(conversation_id)
        return True

    def retry_pending_deletions(self):
        return 0

    def send(self, _conversation_id, message):
        async def parts():
            assert message.text == "Hello"
            yield {"type": "start", "messageId": "assistant"}
            yield {"type": "text-start", "id": "text"}
            yield {"type": "text-delta", "id": "text", "delta": "Hi"}
            yield {"type": "text-end", "id": "text"}
            yield {"type": "finish"}

        return parts()

    def admit(self, conversation_id, message):
        self.__dict__.setdefault("admitted", []).append((conversation_id, message))
        return self.send(conversation_id, message), lambda: None

    def cancel(self, _conversation_id):
        pass

    def quota(self):
        return Quota(
            "near_limit",
            (QuotaWindow("Weekly", 94, "2026-12-01T00:00:00Z"),),
            None,
            "2026-11-28T00:00:00Z",
        )


def test_quota_route_returns_agent_module_quota(tmp_path):
    bind = create_engine(f"sqlite:///{tmp_path / 'chat-quota.db'}")
    for metadata in METADATA.values():
        metadata.create_all(bind)

    with TestClient(
        create_app(chat_agent=FakeAgent(), app_store_override=create_store("app", bind))
    ) as client:
        assert client.get("/api/quota").json() == {
            "state": "near_limit",
            "windows": [
                {
                    "label": "Weekly",
                    "used_percent": 94,
                    "resets_at": "2026-12-01T00:00:00Z",
                }
            ],
            "resets_at": None,
            "checked_at": "2026-11-28T00:00:00Z",
        }


def test_chat_streams_and_conversation_reloads(tmp_path):
    bind = create_engine(f"sqlite:///{tmp_path / 'chat-api.db'}")
    for metadata in METADATA.values():
        metadata.create_all(bind)
    agent = FakeAgent()

    with TestClient(
        create_app(chat_agent=agent, app_store_override=create_store("app", bind))
    ) as client:
        created = client.post("/api/conversations").json()
        conversation_id = created["id"]
        response = client.post(
            "/api/chat",
            json={
                "id": conversation_id,
                "session_id": SESSION_ID,
                "messages": [
                    {"role": "user", "parts": [{"type": "text", "text": "Hello"}]}
                ],
            },
        )
        assert response.status_code == 200
        assert response.headers["x-vercel-ai-ui-message-stream"] == "v1"
        parts = [
            json.loads(line[6:])
            for line in response.text.splitlines()
            if line.startswith("data: {")
        ]
        assert {part["type"] for part in parts} >= {"text-delta", "finish"}

        loaded = client.get(f"/api/conversations/{conversation_id}").json()
        assert [
            (message["role"], message["content"]) for message in loaded["messages"]
        ] == [
            ("user", "Hello"),
            ("assistant", "Hi"),
        ]
        assert client.get("/api/conversations").json()[0]["id"] == conversation_id
        assert agent.started == [conversation_id]


def test_assistant_write_failure_is_sanitized_and_reported_to_the_client(
    tmp_path, monkeypatch, caplog
):
    import implicity_api.modules.app.chat as chat_module

    bind = create_engine(f"sqlite:///{tmp_path / 'chat-assistant-write-failure.db'}")
    for metadata in METADATA.values():
        metadata.create_all(bind)
    app_store = create_store("app", bind)
    original_save = chat_module.save_message

    def fail_assistant_write(store, conversation_id, session_id, role, content):
        if role == "assistant":
            raise RuntimeError(f"database rejected answer: {content}")
        return original_save(store, conversation_id, session_id, role, content)

    monkeypatch.setattr(chat_module, "save_message", fail_assistant_write)
    caplog.set_level(logging.ERROR, logger="implicity_api.app")
    with TestClient(
        create_app(chat_agent=FakeAgent(), app_store_override=app_store)
    ) as client:
        conversation_id = client.post("/api/conversations").json()["id"]
        response = client.post(
            "/api/chat",
            json={
                "id": conversation_id,
                "session_id": SESSION_ID,
                "messages": [
                    {"role": "user", "parts": [{"type": "text", "text": "Hello"}]}
                ],
            },
        )
        loaded = client.get(f"/api/conversations/{conversation_id}").json()["messages"]
    assert '"type":"error"' in response.text
    assert "Could not save the answer" in response.text
    terminal_parts = [
        json.loads(line[6:])
        for line in response.text.splitlines()
        if line.startswith("data: {")
    ]
    terminal_types = [part["type"] for part in terminal_parts]
    assert terminal_types.count("error") == 1
    assert terminal_types.count("finish") == 1
    assert terminal_types.index("error") < terminal_types.index("finish")
    assert terminal_types[-1] == "finish"
    assert response.text.count("data: [DONE]") == 1
    assert response.text.index('"type":"finish"') < response.text.index("data: [DONE]")
    assert [(row["role"], row["content"]) for row in loaded] == [("user", "Hello")]
    assert "Hi" not in caplog.text and "Hello" not in caplog.text


def test_conversation_loads_messages_across_session_ids(tmp_path):
    bind = create_engine(f"sqlite:///{tmp_path / 'chat-two-sessions.db'}")
    for metadata in METADATA.values():
        metadata.create_all(bind)
    app_store = create_store("app", bind)
    conversation = create_conversation(app_store)
    other_session_id = "550e8400-e29b-41d4-a716-446655440098"
    save_message(app_store, conversation.id, SESSION_ID, "user", "First session")
    save_message(
        app_store, conversation.id, other_session_id, "assistant", "Second session"
    )
    with TestClient(
        create_app(chat_agent=FakeAgent(), app_store_override=app_store)
    ) as client:
        loaded = client.get(f"/api/conversations/{conversation.id}").json()
    assert [message["content"] for message in loaded["messages"]] == [
        "First session",
        "Second session",
    ]
    assert {row.session_id for row in app_store.list(Message)} == {
        SESSION_ID,
        other_session_id,
    }


def test_post_chat_checks_conversation_without_listing_messages(tmp_path):
    bind = create_engine(f"sqlite:///{tmp_path / 'chat-exists-only.db'}")
    for metadata in METADATA.values():
        metadata.create_all(bind)
    inner = create_store("app", bind)

    message_reads = []
    event.listen(
        bind,
        "before_cursor_execute",
        lambda _conn, _cursor, sql, _params, _context, _many: message_reads.append(sql)
        if sql.lstrip().upper().startswith("SELECT") and "FROM messages" in sql
        else None,
    )
    app_store = inner
    with TestClient(
        create_app(chat_agent=FakeAgent(), app_store_override=app_store)
    ) as client:
        conversation_id = client.post("/api/conversations").json()["id"]
        response = client.post(
            "/api/chat",
            json={
                "id": conversation_id,
                "session_id": SESSION_ID,
                "messages": [
                    {"role": "user", "parts": [{"type": "text", "text": "Hello"}]}
                ],
            },
        )
    assert response.status_code == 200
    assert message_reads == []


def test_chat_rejects_non_user_last_message(tmp_path):
    bind = create_engine(f"sqlite:///{tmp_path / 'chat-invalid.db'}")
    for metadata in METADATA.values():
        metadata.create_all(bind)
    with TestClient(
        create_app(chat_agent=FakeAgent(), app_store_override=create_store("app", bind))
    ) as client:
        conversation_id = client.post("/api/conversations").json()["id"]
        response = client.post(
            "/api/chat",
            json={"id": conversation_id, "session_id": SESSION_ID, "messages": []},
        )
        assert response.status_code == 422


def test_chat_accepts_more_than_four_valid_text_parts(tmp_path):
    bind = create_engine(f"sqlite:///{tmp_path / 'chat-parts.db'}")
    for metadata in METADATA.values():
        metadata.create_all(bind)
    with TestClient(
        create_app(chat_agent=FakeAgent(), app_store_override=create_store("app", bind))
    ) as client:
        conversation_id = client.post("/api/conversations").json()["id"]
        response = client.post(
            "/api/chat",
            json={
                "id": conversation_id,
                "session_id": SESSION_ID,
                "messages": [
                    {
                        "role": "user",
                        "parts": [
                            {"type": "text", "text": "He"},
                            {"type": "text", "text": "l"},
                            {"type": "text", "text": "l"},
                            {"type": "text", "text": "o"},
                            {"type": "text", "text": ""},
                        ],
                    }
                ],
            },
        )
        assert response.status_code == 200


def test_chat_rejects_malformed_message_parts(tmp_path):
    bind = create_engine(f"sqlite:///{tmp_path / 'chat-malformed-parts.db'}")
    for metadata in METADATA.values():
        metadata.create_all(bind)
    with TestClient(
        create_app(chat_agent=FakeAgent(), app_store_override=create_store("app", bind))
    ) as client:
        conversation_id = client.post("/api/conversations").json()["id"]
        response = client.post(
            "/api/chat",
            json={
                "id": conversation_id,
                "session_id": SESSION_ID,
                "messages": [{"role": "user", "parts": [{"type": "text", "text": 42}]}],
            },
        )
        assert response.status_code == 422
        assert response.json()["detail"] == "Message parts must be text"


def test_early_agent_failure_finishes_stream_without_saving_a_failed_turn(tmp_path):
    bind = create_engine(f"sqlite:///{tmp_path / 'chat-failed.db'}")
    for metadata in METADATA.values():
        metadata.create_all(bind)

    class MissingKeyAgent(FakeAgent):
        def admit(self, _conversation_id, _message):
            raise RuntimeError("Hermes API key is not configured")

        def send(self, _conversation_id, _message):
            async def parts():
                raise RuntimeError("Hermes API key is not configured")
                yield  # Make this an async generator.

            return parts()

    app_store = create_store("app", bind)
    with TestClient(
        create_app(chat_agent=MissingKeyAgent(), app_store_override=app_store)
    ) as client:
        conversation_id = client.post("/api/conversations").json()["id"]
        response = client.post(
            "/api/chat",
            json={
                "id": conversation_id,
                "session_id": SESSION_ID,
                "messages": [
                    {"role": "user", "parts": [{"type": "text", "text": "Hello"}]}
                ],
            },
        )
        parts = [
            json.loads(line[6:])
            for line in response.text.splitlines()
            if line.startswith("data: {")
        ]
        assert response.status_code == 200
        assert parts == [
            {"type": "error", "errorText": "Hermes API key is not configured."},
            {"type": "finish"},
        ]
        assert (
            client.get(f"/api/conversations/{conversation_id}").json()["messages"] == []
        )


def test_chat_stores_a_separator_between_text_items(tmp_path):
    bind = create_engine(f"sqlite:///{tmp_path / 'chat-text-items.db'}")
    for metadata in METADATA.values():
        metadata.create_all(bind)

    class MultipartAgent(FakeAgent):
        def send(self, _conversation_id, _message):
            async def parts():
                yield {"type": "start", "messageId": "assistant"}
                yield {"type": "text-delta", "id": "first", "delta": "Let me check."}
                yield {
                    "type": "text-delta",
                    "id": "second",
                    "delta": "```python\nprint(2)\n```",
                }
                yield {"type": "finish"}

            return parts()

    with TestClient(
        create_app(
            chat_agent=MultipartAgent(), app_store_override=create_store("app", bind)
        )
    ) as client:
        conversation_id = client.post("/api/conversations").json()["id"]
        client.post(
            "/api/chat",
            json={
                "id": conversation_id,
                "session_id": SESSION_ID,
                "messages": [
                    {"role": "user", "parts": [{"type": "text", "text": "Check this"}]}
                ],
            },
        )
        messages = client.get(f"/api/conversations/{conversation_id}").json()[
            "messages"
        ]
        assert messages[-1]["content"] == "Let me check.\n\n```python\nprint(2)\n```"


def test_render_result_is_attached_to_the_saved_assistant_message(tmp_path):
    bind = create_engine(f"sqlite:///{tmp_path / 'chat-spec.db'}")
    for metadata in METADATA.values():
        metadata.create_all(bind)
    app_store = create_store("app", bind)
    spec_id = save_message_spec(
        {"registry_version": 2, "root": "card", "elements": {}}, app_store
    )
    second_spec_id = save_message_spec(
        {"registry_version": 2, "root": "card", "elements": {}}, app_store
    )

    class RenderAgent(FakeAgent):
        def send(self, _conversation_id, message):
            async def parts():
                yield {"type": "start", "messageId": "assistant"}
                yield {
                    "type": "tool-input-start",
                    "toolCallId": "lookup",
                    "toolName": "lookup",
                }
                yield {
                    "type": "tool-output-available",
                    "toolCallId": "lookup",
                    "output": {"id": second_spec_id},
                }
                yield {
                    "type": "tool-input-start",
                    "toolCallId": "render-1",
                    "toolName": "mcp__implicity__render",
                }
                yield {
                    "type": "tool-output-available",
                    "toolCallId": "render-1",
                    "output": [
                        {
                            "type": "input_text",
                            "text": json.dumps({"result": json.dumps({"id": spec_id})}),
                        }
                    ],
                }
                yield {
                    "type": "tool-input-start",
                    "toolCallId": "render-2",
                    "toolName": "mcp__implicity__render",
                }
                yield {
                    "type": "tool-output-available",
                    "toolCallId": "render-2",
                    "output": [
                        {
                            "type": "input_text",
                            "text": json.dumps(
                                {"result": json.dumps({"id": second_spec_id})}
                            ),
                        }
                    ],
                }
                yield {"type": "text-delta", "id": "text", "delta": "Hi"}
                yield {"type": "finish"}

            return parts()

    with TestClient(
        create_app(chat_agent=RenderAgent(), app_store_override=app_store)
    ) as client:
        conversation_id = client.post("/api/conversations").json()["id"]
        response = client.post(
            "/api/chat",
            json={
                "id": conversation_id,
                "session_id": SESSION_ID,
                "messages": [
                    {"role": "user", "parts": [{"type": "text", "text": "Hello"}]}
                ],
            },
        )
        assert response.status_code == 200
        messages = client.get(f"/api/conversations/{conversation_id}").json()[
            "messages"
        ]
        assert messages[-1]["role"] == "assistant"
        assert (
            app_store.get(Message, messages[-1]["id"]).data["message_spec_id"]
            == spec_id
        )
        assert app_store.get(MessageSpec, spec_id).session_id == SESSION_ID
        assert app_store.get(MessageSpec, second_spec_id).session_id is None


def test_render_attachment_skips_missing_first_candidate_and_ignores_name_collision(
    tmp_path,
):
    bind = create_engine(f"sqlite:///{tmp_path / 'chat-render-candidates.db'}")
    for metadata in METADATA.values():
        metadata.create_all(bind)
    app_store = create_store("app", bind)
    valid_spec = save_message_spec(
        {"registry_version": 2, "root": "card", "elements": {}}, app_store
    )
    unrelated_spec = save_message_spec(
        {"registry_version": 2, "root": "card", "elements": {}}, app_store
    )
    claimed_spec = save_message_spec(
        {"registry_version": 2, "root": "card", "elements": {}}, app_store
    )
    existing_conversation = create_conversation(app_store)
    existing_message = save_message(
        app_store, existing_conversation.id, SESSION_ID, "assistant", "Existing"
    )
    attach_message_spec(existing_message.id, claimed_spec, app_store)

    class CandidateAgent(FakeAgent):
        def send(self, _conversation_id, _message):
            async def parts():
                yield {
                    "type": "tool-input-start",
                    "toolCallId": "bad",
                    "toolName": "other__render",
                }
                yield {
                    "type": "tool-output-available",
                    "toolCallId": "bad",
                    "output": {"id": unrelated_spec},
                }
                yield {
                    "type": "tool-input-start",
                    "toolCallId": "first",
                    "toolName": "mcp__implicity__render",
                }
                yield {
                    "type": "tool-output-available",
                    "toolCallId": "first",
                    "output": {"id": "missing-spec"},
                }
                yield {
                    "type": "tool-input-start",
                    "toolCallId": "claimed",
                    "toolName": "mcp__implicity__render",
                }
                yield {
                    "type": "tool-output-available",
                    "toolCallId": "claimed",
                    "output": {"id": claimed_spec},
                }
                yield {
                    "type": "tool-input-start",
                    "toolCallId": "second",
                    "toolName": "mcp__implicity__render",
                }
                yield {
                    "type": "tool-output-available",
                    "toolCallId": "second",
                    "output": {"id": valid_spec},
                }
                yield {"type": "finish"}

            return parts()

    with TestClient(
        create_app(chat_agent=CandidateAgent(), app_store_override=app_store)
    ) as client:
        conversation_id = client.post("/api/conversations").json()["id"]
        client.post(
            "/api/chat",
            json={
                "id": conversation_id,
                "session_id": SESSION_ID,
                "messages": [
                    {"role": "user", "parts": [{"type": "text", "text": "Hello"}]}
                ],
            },
        )
        messages = client.get(f"/api/conversations/{conversation_id}").json()[
            "messages"
        ]
    assert (
        app_store.get(Message, messages[-1]["id"]).data["message_spec_id"] == valid_spec
    )
    assert app_store.get(MessageSpec, unrelated_spec).session_id is None
    assert app_store.get(MessageSpec, claimed_spec).session_id == SESSION_ID


def test_render_only_turn_saves_an_empty_assistant_message(tmp_path):
    bind = create_engine(f"sqlite:///{tmp_path / 'chat-render-only.db'}")
    for metadata in METADATA.values():
        metadata.create_all(bind)
    app_store = create_store("app", bind)
    spec_id = save_message_spec(
        {"registry_version": 2, "root": "card", "elements": {}}, app_store
    )

    class RenderOnlyAgent(FakeAgent):
        def send(self, _conversation_id, _message):
            async def parts():
                yield {
                    "type": "tool-input-start",
                    "toolCallId": "render-1",
                    "toolName": "mcp__implicity__render",
                }
                yield {
                    "type": "tool-output-available",
                    "toolCallId": "render-1",
                    "output": [
                        {
                            "type": "input_text",
                            "text": json.dumps({"result": json.dumps({"id": spec_id})}),
                        }
                    ],
                }
                yield {"type": "finish"}

            return parts()

    with TestClient(
        create_app(chat_agent=RenderOnlyAgent(), app_store_override=app_store)
    ) as client:
        conversation_id = client.post("/api/conversations").json()["id"]
        response = client.post(
            "/api/chat",
            json={
                "id": conversation_id,
                "session_id": SESSION_ID,
                "messages": [
                    {"role": "user", "parts": [{"type": "text", "text": "Hello"}]}
                ],
            },
        )
        assert response.status_code == 200
        messages = client.get(f"/api/conversations/{conversation_id}").json()[
            "messages"
        ]
        assert [(message["role"], message["content"]) for message in messages] == [
            ("user", "Hello"),
            ("assistant", ""),
        ]
        assert (
            app_store.get(Message, messages[-1]["id"]).data["message_spec_id"]
            == spec_id
        )


def test_unexpected_relay_error_is_logged_without_prompt_or_credentials(
    tmp_path, caplog
):
    bind = create_engine(f"sqlite:///{tmp_path / 'chat-relay-error.db'}")
    for metadata in METADATA.values():
        metadata.create_all(bind)

    class BrokenAgent(FakeAgent):
        def send(self, _conversation_id, _message):
            async def parts():
                raise ZeroDivisionError("private prompt and secret-key")
                yield

            return parts()

    with TestClient(
        create_app(
            chat_agent=BrokenAgent(), app_store_override=create_store("app", bind)
        )
    ) as client:
        conversation_id = client.post("/api/conversations").json()["id"]
        response = client.post(
            "/api/chat",
            json={
                "id": conversation_id,
                "session_id": SESSION_ID,
                "messages": [
                    {
                        "role": "user",
                        "parts": [{"type": "text", "text": "private prompt"}],
                    }
                ],
            },
        )
        assert '"type":"error"' in response.text
        assert "The answer could not be loaded. Try again." in response.text
        assert '"type":"finish"' in response.text
    assert "Chat relay failed" in caplog.text
    assert "private prompt" not in caplog.text
    assert "secret-key" not in caplog.text


def test_unexpected_admission_error_is_logged_without_prompt_or_credentials(
    tmp_path, caplog
):
    bind = create_engine(f"sqlite:///{tmp_path / 'chat-admission-error.db'}")
    for metadata in METADATA.values():
        metadata.create_all(bind)

    class BrokenAdmissionAgent(FakeAgent):
        def admit(self, _conversation_id, _message):
            raise RuntimeError("private prompt and secret-key")

    with TestClient(
        create_app(
            chat_agent=BrokenAdmissionAgent(),
            app_store_override=create_store("app", bind),
        )
    ) as client:
        conversation_id = client.post("/api/conversations").json()["id"]
        response = client.post(
            "/api/chat",
            json={
                "id": conversation_id,
                "session_id": SESSION_ID,
                "messages": [
                    {
                        "role": "user",
                        "parts": [{"type": "text", "text": "private prompt"}],
                    }
                ],
            },
        )
        assert "The agent could not start this turn." in response.text
        assert '"type":"finish"' in response.text
    assert "Chat admission failed" in caplog.text
    assert "private prompt" not in caplog.text
    assert "secret-key" not in caplog.text


def test_api_disconnect_saves_partial_answer_and_allows_another_turn(tmp_path):
    bind = create_engine(f"sqlite:///{tmp_path / 'chat-disconnect.db'}")
    for metadata in METADATA.values():
        metadata.create_all(bind)
    app_store = create_store("app", bind)
    spec_id = save_message_spec(
        {"registry_version": 2, "root": "card", "elements": {}}, app_store
    )

    class DisconnectAgent(FakeAgent):
        def __init__(self):
            super().__init__()
            self.cancelled = False
            self.calls = 0

        def send(self, _conversation_id, _message):
            self.calls += 1

            async def parts():
                yield {
                    "type": "tool-input-start",
                    "toolCallId": "render-1",
                    "toolName": "mcp__implicity__render",
                }
                yield {
                    "type": "tool-output-available",
                    "toolCallId": "render-1",
                    "output": {"id": spec_id},
                }
                yield {"type": "start", "messageId": f"assistant-{self.calls}"}
                yield {
                    "type": "text-delta",
                    "id": "text",
                    "delta": "Partial" if self.calls == 1 else "Complete",
                }
                if self.calls == 1:
                    await anyio.sleep_forever()
                yield {"type": "finish"}

            return parts()

        def cancel(self, _conversation_id):
            self.cancelled = True

    agent = DisconnectAgent()
    app = create_app(chat_agent=agent, app_store_override=app_store)
    conversation = create_conversation(app_store)
    agent.start_conversation(conversation.id)

    async def check():
        body = json.dumps(
            {
                "id": conversation.id,
                "session_id": SESSION_ID,
                "messages": [
                    {"role": "user", "parts": [{"type": "text", "text": "Hello"}]}
                ],
            }
        ).encode()
        disconnected = anyio.Event()
        received_request = False

        async def receive():
            nonlocal received_request
            if not received_request:
                received_request = True
                return {"type": "http.request", "body": body, "more_body": False}
            await disconnected.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            if message[
                "type"
            ] == "http.response.body" and b'"delta":"Partial"' in message.get(
                "body", b""
            ):
                disconnected.set()

        await app(
            {
                "type": "http",
                "asgi": {"version": "3.0"},
                "http_version": "1.1",
                "method": "POST",
                "scheme": "http",
                "path": "/api/chat",
                "raw_path": b"/api/chat",
                "query_string": b"",
                "headers": [(b"content-type", b"application/json")],
                "server": ("test", 80),
                "client": ("127.0.0.1", 1234),
            },
            receive,
            send,
        )
        assert agent.cancelled
        messages = app_store.get(Message, app_store.list(Message)[-1].id)
        assert messages.data["content"] == "Partial"
        assert messages.data["message_spec_id"] == spec_id
        assert app_store.get(MessageSpec, spec_id).session_id == SESSION_ID
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.post(
                "/api/chat",
                json={
                    "id": conversation.id,
                    "session_id": SESSION_ID,
                    "messages": [
                        {"role": "user", "parts": [{"type": "text", "text": "Again"}]}
                    ],
                },
            )
        assert response.status_code == 200
        assert "Complete" in response.text

    anyio.run(check)


def test_send_disconnect_persists_partial_answer_and_render_spec(tmp_path):
    bind = create_engine(f"sqlite:///{tmp_path / 'chat-send-disconnect.db'}")
    for metadata in METADATA.values():
        metadata.create_all(bind)
    app_store = create_store("app", bind)
    spec_id = save_message_spec(
        {"registry_version": 2, "root": "card", "elements": {}}, app_store
    )

    class DisconnectAgent(FakeAgent):
        def __init__(self):
            self.cancelled = False

        def send(self, _conversation_id, _message):
            async def parts():
                yield {
                    "type": "tool-input-start",
                    "toolCallId": "render-1",
                    "toolName": "mcp__implicity__render",
                }
                yield {
                    "type": "tool-output-available",
                    "toolCallId": "render-1",
                    "output": {"id": spec_id},
                }
                yield {"type": "text-delta", "id": "text", "delta": "Partial"}
                await anyio.sleep_forever()

            return parts()

        def cancel(self, _conversation_id):
            self.cancelled = True

    agent = DisconnectAgent()
    app = create_app(chat_agent=agent, app_store_override=app_store)
    conversation = create_conversation(app_store)
    body = json.dumps(
        {
            "id": conversation.id,
            "session_id": SESSION_ID,
            "messages": [
                {"role": "user", "parts": [{"type": "text", "text": "Hello"}]}
            ],
        }
    ).encode()

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(message):
        if message[
            "type"
        ] == "http.response.body" and b'"delta":"Partial"' in message.get("body", b""):
            raise OSError("client disconnected")

    async def check():
        try:
            await app(
                {
                    "type": "http",
                    "asgi": {"version": "3.0", "spec_version": "2.4"},
                    "http_version": "1.1",
                    "method": "POST",
                    "scheme": "http",
                    "path": "/api/chat",
                    "raw_path": b"/api/chat",
                    "query_string": b"",
                    "headers": [(b"content-type", b"application/json")],
                    "server": ("test", 80),
                    "client": ("127.0.0.1", 1234),
                },
                receive,
                send,
            )
        except ClientDisconnect:
            pass

    anyio.run(check)
    messages = app_store.list(Message)
    assistant = next(
        message for message in messages if message.data["role"] == "assistant"
    )
    assert agent.cancelled
    assert assistant.data["content"] == "Partial"
    assert assistant.data["message_spec_id"] == spec_id
    assert app_store.get(MessageSpec, spec_id).session_id == SESSION_ID


def test_blocked_asgi_23_send_disconnect_closes_and_persists_before_next_turn(tmp_path):
    bind = create_engine(f"sqlite:///{tmp_path / 'chat-blocked-send.db'}")
    for metadata in METADATA.values():
        metadata.create_all(bind)
    app_store = create_store("app", bind)
    spec_id = save_message_spec(
        {"registry_version": 2, "root": "card", "elements": {}}, app_store
    )

    class BlockedSendAgent(FakeAgent):
        def __init__(self):
            super().__init__()
            self.calls = 0
            self.cancelled_calls = []

        def send(self, _conversation_id, _message):
            self.calls += 1
            call = self.calls

            async def parts():
                if call == 1:
                    yield {
                        "type": "tool-input-start",
                        "toolCallId": "render",
                        "toolName": "mcp__implicity__render",
                    }
                    yield {
                        "type": "tool-output-available",
                        "toolCallId": "render",
                        "output": {"id": spec_id},
                    }
                yield {
                    "type": "text-delta",
                    "id": "text",
                    "delta": "Partial" if call == 1 else "Complete",
                }
                if call == 1:
                    await anyio.sleep_forever()
                yield {"type": "finish"}

            return parts()

        def cancel(self, _conversation_id):
            self.cancelled_calls.append(self.calls)

    agent = BlockedSendAgent()
    app = create_app(chat_agent=agent, app_store_override=app_store)
    conversation = create_conversation(app_store)
    body = json.dumps(
        {
            "id": conversation.id,
            "session_id": SESSION_ID,
            "messages": [
                {"role": "user", "parts": [{"type": "text", "text": "Hello"}]}
            ],
        }
    ).encode()
    send_blocked = anyio.Event()
    request_sent = False

    async def receive():
        nonlocal request_sent
        if not request_sent:
            request_sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        await send_blocked.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        if message[
            "type"
        ] == "http.response.body" and b'"delta":"Partial"' in message.get("body", b""):
            send_blocked.set()
            await anyio.sleep_forever()

    async def check():
        await app(
            {
                "type": "http",
                "asgi": {"version": "3.0", "spec_version": "2.3"},
                "http_version": "1.1",
                "method": "POST",
                "scheme": "http",
                "path": "/api/chat",
                "raw_path": b"/api/chat",
                "query_string": b"",
                "headers": [(b"content-type", b"application/json")],
                "server": ("test", 80),
                "client": ("127.0.0.1", 1234),
            },
            receive,
            send,
        )

    anyio.run(check)
    assistants = [
        message
        for message in app_store.list(Message)
        if message.data["role"] == "assistant"
    ]
    assert len(assistants) == 1
    assert assistants[0].data["content"] == "Partial"
    assert assistants[0].data["message_spec_id"] == spec_id
    assert app_store.get(MessageSpec, spec_id).session_id == SESSION_ID
    assert agent.cancelled_calls == [1]

    with TestClient(app) as client:
        response = client.post(
            "/api/chat",
            json={
                "id": conversation.id,
                "session_id": SESSION_ID,
                "messages": [
                    {"role": "user", "parts": [{"type": "text", "text": "Again"}]}
                ],
            },
        )
    assert "Complete" in response.text
    assert agent.cancelled_calls == [1]


def test_asgi_24_error_send_disconnect_does_not_duplicate_partial_reply(tmp_path):
    bind = create_engine(f"sqlite:///{tmp_path / 'chat-error-send-disconnect.db'}")
    for metadata in METADATA.values():
        metadata.create_all(bind)
    app_store = create_store("app", bind)
    spec_id = save_message_spec(
        {"registry_version": 2, "root": "card", "elements": {}}, app_store
    )

    class ErrorThenCompleteAgent(FakeAgent):
        def __init__(self):
            super().__init__()
            self.calls = 0
            self.cancelled_calls = []

        def send(self, _conversation_id, _message):
            self.calls += 1
            call = self.calls

            async def parts():
                if call == 1:
                    yield {
                        "type": "tool-input-start",
                        "toolCallId": "render",
                        "toolName": "mcp__implicity__render",
                    }
                    yield {
                        "type": "tool-output-available",
                        "toolCallId": "render",
                        "output": {"id": spec_id},
                    }
                    yield {"type": "text-delta", "id": "text", "delta": "Partial"}
                    raise RuntimeError("upstream failed")
                yield {"type": "text-delta", "id": "text", "delta": "Complete"}
                yield {"type": "finish"}

            return parts()

        def cancel(self, _conversation_id):
            self.cancelled_calls.append(self.calls)

    agent = ErrorThenCompleteAgent()
    app = create_app(chat_agent=agent, app_store_override=app_store)
    conversation = create_conversation(app_store)
    body = json.dumps(
        {
            "id": conversation.id,
            "session_id": SESSION_ID,
            "messages": [
                {"role": "user", "parts": [{"type": "text", "text": "Hello"}]}
            ],
        }
    ).encode()

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(message):
        if message["type"] == "http.response.body" and b'"type":"error"' in message.get(
            "body", b""
        ):
            raise OSError("client disconnected during error")

    async def check():
        try:
            await app(
                {
                    "type": "http",
                    "asgi": {"version": "3.0", "spec_version": "2.4"},
                    "http_version": "1.1",
                    "method": "POST",
                    "scheme": "http",
                    "path": "/api/chat",
                    "raw_path": b"/api/chat",
                    "query_string": b"",
                    "headers": [(b"content-type", b"application/json")],
                    "server": ("test", 80),
                    "client": ("127.0.0.1", 1234),
                },
                receive,
                send,
            )
        except ClientDisconnect:
            pass

    anyio.run(check)
    assistants = [
        message
        for message in app_store.list(Message)
        if message.data["role"] == "assistant"
    ]
    assert len(assistants) == 1
    assert assistants[0].data["content"] == "Partial"
    assert assistants[0].data["message_spec_id"] == spec_id
    assert agent.cancelled_calls == []

    with TestClient(app) as client:
        response = client.post(
            "/api/chat",
            json={
                "id": conversation.id,
                "session_id": SESSION_ID,
                "messages": [
                    {"role": "user", "parts": [{"type": "text", "text": "Again"}]}
                ],
            },
        )
    assert "Complete" in response.text
    assert agent.cancelled_calls == []


def test_api_disconnect_before_first_event_keeps_the_admitted_prompt(tmp_path):
    bind = create_engine(f"sqlite:///{tmp_path / 'chat-before-first-event.db'}")
    for metadata in METADATA.values():
        metadata.create_all(bind)
    app_store = create_store("app", bind)
    received_prompt = anyio.Event()

    class HeldAgent(FakeAgent):
        def admit(self, conversation_id, message):
            return self.send(conversation_id, message), lambda: None

        def send(self, _conversation_id, _message):
            async def parts():
                received_prompt.set()
                await anyio.sleep_forever()
                yield {"type": "text-delta", "id": "text", "delta": "unreachable"}

            return parts()

        def cancel(self, _conversation_id):
            pass

    app = create_app(chat_agent=HeldAgent(), app_store_override=app_store)
    conversation = create_conversation(app_store)

    async def check():
        body = json.dumps(
            {
                "id": conversation.id,
                "session_id": SESSION_ID,
                "messages": [
                    {
                        "role": "user",
                        "parts": [{"type": "text", "text": "Keep this prompt"}],
                    }
                ],
            }
        ).encode()
        sent = False

        async def receive():
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            await received_prompt.wait()
            return {"type": "http.disconnect"}

        async def send(_message):
            pass

        await app(
            {
                "type": "http",
                "asgi": {"version": "3.0"},
                "http_version": "1.1",
                "method": "POST",
                "scheme": "http",
                "path": "/api/chat",
                "raw_path": b"/api/chat",
                "query_string": b"",
                "headers": [(b"content-type", b"application/json")],
                "server": ("test", 80),
                "client": ("127.0.0.1", 1234),
            },
            receive,
            send,
        )

    anyio.run(check)
    messages = app_store.list(Message)
    assert [
        (message.data["role"], message.data["content"]) for message in messages
    ] == [("user", "Keep this prompt")]


def test_response_start_failure_releases_the_turn_and_keeps_the_prompt(tmp_path):
    bind = create_engine(f"sqlite:///{tmp_path / 'chat-response-start-failure.db'}")
    for metadata in METADATA.values():
        metadata.create_all(bind)
    app_store = create_store("app", bind)

    class LockAgent(FakeAgent):
        active = False

        def admit(self, conversation_id, _message):
            if self.active:
                raise RuntimeError("Conversation is already streaming")
            self.active = True

            async def parts():
                yield {"type": "finish"}

            def release():
                self.active = False

            return parts(), release

    agent = LockAgent()
    app = create_app(chat_agent=agent, app_store_override=app_store)
    conversation = create_conversation(app_store)
    agent.start_conversation(conversation.id)

    async def check():
        body = json.dumps(
            {
                "id": conversation.id,
                "session_id": SESSION_ID,
                "messages": [
                    {"role": "user", "parts": [{"type": "text", "text": "Keep prompt"}]}
                ],
            }
        ).encode()
        sent = False

        async def receive():
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            return {"type": "http.disconnect"}

        async def fail_start(message):
            if message["type"] == "http.response.start":
                raise RuntimeError("peer closed before headers")

        try:
            await app(
                {
                    "type": "http",
                    "asgi": {"version": "3.0"},
                    "http_version": "1.1",
                    "method": "POST",
                    "scheme": "http",
                    "path": "/api/chat",
                    "raw_path": b"/api/chat",
                    "query_string": b"",
                    "headers": [(b"content-type", b"application/json")],
                    "server": ("test", 80),
                    "client": ("127.0.0.1", 1234),
                },
                receive,
                fail_start,
            )
        except RuntimeError as error:
            assert str(error) == "peer closed before headers"
        assert agent.active is False
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.post(
                "/api/chat",
                json={
                    "id": conversation.id,
                    "session_id": SESSION_ID,
                    "messages": [
                        {"role": "user", "parts": [{"type": "text", "text": "Hello"}]}
                    ],
                },
            )
        assert response.status_code == 200

    anyio.run(check)
    assert [
        (row.data["role"], row.data["content"]) for row in app_store.list(Message)
    ] == [("user", "Keep prompt"), ("user", "Hello")]
