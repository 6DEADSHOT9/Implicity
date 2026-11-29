import asyncio
import json
import socket
import threading
import time
from contextlib import aclosing, contextmanager
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import anyio
import pytest
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.testclient import TestClient
from implicity_api.app import create_app
from implicity_api.models.agent import AgentSession, Base, PendingDeletion, QuotaLog
from implicity_api.models.app import Message
from implicity_api.models.metadata import METADATA
from implicity_api.modules import agent as agent_module
from implicity_api.modules.agent import (
    AI_SDK_STREAM_HEADERS,
    HermesAgent,
    PromptContext,
    Quota,
    QuotaSettings,
    SkillResult,
    UserMessage,
    stream_sse,
)
from implicity_api.modules.app.chat import create_conversation
from implicity_api.persistence import create_store
from sqlalchemy import create_engine


def _usage_payload(windows, *, limit=None):
    row = {"is_current": True, "usage": {"windows": windows}}
    if limit is not None:
        row["limit"] = limit
    return {"providers": [{"is_current": False}, row]}


def _window(percent, *, scope="account", resets_at="2026-12-01T12:00:00+00:00"):
    return {
        "label": "Weekly",
        "used_percent": percent,
        "resets_at": resets_at,
        "scope": scope,
    }


@contextmanager
def _serve_hermes(app):
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 5
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.01)
    assert server.started
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=5)


@pytest.fixture
def fake_hermes():
    app = FastAPI()
    received = []
    stream_started = threading.Event()
    stream_closed = threading.Event()

    @app.post("/v1/responses")
    async def responses(request: Request):
        payload = await request.json()
        received.append((dict(request.headers), payload))
        if not payload.get("stream"):
            return JSONResponse(
                {
                    "id": "skill-response",
                    "status": "completed",
                    "output": [],
                    "usage": {
                        "input_tokens": 2,
                        "output_tokens": 1,
                        "total_tokens": 3,
                    },
                }
            )
        events = [
            {"type": "response.created", "response": {"id": "resp-1"}},
            {
                "type": "response.output_item.added",
                "item": {"type": "message", "id": "msg-1"},
            },
            {
                "type": "response.output_text.delta",
                "item_id": "msg-1",
                "delta": "hello",
            },
            {
                "type": "response.output_item.done",
                "item": {"type": "message", "id": "msg-1"},
            },
            {
                "type": "response.output_item.added",
                "item": {"type": "reasoning", "id": "reason-1"},
            },
            {
                "type": "response.reasoning_summary_part.added",
                "item_id": "reason-1",
                "output_index": 0,
                "summary_index": 0,
            },
            {
                "type": "response.reasoning_summary_text.delta",
                "item_id": "reason-1",
                "output_index": 0,
                "summary_index": 0,
                "delta": "briefly",
            },
            {
                "type": "response.reasoning_summary_part.done",
                "item_id": "reason-1",
                "output_index": 0,
                "summary_index": 0,
            },
            {
                "type": "response.reasoning_summary_part.added",
                "item_id": "reason-1",
                "output_index": 0,
                "summary_index": 1,
            },
            {
                "type": "response.reasoning_summary_text.delta",
                "item_id": "reason-1",
                "output_index": 0,
                "summary_index": 1,
                "delta": "briefly again",
            },
            {
                "type": "response.reasoning_summary_part.done",
                "item_id": "reason-1",
                "output_index": 0,
                "summary_index": 1,
            },
            {
                "type": "response.output_item.done",
                "item": {"type": "reasoning", "id": "reason-1"},
            },
            {
                "type": "response.output_item.added",
                "item": {
                    "type": "function_call",
                    "id": "item-call-1",
                    "call_id": "call-1",
                    "name": "lookup",
                },
            },
            {
                "type": "response.output_item.done",
                "item": {
                    "type": "function_call",
                    "id": "item-call-1",
                    "call_id": "call-1",
                    "name": "lookup",
                    "arguments": '{"q":"x"}',
                },
            },
            {
                "type": "response.output_item.done",
                "item": {
                    "type": "function_call_output",
                    "call_id": "call-1",
                    "output": [{"type": "input_text", "text": "found"}],
                },
            },
            {
                "type": "response.completed",
                "response": {"id": "resp-1", "usage": {"total_tokens": 8}},
            },
        ]

        async def body():
            if payload["input"] == "partial-held":
                for event in [
                    {"type": "response.created", "response": {"id": "partial"}},
                    {
                        "type": "response.output_item.added",
                        "item": {"type": "message", "id": "partial-message"},
                    },
                    {
                        "type": "response.output_text.delta",
                        "item_id": "partial-message",
                        "delta": "Partial",
                    },
                ]:
                    yield f"data: {json.dumps(event)}\n\n"
                stream_started.set()
                try:
                    await asyncio.Future()
                except asyncio.CancelledError:
                    stream_closed.set()
                    raise
                return
            if payload["input"] in {"slow", "held"}:
                try:
                    if payload["input"] == "slow":
                        created = {
                            "type": "response.created",
                            "response": {"id": "slow"},
                        }
                        yield f"data: {json.dumps(created)}\n\n"
                    stream_started.set()
                    await asyncio.Future()
                except asyncio.CancelledError:
                    stream_closed.set()
                    raise
                return
            if payload["input"] in {"truncated", "done-only"}:
                for event in events[:10]:
                    yield f"data: {json.dumps(event)}\n\n"
                if payload["input"] == "done-only":
                    yield "data: [DONE]\n\n"
                return
            if payload["input"] == "bad-event":
                for event in events[:2]:
                    yield f"data: {json.dumps(event)}\n\n"
                yield "data: {not-json}\n\n"
                return
            if payload["input"] == "midstream-error":
                for event in events[:3]:
                    yield f"data: {json.dumps(event)}\n\n"
                raise RuntimeError("simulated Hermes restart")
            for event in events:
                yield f"data: {json.dumps(event)}\n\n"
            yield "data: [DONE]\n\n"

        return StreamingResponse(body(), media_type="text/event-stream")

    with _serve_hermes(app) as base_url:
        yield base_url, received, stream_started, stream_closed


def test_agent_streams_parts_and_reuses_its_hermes_conversation(fake_hermes, tmp_path):
    base_url, received, _, _ = fake_hermes
    bind = create_engine(f"sqlite:///{tmp_path / 'agent.db'}")
    Base.metadata.create_all(bind)
    store = create_store("agent", bind)
    agent = HermesAgent(store, base_url, "test-key")
    conversation_id = "550e8400-e29b-41d4-a716-446655440000"
    context = PromptContext(current_state_instructions="Keep the answer brief.")
    agent.start_conversation(conversation_id, context)
    agent.start_conversation(conversation_id, context)
    restarted = HermesAgent(store, base_url, "test-key")

    async def collect():
        return [
            part async for part in restarted.send(conversation_id, UserMessage("Hi"))
        ]

    parts = asyncio.run(collect())
    types = [part["type"] for part in parts]
    assert types == [
        "start",
        "text-start",
        "text-delta",
        "text-end",
        "reasoning-start",
        "reasoning-delta",
        "reasoning-end",
        "reasoning-start",
        "reasoning-delta",
        "reasoning-end",
        "tool-input-start",
        "tool-input-available",
        "tool-output-available",
        "finish",
    ]
    reasoning_ids = [part["id"] for part in parts if part["type"] == "reasoning-start"]
    assert len(set(reasoning_ids)) == 2
    assert [
        part["id"] for part in parts if part["type"] == "reasoning-end"
    ] == reasoning_ids
    assert AI_SDK_STREAM_HEADERS == {"x-vercel-ai-ui-message-stream": "v1"}
    request = received[0][1]
    assert received[0][0]["authorization"] == "Bearer test-key"
    assert request["input"] == "Hi"
    assert request["instructions"] == json.dumps(asdict(context), separators=(",", ":"))
    session = store.get(AgentSession, conversation_id)
    assert request["conversation"] == session.data["hermes_session_id"]
    assert request["conversation"] != conversation_id


@pytest.mark.parametrize(
    "message", ["slow", "held"], ids=["after-start", "before-start"]
)
def test_cancel_ends_the_agent_stream(fake_hermes, tmp_path, message):
    base_url, _, stream_started, stream_closed = fake_hermes
    bind = create_engine(f"sqlite:///{tmp_path / 'cancel.db'}")
    Base.metadata.create_all(bind)
    store = create_store("agent", bind)
    agent = HermesAgent(store, base_url, "test-key")
    conversation_id = "550e8400-e29b-41d4-a716-446655440001"
    agent.start_conversation(conversation_id)

    async def cancel():
        stream = agent.send(conversation_id, UserMessage(message))
        async with aclosing(stream):
            if message == "slow":
                assert (await anext(stream))["type"] == "start"

            async def collect():
                return [part async for part in stream]

            async with asyncio.TaskGroup() as tasks:
                parts = tasks.create_task(collect())
                if message == "held":
                    assert await asyncio.to_thread(stream_started.wait, 3)
                agent.cancel(conversation_id)
                return await asyncio.wait_for(parts, timeout=3)

    parts = asyncio.run(cancel())
    assert [part["type"] for part in parts] == ["abort", "finish"]
    assert stream_closed.wait(timeout=3)


def test_second_send_is_refused_while_the_first_stream_is_active(fake_hermes, tmp_path):
    base_url, _, _, _ = fake_hermes
    bind = create_engine(f"sqlite:///{tmp_path / 'concurrent.db'}")
    Base.metadata.create_all(bind)
    agent = HermesAgent(create_store("agent", bind), base_url, "test-key")
    conversation_id = "550e8400-e29b-41d4-a716-446655440003"
    agent.start_conversation(conversation_id)

    async def check():
        first = agent.send(conversation_id, UserMessage("slow"))
        assert (await anext(first))["type"] == "start"
        second = agent.send(conversation_id, UserMessage("Hi"))
        with pytest.raises(RuntimeError, match="already streaming"):
            await anext(second)
        agent.cancel(conversation_id)
        await anext(first)
        await first.aclose()

    asyncio.run(check())


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        (
            "truncated",
            [
                "start",
                "text-start",
                "text-delta",
                "text-end",
                "reasoning-start",
                "reasoning-delta",
                "reasoning-end",
                "reasoning-start",
                "reasoning-delta",
                "reasoning-end",
                "error",
                "finish",
            ],
        ),
        (
            "done-only",
            [
                "start",
                "text-start",
                "text-delta",
                "text-end",
                "reasoning-start",
                "reasoning-delta",
                "reasoning-end",
                "reasoning-start",
                "reasoning-delta",
                "reasoning-end",
                "error",
                "finish",
            ],
        ),
        ("bad-event", ["start", "text-start", "text-end", "error", "finish"]),
        (
            "midstream-error",
            ["start", "text-start", "text-delta", "text-end", "error", "finish"],
        ),
    ],
)
def test_broken_hermes_stream_closes_parts_and_finishes(
    fake_hermes, tmp_path, message, expected
):
    base_url, _, _, _ = fake_hermes
    bind = create_engine(f"sqlite:///{tmp_path / f'{message}.db'}")
    Base.metadata.create_all(bind)
    agent = HermesAgent(create_store("agent", bind), base_url, "test-key")
    conversation_id = "550e8400-e29b-41d4-a716-446655440004"
    agent.start_conversation(conversation_id)

    async def collect():
        return [
            part async for part in agent.send(conversation_id, UserMessage(message))
        ]

    assert [part["type"] for part in asyncio.run(collect())] == expected


def test_agent_module_does_not_name_model_providers():
    text = Path(agent_module.__file__).read_text(encoding="utf-8").lower()

    assert not any(
        name in text for name in ("openai", "anthropic", "google", "openrouter", "nous")
    )


def test_public_interface_rejects_untyped_context_and_message(fake_hermes, tmp_path):
    base_url, _, _, _ = fake_hermes
    bind = create_engine(f"sqlite:///{tmp_path / 'typed.db'}")
    Base.metadata.create_all(bind)
    agent = HermesAgent(create_store("agent", bind), base_url, "test-key")
    conversation_id = "550e8400-e29b-41d4-a716-446655440005"
    with pytest.raises(TypeError, match="PromptContext"):
        agent.start_conversation(conversation_id, "plain string")
    agent.start_conversation(conversation_id, PromptContext())

    async def send_string():
        stream = agent.send(conversation_id, "plain string")
        await anext(stream)

    with pytest.raises(TypeError, match="UserMessage"):
        asyncio.run(send_string())


@pytest.mark.parametrize("terminal", ["response.incomplete", "response.failed"])
def test_final_event_usage_is_logged(terminal, quota_hermes, tmp_path):
    base_url, state = quota_hermes
    state["payload"] = _usage_payload([_window(20)])
    state["events"] = [
        {
            "type": terminal,
            "response": {
                "status": "incomplete" if terminal.endswith("incomplete") else "failed",
                "usage": {
                    "input_tokens": 7,
                    "output_tokens": 2,
                    "total_tokens": 9,
                },
            },
        }
    ]
    agent, store = _quota_agent(tmp_path, base_url)
    conversation_id = "550e8400-e29b-41d4-a716-446655440006"
    agent.start_conversation(conversation_id)

    async def collect():
        return [part async for part in agent.send(conversation_id, UserMessage("Hi"))]

    asyncio.run(collect())
    row = store.list(QuotaLog)[0].data
    assert (row["input_tokens"], row["output_tokens"], row["total_tokens"]) == (7, 2, 9)


def test_skill_run_uses_a_short_hermes_conversation(fake_hermes, tmp_path):
    base_url, received, _, _ = fake_hermes
    bind = create_engine(f"sqlite:///{tmp_path / 'skill.db'}")
    Base.metadata.create_all(bind)
    store = create_store("agent", bind)
    agent = HermesAgent(store, base_url, "test-key")

    result = asyncio.run(agent.run_skill("propose-look", {"kind": "coding"}))

    assert isinstance(result, SkillResult)
    assert result.response["id"] == "skill-response"
    assert result.response["status"] == "completed"
    assert store.list(QuotaLog)[0].data["type"] == "background"
    assert store.list(QuotaLog)[0].data["total_tokens"] == 3
    headers, request = received[0]
    assert headers["authorization"] == "Bearer test-key"
    assert request["input"] == '{"kind":"coding"}'
    assert "propose-look" in request["instructions"]
    assert request["stream"] is False
    with pytest.raises(ValueError, match="Unknown skill"):
        asyncio.run(agent.run_skill("../../other", {}))


def test_closing_the_public_stream_closes_hermes_http_response(fake_hermes, tmp_path):
    base_url, _, _, stream_closed = fake_hermes
    bind = create_engine(f"sqlite:///{tmp_path / 'disconnect.db'}")
    Base.metadata.create_all(bind)
    agent = HermesAgent(create_store("agent", bind), base_url, "test-key")
    conversation_id = "550e8400-e29b-41d4-a716-446655440002"
    agent.start_conversation(conversation_id)

    async def close():
        stream = stream_sse(agent, conversation_id, UserMessage("slow"))
        assert '"type":"start"' in await anext(stream)
        await stream.aclose()

    asyncio.run(close())
    assert stream_closed.wait(timeout=3)


def test_disconnect_during_answer_allows_the_next_turn(fake_hermes, tmp_path):
    base_url, _, _, _ = fake_hermes
    bind = create_engine(f"sqlite:///{tmp_path / 'disconnect-reuse.db'}")
    Base.metadata.create_all(bind)
    agent = HermesAgent(create_store("agent", bind), base_url, "test-key")
    conversation_id = "550e8400-e29b-41d4-a716-446655440007"
    agent.start_conversation(conversation_id)

    async def check():
        stream = agent.send(conversation_id, UserMessage("slow"))
        assert (await anext(stream))["type"] == "start"
        with anyio.CancelScope() as scope:

            async def disconnect():
                await anext(stream)

            async with anyio.create_task_group() as tasks:
                tasks.start_soon(disconnect)
                scope.cancel()
        await stream.aclose()
        return [part async for part in agent.send(conversation_id, UserMessage("Hi"))]

    parts = anyio.run(check)
    assert any(part["type"] == "text-delta" for part in parts)


def test_disconnect_cleanup_keeps_real_admission_until_cancel_finishes(
    fake_hermes, tmp_path
):
    base_url, _, stream_started, stream_closed = fake_hermes
    bind = create_engine(f"sqlite:///{tmp_path / 'disconnect-interleave.db'}")
    for metadata in METADATA.values():
        metadata.create_all(bind)
    Base.metadata.create_all(bind)
    app_store = create_store("app", bind)
    conversation = create_conversation(app_store)
    agent = HermesAgent(create_store("agent", bind), base_url, "test-key")
    agent.start_conversation(conversation.id)
    cancel = agent.cancel
    overlapping_turn = []

    def interleave_before_cancel(conversation_id):
        try:
            parts, release = agent.admit(
                conversation_id, UserMessage("second during cleanup")
            )
        except RuntimeError as error:
            assert str(error) == "Conversation is already streaming"
        else:
            overlapping_turn.append((parts, release))
        cancel(conversation_id)

    agent.cancel = interleave_before_cancel
    app = create_app(chat_agent=agent, app_store_override=app_store)
    body = json.dumps(
        {
            "id": conversation.id,
            "session_id": "550e8400-e29b-41d4-a716-446655440099",
            "messages": [
                {"role": "user", "parts": [{"type": "text", "text": "partial-held"}]}
            ],
        }
    ).encode()

    async def disconnect():
        request_sent = False
        partial_sent = asyncio.Event()

        async def receive():
            nonlocal request_sent
            if not request_sent:
                request_sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            await partial_sent.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            if message[
                "type"
            ] == "http.response.body" and b'"delta":"Partial"' in message.get(
                "body", b""
            ):
                partial_sent.set()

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

    asyncio.run(disconnect())
    assert stream_started.wait(timeout=3)
    assert stream_closed.wait(timeout=3)
    assert overlapping_turn == []
    assistants = [
        message
        for message in app_store.list(Message)
        if message.data["role"] == "assistant"
    ]
    assert [message.data["content"] for message in assistants] == ["Partial"]

    with TestClient(app) as client:
        response = client.post(
            "/api/chat",
            json={
                "id": conversation.id,
                "session_id": "550e8400-e29b-41d4-a716-446655440099",
                "messages": [
                    {"role": "user", "parts": [{"type": "text", "text": "next turn"}]}
                ],
            },
        )
    assert response.status_code == 200
    assert '"type":"text-delta"' in response.text
    assert '"type":"abort"' not in response.text


@pytest.fixture
def quota_hermes():
    app = FastAPI()
    state = {
        "payload": {"providers": []},
        "reads": 0,
        "fail_read": False,
        "events": None,
        "requests": [],
    }

    @app.get("/api/model/options")
    async def model_options(request: Request):
        state["reads"] += 1
        state["requests"].append((dict(request.headers), request.url.path))
        if state["fail_read"]:
            return JSONResponse({"detail": "failed"}, status_code=503)
        return state["payload"]

    @app.post("/v1/responses")
    async def responses(request: Request):
        payload = await request.json()
        state["requests"].append((dict(request.headers), request.url.path))
        events = state["events"] or [
            {
                "type": "response.completed",
                "response": {
                    "id": "resp-quota",
                    "usage": {
                        "input_tokens": 12,
                        "output_tokens": 3,
                        "total_tokens": 15,
                    },
                },
            }
        ]
        if not payload.get("stream"):
            return JSONResponse(
                {"status": "completed", "usage": events[-1]["response"]["usage"]}
            )

        async def body():
            for event in events:
                if isinstance(event, str):
                    yield event
                else:
                    yield f"data: {json.dumps(event)}\n\n"
            if state.get("stream_error"):
                raise RuntimeError("simulated connection reset")
            if not state.get("truncate"):
                yield "data: [DONE]\n\n"

        return StreamingResponse(body(), media_type="text/event-stream")

    with _serve_hermes(app) as base_url:
        yield base_url, state


def _quota_agent(tmp_path, base_url, *, api_key="test-key"):
    bind = create_engine(f"sqlite:///{tmp_path / 'quota.db'}")
    Base.metadata.create_all(bind)
    store = create_store("agent", bind)
    return HermesAgent(store, base_url, api_key), store


def test_quota_contract_shape_auth_states_and_account_windows(quota_hermes, tmp_path):
    base_url, state = quota_hermes
    state["payload"] = _usage_payload(
        [
            _window(89),
            _window(100, resets_at="2026-12-03T12:00:00+00:00"),
            _window(100, resets_at="2026-12-04T12:00:00+00:00"),
        ]
    )
    agent, _ = _quota_agent(tmp_path, base_url)

    quota = agent.quota()

    assert isinstance(quota, Quota)
    assert quota.state == "limited"
    assert [(window.label, window.used_percent) for window in quota.windows] == [
        ("Weekly", 89),
        ("Weekly", 100),
        ("Weekly", 100),
    ]
    assert quota.resets_at == "2026-12-04T12:00:00+00:00"
    assert datetime.fromisoformat(quota.checked_at)
    assert state["requests"][0][1] == "/api/model/options"
    assert state["requests"][0][0]["authorization"] == "Bearer test-key"


@pytest.mark.parametrize(
    ("windows", "expected"),
    [
        ([_window(90)], "near_limit"),
        ([_window(89.99)], "ok"),
        ([_window(92, scope="model")], "unknown"),
        ([], "unknown"),
    ],
)
def test_quota_state_threshold_and_ignored_windows(
    quota_hermes, tmp_path, windows, expected
):
    base_url, state = quota_hermes
    state["payload"] = _usage_payload(windows)
    agent, _ = _quota_agent(tmp_path, base_url)

    assert agent.quota().state == expected


def test_non_account_limit_is_ignored(quota_hermes, tmp_path):
    base_url, state = quota_hermes
    state["payload"] = _usage_payload(
        [_window(20)],
        limit={"scope": "model", "resets_at": "2026-12-01T12:00:00+00:00"},
    )
    agent, _ = _quota_agent(tmp_path, base_url)

    assert agent.quota().state == "ok"


def test_quota_without_account_windows_ignores_model_limit(quota_hermes, tmp_path):
    base_url, state = quota_hermes
    state["payload"] = _usage_payload(
        [], limit={"scope": "model", "resets_at": "2026-12-01T12:00:00+00:00"}
    )
    agent, _ = _quota_agent(tmp_path, base_url)

    assert agent.quota().state == "unknown"


def test_quota_malformed_or_failed_read_is_unknown(quota_hermes, tmp_path):
    base_url, state = quota_hermes
    agent, _ = _quota_agent(tmp_path, base_url)
    state["payload"] = {"providers": [{"is_current": True, "usage": None}]}
    assert agent.quota().state == "unknown"

    # A new instance forces a fresh HTTP read instead of the one-minute cache.
    agent, _ = _quota_agent(tmp_path, base_url)
    state["fail_read"] = True
    assert agent.quota().state == "unknown"


@pytest.mark.parametrize(
    "window",
    [
        _window(101),
        _window(10, resets_at="not-rfc3339"),
    ],
)
def test_malformed_usage_window_is_unknown(quota_hermes, tmp_path, window):
    base_url, state = quota_hermes
    state["payload"] = _usage_payload([window])
    agent, _ = _quota_agent(tmp_path, base_url)

    assert agent.quota().state == "unknown"


@pytest.mark.parametrize(
    "payload",
    [
        _usage_payload([_window(90)]),
        _usage_payload([_window(100)]),
        _usage_payload([_window(20, scope="model")]),
    ],
)
def test_background_gate_requires_ok_quota(quota_hermes, tmp_path, payload):
    base_url, state = quota_hermes
    state["payload"] = payload
    agent, _ = _quota_agent(tmp_path, base_url)

    assert not agent.may_start_background_work()


def test_background_gate_uses_the_local_day_not_the_utc_day(
    quota_hermes, tmp_path, monkeypatch
):
    base_url, state = quota_hermes
    state["payload"] = _usage_payload([_window(10)])
    agent, store = _quota_agent(tmp_path, base_url)
    monkeypatch.setenv("TZ", "America/Los_Angeles")
    time.tzset()

    class FrozenDateTime(agent_module.datetime):
        # 2026-06-15 12:00 UTC is 05:00 on the same date in Los Angeles.
        current = datetime(2026, 6, 15, 12, tzinfo=agent_module.timezone.utc)

        @classmethod
        def now(cls, tz=None):
            return cls.current.astimezone(tz)

    monkeypatch.setattr(agent_module, "datetime", FrozenDateTime)
    try:
        # 03:00 UTC on the 15th is the 14th, 20:00 in Los Angeles: today in UTC,
        # yesterday locally, so a UTC-date comparison would count it.
        store.insert(
            QuotaLog(
                id="yesterday-locally",
                data={
                    "time": "2026-06-15T03:00:00+00:00",
                    "type": "background",
                    "conversation_id": "old",
                    "input_tokens": 1_000_000_000,
                    "output_tokens": 0,
                    "total_tokens": 1_000_000_000,
                },
            )
        )
        assert agent.may_start_background_work()
    finally:
        monkeypatch.undo()  # restores TZ; the C library needs telling
        time.tzset()


def test_quota_is_read_again_only_after_the_cache_expires(
    quota_hermes, tmp_path, monkeypatch
):
    base_url, state = quota_hermes
    state["payload"] = _usage_payload([_window(10)])
    agent, _ = _quota_agent(tmp_path, base_url)
    clock = [1_000.0]
    monkeypatch.setattr(
        agent_module, "time", SimpleNamespace(monotonic=lambda: clock[0])
    )

    agent.quota()
    assert state["reads"] == 1
    clock[0] += 59.9
    agent.quota()
    assert state["reads"] == 1
    clock[0] += 0.2
    agent.quota()
    assert state["reads"] == 2


def test_quota_settings_default_to_200000_tokens_and_90_percent(quota_hermes, tmp_path):
    base_url, _ = quota_hermes
    agent, _ = _quota_agent(tmp_path, base_url)

    for settings in (QuotaSettings(), agent.quota_settings()):
        assert settings.daily_background_token_cap == 200_000
        assert settings.near_limit_threshold_percent == 90


def test_quota_cache_staleness_and_settings_take_effect(
    quota_hermes, tmp_path, monkeypatch
):
    base_url, state = quota_hermes
    state["payload"] = _usage_payload([_window(92)])
    agent, agent_store = _quota_agent(tmp_path, base_url)
    assert agent.quota().state == "near_limit"
    assert agent.quota().state == "near_limit"
    assert state["reads"] == 1

    settings = agent.set_quota_settings(QuotaSettings(200_000, 95))
    assert settings == QuotaSettings(200_000, 95)
    assert agent.quota().state == "ok"
    settings = agent.set_quota_settings(QuotaSettings(200_000, 96))
    reloaded_agent, _ = _quota_agent(tmp_path, base_url)
    assert reloaded_agent.quota_settings() == settings
    with pytest.raises(ValueError):
        agent.set_quota_settings(QuotaSettings(-1, 90))
    with pytest.raises(ValueError):
        agent.set_quota_settings(QuotaSettings(1, 101))

    class FrozenDateTime(agent_module.datetime):
        current = agent_module.datetime.now(agent_module.timezone.utc)

        @classmethod
        def now(cls, tz=None):
            return cls.current if tz else cls.current.replace(tzinfo=None)

    monkeypatch.setattr(agent_module, "datetime", FrozenDateTime)
    FrozenDateTime.current += agent_module.timedelta(minutes=16)
    assert agent.quota().state == "unknown"


def test_background_gate_and_quota_log_rows(quota_hermes, tmp_path):
    base_url, state = quota_hermes
    state["payload"] = _usage_payload([_window(10)])
    agent, agent_store = _quota_agent(tmp_path, base_url)
    assert agent.may_start_background_work()
    assert agent.set_quota_settings(QuotaSettings(14, 90)) == QuotaSettings(14, 90)
    assert agent.set_quota_settings(QuotaSettings(13, 90)) == QuotaSettings(13, 90)

    async def collect(kind):
        return [
            part
            async for part in agent.send(
                "550e8400-e29b-41d4-a716-446655440099",
                UserMessage("Hi"),
                turn_type=kind,
            )
        ]

    conversation_id = "550e8400-e29b-41d4-a716-446655440099"
    agent.start_conversation(conversation_id)
    asyncio.run(collect("chat"))
    assert agent.may_start_background_work()
    asyncio.run(collect("background"))
    assert not agent.may_start_background_work()
    rows = agent_store.list(QuotaLog)
    assert {row.data["type"] for row in rows} == {"chat", "background"}
    background_row = next(row.data for row in rows if row.data["type"] == "background")
    assert background_row == {
        "time": background_row["time"],
        "type": "background",
        "conversation_id": conversation_id,
        "input_tokens": 12,
        "output_tokens": 3,
        "total_tokens": 15,
    }


def test_failed_turn_forces_quota_reread_and_exposes_limit(quota_hermes, tmp_path):
    base_url, state = quota_hermes
    state["payload"] = _usage_payload([_window(10)])
    state["events"] = [{"type": "response.failed", "response": {"status": "failed"}}]
    agent, _ = _quota_agent(tmp_path, base_url)
    agent.start_conversation("550e8400-e29b-41d4-a716-446655440098")
    assert agent.quota().state == "ok"
    state["payload"] = _usage_payload(
        [_window(100)],
        limit={"scope": "account", "resets_at": "2026-12-01T12:00:00+00:00"},
    )

    async def collect():
        return [
            part
            async for part in agent.send(
                "550e8400-e29b-41d4-a716-446655440098", UserMessage("Hi")
            )
        ]

    parts = asyncio.run(collect())
    error = next(part for part in parts if part["type"] == "error")
    assert error["quota_state"] == "limited"
    assert error["resets_at"] == "2026-12-01T12:00:00+00:00"
    assert state["reads"] == 2


def test_hermes_limit_without_windows_is_limited(quota_hermes, tmp_path):
    base_url, state = quota_hermes
    state["payload"] = _usage_payload(
        [], limit={"scope": "account", "resets_at": "2026-12-01T12:00:00+00:00"}
    )
    agent, _ = _quota_agent(tmp_path, base_url)

    quota = agent.quota()

    assert quota.state == "limited"
    assert quota.windows == ()
    assert quota.resets_at == "2026-12-01T12:00:00+00:00"


@pytest.fixture
def hermes_sessions():
    """A Hermes that behaves like the pinned one where deleting a chat depends on it.

    The answer is cached, and its session busy, before the first event is sent; a
    session cannot be deleted (409) while its turn runs; and a client that leaves
    mid-turn is followed by Hermes writing the answer again before it frees the session.
    """
    app = FastAPI()
    calls = []
    named = {}
    state = SimpleNamespace(responses=set(), live=set(), running=set(), turns=0)
    modes = {"delete": "ok"}
    gates = {name: threading.Event() for name in ("start", "created", "turn")}
    waiting = {name: threading.Event() for name in ("created", "turn")}

    @app.post("/v1/responses")
    async def responses(request: Request):
        payload = await request.json()
        calls.append(("POST", payload["conversation"], dict(request.headers)))
        if payload["input"] == "hold-start":
            await asyncio.to_thread(gates["start"].wait, 5)
        session_id = named.setdefault(
            payload["conversation"], f"hermes-{len(named) + 1}"
        )
        number = state.turns = state.turns + 1
        response_id = f"resp-{number}"
        state.responses.add(response_id)
        state.live.add(session_id)
        state.running.add(session_id)
        events = [
            {"type": "response.created", "response": {"id": response_id}},
            {
                "type": "response.output_item.added",
                "item": {"type": "message", "id": f"msg-{number}"},
            },
            {
                "type": "response.output_text.delta",
                "item_id": f"msg-{number}",
                "delta": "hello",
            },
            {
                "type": "response.output_item.done",
                "item": {"type": "message", "id": f"msg-{number}"},
            },
            {
                "type": "response.completed",
                "response": {"id": response_id, "usage": {"total_tokens": 1}},
            },
        ]

        async def body():
            try:
                if payload["input"] == "hold-created":
                    waiting["created"].set()
                    await asyncio.to_thread(gates["created"].wait, 5)
                yield f"data: {json.dumps(events[0])}\n\n"
                if payload["input"] == "hold-turn":
                    waiting["turn"].set()
                    await asyncio.to_thread(gates["turn"].wait, 5)
                for event in events[1:]:
                    yield f"data: {json.dumps(event)}\n\n"
                yield "data: [DONE]\n\n"
            finally:
                # Settled, or the client left: the cache entry is written again, then
                # the session is free.
                state.responses.add(response_id)
                state.running.discard(session_id)

        return StreamingResponse(
            body(),
            media_type="text/event-stream",
            headers={"X-Hermes-Session-Id": session_id},
        )

    def forced(kind):
        mode = modes["delete"]
        if mode == "fail":
            return JSONResponse({"error": {"message": "boom"}}, status_code=500)
        if mode == "missing":
            return JSONResponse({"error": {"message": "gone"}}, status_code=404)
        if mode == "answers_fail" and kind == "responses":
            return JSONResponse({"error": {"message": "boom"}}, status_code=500)
        if mode == "active" and kind == "sessions":
            return JSONResponse({"error": {"message": "turn"}}, status_code=409)
        return None

    @app.delete("/v1/responses/{ident}")
    def delete_response(request: Request, ident: str):
        calls.append(("DELETE", f"responses/{ident}", dict(request.headers)))
        if (answer := forced("responses")) is not None:
            return answer
        if ident not in state.responses:
            return JSONResponse({"error": {"message": "gone"}}, status_code=404)
        state.responses.discard(ident)
        return JSONResponse({"id": ident, "deleted": True})

    @app.delete("/api/sessions/{ident}")
    def delete_session(request: Request, ident: str):
        calls.append(("DELETE", f"sessions/{ident}", dict(request.headers)))
        if (answer := forced("sessions")) is not None:
            return answer
        if ident in state.running:
            return JSONResponse({"error": {"message": "turn"}}, status_code=409)
        if ident not in state.live:
            return JSONResponse({"error": {"message": "gone"}}, status_code=404)
        state.live.discard(ident)
        return JSONResponse({"id": ident, "deleted": True})

    with _serve_hermes(app) as base_url:
        yield SimpleNamespace(
            url=base_url,
            calls=calls,
            modes=modes,
            gates=gates,
            waiting=waiting,
            state=state,
        )


def _engine(tmp_path, name="agent-delete.db"):
    bind = create_engine(f"sqlite:///{tmp_path / name}")
    for metadata in METADATA.values():
        metadata.create_all(bind)
    return bind


def _turns(agent, conversation_id, turns=1, text="Hi"):
    for _turn in range(turns):

        async def collect():
            return [
                part async for part in agent.send(conversation_id, UserMessage(text))
            ]

        asyncio.run(collect())


def _agent_with_turns(hermes, tmp_path, conversations=1, turns=1):
    bind = _engine(tmp_path)
    store = create_store("agent", bind)
    agent = HermesAgent(store, hermes.url, "test-key")
    ids = []
    for index in range(conversations):
        conversation_id = f"550e8400-e29b-41d4-a716-44665544010{index}"
        agent.start_conversation(conversation_id)
        _turns(agent, conversation_id, turns)
        ids.append(conversation_id)
    return agent, store, ids


def _deletes(calls):
    return [call[1] for call in calls if call[0] == "DELETE"]


def _pending(store, conversation_id):
    row = store.get(PendingDeletion, conversation_id)
    return None if row is None else row.data


def test_deleting_a_conversation_deletes_its_hermes_session_and_its_row(
    hermes_sessions, tmp_path
):
    agent, store, [conversation_id] = _agent_with_turns(
        hermes_sessions, tmp_path, turns=2
    )
    assert agent.delete_conversation(conversation_id) is True
    # The session first (a running turn answers 409), then both stored answers.
    assert _deletes(hermes_sessions.calls) == [
        "sessions/hermes-1",
        "responses/resp-1",
        "responses/resp-2",
    ]
    assert all(
        call[2]["authorization"] == "Bearer test-key"
        for call in hermes_sessions.calls
        if call[0] == "DELETE"
    )
    assert store.get(AgentSession, conversation_id) is None
    assert _pending(store, conversation_id) is None


def test_an_ordinary_conversation_keeps_its_session_when_another_is_deleted(
    hermes_sessions, tmp_path
):
    agent, store, [gone, kept] = _agent_with_turns(
        hermes_sessions, tmp_path, conversations=2
    )
    agent.delete_conversation(gone)
    agent.retry_pending_deletions()
    assert store.get(AgentSession, gone) is None
    assert store.get(AgentSession, kept) is not None
    assert not [d for d in _deletes(hermes_sessions.calls) if "hermes-2" in d]
    assert "responses/resp-2" not in _deletes(hermes_sessions.calls)


@pytest.mark.parametrize("mode", ["fail", "active"])
def test_a_failed_hermes_delete_is_retried_until_hermes_confirms(
    hermes_sessions, tmp_path, mode
):
    agent, store, [conversation_id, kept] = _agent_with_turns(
        hermes_sessions, tmp_path, conversations=2
    )
    hermes_sessions.modes["delete"] = mode
    assert agent.delete_conversation(conversation_id) is False
    # An answer may still be written while the session is busy: none is deleted yet.
    assert _deletes(hermes_sessions.calls) == ["sessions/hermes-1"]
    # The mapping is gone; what is needed to finish is kept, and only that.
    assert store.get(AgentSession, conversation_id) is None
    assert _pending(store, conversation_id) == {
        "hermes_session_ids": ["hermes-1"],
        "hermes_response_ids": ["resp-1"],
    }
    # Still failing: it stays pending, and a retry does not lose it.
    assert agent.retry_pending_deletions() == 0
    assert _pending(store, conversation_id) is not None
    hermes_sessions.modes["delete"] = "ok"
    hermes_sessions.calls.clear()
    assert agent.retry_pending_deletions() == 1
    assert _deletes(hermes_sessions.calls) == [
        "sessions/hermes-1",
        "responses/resp-1",
    ]
    assert _pending(store, conversation_id) is None
    assert store.get(AgentSession, kept) is not None
    assert agent.retry_pending_deletions() == 0


def test_a_restarted_agent_finishes_what_an_unreachable_hermes_left(
    hermes_sessions, tmp_path
):
    agent, store, [conversation_id] = _agent_with_turns(hermes_sessions, tmp_path)
    down = HermesAgent(store, "http://127.0.0.1:9", "test-key")
    assert down.delete_conversation(conversation_id) is False
    assert _pending(store, conversation_id) is not None
    restarted = HermesAgent(store, hermes_sessions.url, "test-key")
    assert restarted.retry_pending_deletions() == 1
    assert _pending(store, conversation_id) is None
    assert "sessions/hermes-1" in _deletes(hermes_sessions.calls)


def test_a_session_hermes_no_longer_has_counts_as_deleted(hermes_sessions, tmp_path):
    agent, store, [conversation_id] = _agent_with_turns(hermes_sessions, tmp_path)
    hermes_sessions.modes["delete"] = "missing"
    assert agent.delete_conversation(conversation_id) is True
    assert store.get(AgentSession, conversation_id) is None
    assert _pending(store, conversation_id) is None


def test_deleting_a_conversation_that_never_reached_hermes_asks_it_nothing(
    hermes_sessions, tmp_path
):
    store = create_store("agent", _engine(tmp_path))
    agent = HermesAgent(store, hermes_sessions.url, "test-key")
    conversation_id = "550e8400-e29b-41d4-a716-446655440300"
    agent.start_conversation(conversation_id)
    assert agent.delete_conversation(conversation_id) is True
    assert store.get(AgentSession, conversation_id) is None
    assert _pending(store, conversation_id) is None
    assert hermes_sessions.calls == []
    # Deleting what is already gone is harmless.
    assert agent.delete_conversation(conversation_id) is True


def test_the_pending_record_stays_until_both_deletes_are_confirmed(
    hermes_sessions, tmp_path
):
    agent, store, [conversation_id] = _agent_with_turns(hermes_sessions, tmp_path)
    hermes_sessions.modes["delete"] = "answers_fail"
    assert agent.delete_conversation(conversation_id) is False
    # The session is gone but the answer is not: nothing is forgotten.
    assert hermes_sessions.state.live == set()
    assert hermes_sessions.state.responses == {"resp-1"}
    assert _pending(store, conversation_id) == {
        "hermes_session_ids": ["hermes-1"],
        "hermes_response_ids": ["resp-1"],
    }
    hermes_sessions.modes["delete"] = "ok"
    assert agent.retry_pending_deletions() == 1
    assert hermes_sessions.state.responses == set()
    assert _pending(store, conversation_id) is None


def _wait_for(predicate, timeout=5):
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert predicate()


def _ids(store, conversation_id):
    row = store.get(AgentSession, conversation_id) or store.get(
        PendingDeletion, conversation_id
    )
    if row is None:
        return [], []
    return (
        row.data.get("hermes_session_ids", []),
        row.data.get("hermes_response_ids", []),
    )


def _leave_during_a_turn(hermes, tmp_path, held_at):
    """An ordinary chat with a finished turn, and a temporary one Hermes is holding."""
    agent, store, [control] = _agent_with_turns(hermes, tmp_path)
    agent._settle_seconds = 0
    conversation_id = "550e8400-e29b-41d4-a716-446655440400"
    agent.start_conversation(conversation_id)
    turn = threading.Thread(
        target=_turns, args=(agent, conversation_id, 1, f"hold-{held_at}")
    )
    turn.start()
    if held_at == "start":
        _wait_for(lambda: len(hermes.calls) == 2)
    else:
        _wait_for(hermes.waiting[held_at].is_set)
        if held_at == "turn":
            # Past the first event: the ids are already known.
            _wait_for(lambda: _ids(store, conversation_id)[1])
    return agent, store, control, conversation_id, turn


@pytest.mark.parametrize("held_at", ["start", "created", "turn"])
def test_leaving_during_a_turn_clears_its_session_and_answer_once_it_settles(
    hermes_sessions, tmp_path, held_at
):
    hermes = hermes_sessions
    agent, store, control, conversation_id, turn = _leave_during_a_turn(
        hermes, tmp_path, held_at
    )
    hermes.calls.clear()
    # Before the first event, between it and the answer, or after the answer started.
    assert agent.delete_conversation(conversation_id) is False
    # Nothing is deleted from Hermes while the turn may still write its answer.
    assert _deletes(hermes.calls) == []
    if held_at == "created":
        threading.Timer(0.2, hermes.gates["created"].set).start()
    if held_at == "start":
        hermes.gates["start"].set()
    turn.join(timeout=10)
    assert not turn.is_alive()
    # The answer and session the turn made are known, and no row came back.
    assert store.get(AgentSession, conversation_id) is None
    assert _ids(store, conversation_id) == (["hermes-2"], ["resp-2"])
    assert agent.retry_pending_deletions() == 1
    # Both Hermes records are gone, the ordinary chat's are not, the record is cleared.
    assert hermes.state.responses == {"resp-1"}
    assert hermes.state.live == {"hermes-1"}
    assert hermes.state.running == set()
    assert _pending(store, conversation_id) is None
    assert store.get(AgentSession, control) is not None


def test_nothing_is_deleted_from_hermes_before_the_turn_has_settled(
    hermes_sessions, tmp_path
):
    hermes = hermes_sessions
    agent, store, control, conversation_id, turn = _leave_during_a_turn(
        hermes, tmp_path, "turn"
    )
    now = [1000.0]
    agent._clock = lambda: now[0]
    agent._settle_seconds = 60
    hermes.calls.clear()
    agent.delete_conversation(conversation_id)
    turn.join(timeout=10)
    # The stream has ended, but Hermes may still be writing its last snapshot.
    assert agent.retry_pending_deletions() == 0
    assert _deletes(hermes.calls) == []
    assert hermes.state.responses == {"resp-1", "resp-2"}
    now[0] += 61
    assert agent.retry_pending_deletions() == 1
    assert hermes.state.responses == {"resp-1"}


def test_an_id_write_updates_existing_rows_only(tmp_path):
    store = create_store("agent", _engine(tmp_path))
    changed = []
    assert (
        store.update(AgentSession, "missing", lambda row: changed.append(row)) is False
    )
    assert changed == []
    assert store.get(AgentSession, "missing") is None


def test_a_leave_between_the_agents_id_read_and_write_leaves_no_row(
    hermes_sessions, tmp_path, monkeypatch
):
    store = create_store("agent", _engine(tmp_path))
    agent = HermesAgent(store, hermes_sessions.url, "test-key")
    agent._settle_seconds = 0
    conversation_id = "550e8400-e29b-41d4-a716-446655440500"
    agent.start_conversation(conversation_id)
    update = type(store).update
    once = []

    def leave_first(self, model, row_id, change):
        if model is AgentSession and not once:
            once.append(True)
            agent.delete_conversation(conversation_id)
        return update(self, model, row_id, change)

    monkeypatch.setattr(type(store), "update", leave_first)
    _turns(agent, conversation_id)
    assert store.get(AgentSession, conversation_id) is None
    assert agent.retry_pending_deletions() >= 0
    assert store.get(AgentSession, conversation_id) is None
    assert _pending(store, conversation_id) is None


@pytest.mark.parametrize(
    "statement", ["INSERT INTO PENDING_HERMES_DELETIONS", "DELETE FROM AGENT_SESSIONS"]
)
def test_a_stop_while_moving_to_the_pending_record_loses_no_id(tmp_path, statement):
    from sqlalchemy import event

    bind = _engine(tmp_path)
    store = create_store("agent", bind)
    agent = HermesAgent(store, "http://127.0.0.1:9", "test-key")
    conversation_id = "550e8400-e29b-41d4-a716-446655440800"
    agent.start_conversation(conversation_id)
    store.update(
        AgentSession,
        conversation_id,
        lambda row: setattr(
            row,
            "data",
            {
                **row.data,
                "hermes_session_ids": ["hermes-9"],
                "hermes_response_ids": ["resp-9"],
            },
        ),
    )
    stop = [True]

    @event.listens_for(bind, "before_cursor_execute")
    def stop_here(_connection, _cursor, text, *_rest):
        if stop[0] and text.lstrip().upper().startswith(statement):
            raise RuntimeError("the process stops here")

    with pytest.raises(Exception, match="the process stops here"):
        agent.delete_conversation(conversation_id)
    stop[0] = False
    # Whichever step it stopped at, the ids are still in exactly one place.
    assert _ids(store, conversation_id) == (["hermes-9"], ["resp-9"])
    assert _pending(store, conversation_id) is None
    # A restart carries on from there.
    restarted = HermesAgent(store, "http://127.0.0.1:9", "test-key")
    assert restarted.delete_conversation(conversation_id) is False
    assert store.get(AgentSession, conversation_id) is None
    assert _pending(store, conversation_id) == {
        "hermes_session_ids": ["hermes-9"],
        "hermes_response_ids": ["resp-9"],
    }


def test_the_agents_retry_entry_point_checks_its_own_table(tmp_path):
    from implicity_api.stores.agent_snapshot import (
        has_pending_deletions,
        retry_pending_hermes_deletions,
    )

    bare = create_engine(f"sqlite:///{tmp_path / 'bare.db'}")
    assert has_pending_deletions(bare) is False
    bind = _engine(tmp_path)
    assert has_pending_deletions(bind) is False
    create_store("agent", bind).put(
        PendingDeletion(
            id="550e8400-e29b-41d4-a716-446655440600",
            session_id=None,
            data={"hermes_session_ids": [], "hermes_response_ids": []},
        )
    )
    assert has_pending_deletions(bind) is True
    # The Agent's entry point builds the Agent only when it has something to retry.
    retried = []

    def refuse():
        raise AssertionError("no agent is needed when nothing is pending")

    retry_pending_hermes_deletions(refuse, bare)
    retry_pending_hermes_deletions(
        lambda: SimpleNamespace(retry_pending_deletions=lambda: retried.append(1)),
        bind,
    )
    assert retried == [1]


def _leave_with(agent, app_store, conversation_id):
    from implicity_api.modules.app.chat import delete_temporary_conversation

    return delete_temporary_conversation(app_store, conversation_id, lambda: agent)


def _temporary_with_a_turn(hermes, tmp_path, name="handoff.db"):
    from datetime import datetime, timezone

    bind = _engine(tmp_path, name)
    app_store = create_store("app", bind)
    agent = HermesAgent(create_store("agent", bind), hermes.url, "test-key")
    created = datetime(2026, 6, 1, 12, tzinfo=timezone.utc)
    conversation = create_conversation(app_store, created, True)
    agent.start_conversation(conversation.id)
    _turns(agent, conversation.id)
    return bind, app_store, agent, conversation.id, created


def test_a_stop_between_the_agent_call_and_the_app_commit_is_finished_later(
    hermes_sessions, tmp_path, monkeypatch
):
    from datetime import timedelta

    from implicity_api.models.app import Conversation
    from implicity_api.modules.app import discard_expired_temporary_chats

    bind, app_store, agent, conversation_id, created = _temporary_with_a_turn(
        hermes_sessions, tmp_path
    )
    hermes_sessions.modes["delete"] = "fail"

    def stop(*_args, **_kwargs):
        raise KeyboardInterrupt("the process stops here")

    monkeypatch.setattr(type(app_store), "delete_temporary_conversations", stop)
    with pytest.raises(KeyboardInterrupt):
        _leave_with(agent, app_store, conversation_id)
    monkeypatch.undo()
    # The Agent had made a durable record: the mapping is gone, the rest pending.
    agent_store = create_store("agent", bind)
    assert agent_store.get(AgentSession, conversation_id) is None
    assert _pending(agent_store, conversation_id) is not None
    assert [row.id for row in app_store.list(Conversation)] == [conversation_id]
    # After a restart the next cleanup finishes both sides.
    hermes_sessions.modes["delete"] = "ok"
    restarted = HermesAgent(
        create_store("agent", bind), hermes_sessions.url, "test-key"
    )
    later = created + timedelta(days=2)
    assert discard_expired_temporary_chats(app_store, later, lambda: restarted) == 1
    assert app_store.list(Conversation) == []
    assert agent_store.get(AgentSession, conversation_id) is None
    assert _pending(agent_store, conversation_id) is None
    assert "sessions/hermes-1" in _deletes(hermes_sessions.calls)


def test_a_hermes_failure_keeps_the_app_delete_and_the_daily_cleanup_finishes_it(
    hermes_sessions, tmp_path
):
    from datetime import timedelta

    from implicity_api.models.app import Conversation
    from implicity_api.modules.app import discard_expired_temporary_chats

    bind, app_store, agent, conversation_id, created = _temporary_with_a_turn(
        hermes_sessions, tmp_path, "hermes-down.db"
    )
    hermes_sessions.modes["delete"] = "fail"
    assert _leave_with(agent, app_store, conversation_id) is True
    assert app_store.list(Conversation) == []
    agent_store = create_store("agent", bind)
    assert _pending(agent_store, conversation_id) is not None
    hermes_sessions.modes["delete"] = "ok"
    hermes_sessions.calls.clear()
    # Nothing is left in the app, yet the daily retry still clears Hermes.
    discard_expired_temporary_chats(
        app_store, created + timedelta(days=3), lambda: agent
    )
    assert agent.retry_pending_deletions() == 1
    assert _deletes(hermes_sessions.calls) == [
        "sessions/hermes-1",
        "responses/resp-1",
    ]
    assert _pending(agent_store, conversation_id) is None


def test_a_backup_taken_while_a_temporary_chat_is_open_holds_no_agent_mapping(
    hermes_sessions, tmp_path
):
    import sqlite3
    from contextlib import closing

    from implicity_api.backup import backup_database

    bind, app_store, agent, temporary, created = _temporary_with_a_turn(
        hermes_sessions, tmp_path, "live.db"
    )
    ordinary = create_conversation(app_store, created, False).id
    agent.start_conversation(ordinary)
    _turns(agent, ordinary)
    hermes_sessions.calls.clear()
    snapshot = backup_database(tmp_path / "live.db", tmp_path / "backups")
    with closing(sqlite3.connect(snapshot)) as copy:
        mapped = {row[0] for row in copy.execute("SELECT id FROM agent_sessions")}
        stored = {row[0] for row in copy.execute("SELECT id FROM conversations")}
        raw = snapshot.read_bytes()
    assert mapped == {ordinary}
    assert stored == {ordinary}
    assert b"hermes-1" not in raw
    # The live Agent row and the Hermes session are untouched.
    live = create_store("agent", bind)
    assert live.get(AgentSession, temporary) is not None
    assert hermes_sessions.calls == []
