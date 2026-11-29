import asyncio
import json
import socket
import threading
import time
from contextlib import aclosing, contextmanager, suppress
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
def _serve_hermes(app, lifespan="auto"):
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    server = uvicorn.Server(
        uvicorn.Config(
            app, host="127.0.0.1", port=port, log_level="error", lifespan=lifespan
        )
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

    A request with `store: false` caches no answer; one without it does, before the
    first event. A session cannot be deleted (409) while its turn runs, and a client
    that leaves mid-turn is followed by Hermes writing what it cached again.
    """
    app = FastAPI()
    calls = []
    named = {}
    state = SimpleNamespace(
        responses=set(), live=set(), running=set(), turns=0, payloads=[]
    )
    modes = {"delete": "ok"}
    gates = {name: threading.Event() for name in ("start", "created", "turn", "frame")}
    waiting = {name: threading.Event() for name in ("created", "turn", "frame")}

    @app.post("/v1/responses")
    async def responses(request: Request):
        payload = await request.json()
        calls.append(("POST", payload.get("conversation"), dict(request.headers)))
        state.payloads.append(payload)
        if payload["input"] == "hold-start":
            await asyncio.to_thread(gates["start"].wait, 5)
        number = state.turns = state.turns + 1
        key = payload.get("conversation") or f"turn-{number}"
        session_id = named.setdefault(key, f"hermes-{len(named) + 1}")
        response_id = f"resp-{number}"
        cached = payload.get("store", True)
        if cached:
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
                first = json.dumps(events[0])
                if payload["input"] == "hold-frame":
                    # The first event's data line is here; its blank line is not.
                    yield f"data: {first}\n"
                    waiting["frame"].set()
                    await asyncio.to_thread(gates["frame"].wait, 5)
                    yield "\n"
                else:
                    yield f"data: {first}\n\n"
                if payload["input"] == "hold-turn":
                    waiting["turn"].set()
                    await asyncio.to_thread(gates["turn"].wait, 5)
                for event in events[1:]:
                    yield f"data: {json.dumps(event)}\n\n"
                yield "data: [DONE]\n\n"
            finally:
                if cached:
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


def _turns(agent, conversation_id, turns=1, text="Hi", history=()):
    for _turn in range(turns):

        async def collect():
            message = UserMessage(text, history=history)
            return [part async for part in agent.send(conversation_id, message)]

        asyncio.run(collect())


def _agent_with_turns(hermes, tmp_path, conversations=1, turns=1, temporary=True):
    bind = _engine(tmp_path)
    store = create_store("agent", bind)
    agent = HermesAgent(store, hermes.url, "test-key")
    ids = []
    for index in range(conversations):
        conversation_id = f"550e8400-e29b-41d4-a716-44665544010{index}"
        agent.start_conversation(conversation_id, temporary=temporary)
        _turns(agent, conversation_id, turns)
        ids.append(conversation_id)
    return agent, store, ids


def _deletes(calls):
    return [call[1] for call in calls if call[0] == "DELETE"]


def _pending(store, conversation_id):
    row = store.get(PendingDeletion, conversation_id)
    return None if row is None else row.data


async def _until(predicate, timeout=5):
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        await asyncio.sleep(0.01)
    assert predicate()


def _wait_for(predicate, timeout=5):
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert predicate()


def _sessions(store, conversation_id):
    row = store.get(AgentSession, conversation_id) or store.get(
        PendingDeletion, conversation_id
    )
    return row.data.get("hermes_session_ids", []) if row else []


def test_a_temporary_turn_asks_hermes_to_cache_nothing_and_carries_its_own_history(
    hermes_sessions, tmp_path
):
    bind = _engine(tmp_path)
    agent = HermesAgent(create_store("agent", bind), hermes_sessions.url, "test-key")
    temporary = "550e8400-e29b-41d4-a716-446655440101"
    ordinary = "550e8400-e29b-41d4-a716-446655440102"
    agent.start_conversation(temporary, temporary=True)
    agent.start_conversation(ordinary)
    _turns(agent, temporary, history=(("user", "Earlier"), ("assistant", "Reply")))
    _turns(agent, ordinary)
    first, second = hermes_sessions.state.payloads
    # Nothing is stored, so there is no pointer or answer to delete later.
    assert first["store"] is False and "conversation" not in first
    assert first["conversation_history"] == [
        {"role": "user", "content": "Earlier"},
        {"role": "assistant", "content": "Reply"},
    ]
    assert first["truncation"] == "auto"
    # An ordinary chat is unchanged: Hermes keeps its conversation.
    assert second["store"] is True and second["conversation"]
    assert "conversation_history" not in second
    assert hermes_sessions.state.responses == {"resp-2"}


def test_deleting_a_conversation_deletes_its_hermes_sessions_and_its_row(
    hermes_sessions, tmp_path
):
    agent, store, [conversation_id] = _agent_with_turns(
        hermes_sessions, tmp_path, turns=2
    )
    assert agent.delete_conversation(conversation_id) is True
    # Each turn made a session of its own.
    assert _deletes(hermes_sessions.calls) == ["sessions/hermes-1", "sessions/hermes-2"]
    assert all(
        call[2]["authorization"] == "Bearer test-key"
        for call in hermes_sessions.calls
        if call[0] == "DELETE"
    )
    assert hermes_sessions.state.live == set()
    assert store.get(AgentSession, conversation_id) is None
    assert _pending(store, conversation_id) is None


def test_an_ordinary_conversation_keeps_its_session_when_another_is_deleted(
    hermes_sessions, tmp_path
):
    bind = _engine(tmp_path)
    store = create_store("agent", bind)
    agent = HermesAgent(store, hermes_sessions.url, "test-key")
    gone = "550e8400-e29b-41d4-a716-446655440101"
    kept = "550e8400-e29b-41d4-a716-446655440102"
    agent.start_conversation(gone, temporary=True)
    agent.start_conversation(kept)
    _turns(agent, gone)
    _turns(agent, kept)
    agent.delete_conversation(gone)
    agent.retry_pending_deletions()
    assert store.get(AgentSession, gone) is None
    assert store.get(AgentSession, kept) is not None
    assert hermes_sessions.state.live == {"hermes-2"}
    assert hermes_sessions.state.responses == {"resp-2"}
    assert "sessions/hermes-2" not in _deletes(hermes_sessions.calls)


@pytest.mark.parametrize("mode", ["fail", "active"])
def test_a_failed_hermes_delete_is_retried_until_hermes_confirms(
    hermes_sessions, tmp_path, mode
):
    agent, store, [conversation_id] = _agent_with_turns(hermes_sessions, tmp_path)
    hermes_sessions.modes["delete"] = mode
    assert agent.delete_conversation(conversation_id) is False
    assert store.get(AgentSession, conversation_id) is None
    assert _pending(store, conversation_id) == {"hermes_session_ids": ["hermes-1"]}
    # Still failing: it stays pending, and a retry does not lose it.
    assert agent.retry_pending_deletions() == 0
    assert _pending(store, conversation_id) is not None
    hermes_sessions.modes["delete"] = "ok"
    hermes_sessions.calls.clear()
    assert agent.retry_pending_deletions() == 1
    assert _deletes(hermes_sessions.calls) == ["sessions/hermes-1"]
    assert hermes_sessions.state.live == set()
    assert _pending(store, conversation_id) is None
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
    agent.start_conversation(conversation_id, temporary=True)
    assert agent.delete_conversation(conversation_id) is True
    assert store.get(AgentSession, conversation_id) is None
    assert _pending(store, conversation_id) is None
    assert hermes_sessions.calls == []
    # Deleting what is already gone is harmless.
    assert agent.delete_conversation(conversation_id) is True


def _leave_during_a_turn(hermes, tmp_path, held_at):
    """An ordinary chat with a finished turn, and a temporary one Hermes is holding."""
    bind = _engine(tmp_path)
    store = create_store("agent", bind)
    agent = HermesAgent(store, hermes.url, "test-key")
    control = "550e8400-e29b-41d4-a716-446655440100"
    agent.start_conversation(control)
    _turns(agent, control)
    conversation_id = "550e8400-e29b-41d4-a716-446655440400"
    agent.start_conversation(conversation_id, temporary=True)
    turn = threading.Thread(
        target=_turns, args=(agent, conversation_id, 1, f"hold-{held_at}")
    )
    turn.start()
    if held_at == "start":
        _wait_for(lambda: len(hermes.calls) == 2)
    else:
        _wait_for(hermes.waiting[held_at].is_set)
    return agent, store, control, conversation_id, turn


@pytest.mark.parametrize("held_at", ["start", "created", "frame", "turn"])
def test_leaving_during_a_turn_leaves_nothing_in_hermes_once_it_is_deleted(
    hermes_sessions, tmp_path, held_at
):
    # Before Hermes answers at all, before its first event (which here never comes
    # in time), part-way through that event's frame, and after it.
    hermes = hermes_sessions
    agent, store, control, conversation_id, turn = _leave_during_a_turn(
        hermes, tmp_path, held_at
    )
    hermes.calls.clear()
    assert agent.delete_conversation(conversation_id) is False
    # The session may still be written by its running turn: none is deleted yet.
    assert _deletes(hermes.calls) == []
    if held_at == "start":
        hermes.gates["start"].set()
    turn.join(timeout=10)
    assert not turn.is_alive()
    # The session is known whatever the turn reached, and no row came back.
    assert store.get(AgentSession, conversation_id) is None
    assert _sessions(store, conversation_id) == ["hermes-2"]
    assert agent.retry_pending_deletions() == 1
    # Both Hermes records are gone (no answer was ever cached), the ordinary chat's
    # session and answer are not, and the record is cleared.
    assert hermes.state.responses == {"resp-1"}
    assert hermes.state.live == {"hermes-1"}
    assert hermes.state.running == set()
    assert _pending(store, conversation_id) is None
    assert store.get(AgentSession, control) is not None


@pytest.mark.parametrize("order", ["disconnect first", "leave first"])
def test_a_disconnect_before_hermes_sends_its_headers_still_clears_the_session(
    hermes_sessions, tmp_path, order
):
    hermes = hermes_sessions
    store = create_store("agent", _engine(tmp_path))
    agent = HermesAgent(store, hermes.url, "test-key")
    conversation_id = "550e8400-e29b-41d4-a716-446655440950"
    agent.start_conversation(conversation_id, temporary=True)

    def serve_and_disconnect():
        async def main():
            async def turn():
                message = UserMessage("hold-start")
                return [part async for part in agent.send(conversation_id, message)]

            task = asyncio.ensure_future(turn())
            await _until(lambda: len(hermes.calls) == 1)
            # The request is with Hermes, which has started the turn but not answered.
            if order == "leave first":
                await asyncio.to_thread(agent.delete_conversation, conversation_id)
            # The downstream chat stream closes.
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

        asyncio.run(main())

    thread = threading.Thread(target=serve_and_disconnect)
    thread.start()
    # Hermes's headers (and so the session it chose) arrive after the disconnect.
    threading.Timer(0.5, hermes.gates["start"].set).start()
    thread.join(timeout=15)
    assert not thread.is_alive()
    if order == "disconnect first":
        # The session was recorded on the mapping, so the leave finds it and, the turn
        # being over, deletes it at once.
        assert _sessions(store, conversation_id) == ["hermes-1"]
        assert agent.delete_conversation(conversation_id) is True
    else:
        # It was recorded on the pending record the leave had already made.
        assert _sessions(store, conversation_id) == ["hermes-1"]
        assert agent.retry_pending_deletions() == 1
    assert store.get(AgentSession, conversation_id) is None
    assert hermes.state.live == set()
    assert _pending(store, conversation_id) is None


@pytest.mark.parametrize("order", ["disconnect then leave", "leave then disconnect"])
def test_a_browser_disconnect_through_the_chat_route_still_clears_the_session(
    hermes_sessions, tmp_path, order
):
    """The real route on Uvicorn: the disconnect cancels the request's own scope."""
    import httpx

    hermes = hermes_sessions
    bind = _engine(tmp_path)
    agent_store = create_store("agent", bind)
    agent = HermesAgent(agent_store, hermes.url, "test-key")
    app = create_app(chat_agent=agent, app_store_override=create_store("app", bind))
    with (
        _serve_hermes(app, lifespan="off") as url,
        httpx.Client(base_url=url, timeout=10) as browser,
    ):
        chat = browser.post("/api/conversations", json={"temporary": True}).json()
        body = {
            "id": chat["id"],
            "session_id": "550e8400-e29b-41d4-a716-446655440099",
            "messages": [
                {"role": "user", "parts": [{"type": "text", "text": "hold-start"}]}
            ],
        }
        stream = browser.stream("POST", "/api/chat", json=body)
        response = stream.__enter__()
        # Hermes has the request and has started the turn; its headers are held.
        _wait_for(lambda: len(hermes.calls) == 1)
        if order == "leave then disconnect":
            assert browser.delete(f"/api/conversations/{chat['id']}").status_code == 204
        # The browser goes away, and Hermes's headers arrive a moment later.
        response.close()
        stream.__exit__(None, None, None)
        threading.Timer(0.15, hermes.gates["start"].set).start()
        _wait_for(lambda: hermes.state.live == {"hermes-1"})
        if order == "disconnect then leave":
            time.sleep(0.5)
            assert browser.delete(f"/api/conversations/{chat['id']}").status_code == 204
        _wait_for(lambda: not agent._active)
        # Gone after the leave, or after the retry that follows it.
        agent.retry_pending_deletions()
        assert hermes.state.live == set()
        assert agent_store.get(AgentSession, chat["id"]) is None
        assert _pending(agent_store, chat["id"]) is None


def _asgi(app, method, path, body=None):
    """One real request to the app, on an event loop of its own: (status, body)."""
    raw = json.dumps(body).encode() if body is not None else b""

    async def run():
        finished = asyncio.Event()
        sent = []
        asked = False

        async def receive():
            nonlocal asked
            if not asked:
                asked = True
                return {"type": "http.request", "body": raw, "more_body": False}
            await finished.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            sent.append(message)
            if message["type"] == "http.response.body" and not message.get("more_body"):
                finished.set()

        await app(
            {
                "type": "http",
                "asgi": {"version": "3.0", "spec_version": "2.3"},
                "http_version": "1.1",
                "method": method,
                "scheme": "http",
                "path": path,
                "raw_path": path.encode(),
                "query_string": b"",
                "headers": [(b"content-type", b"application/json")],
                "server": ("test", 80),
                "client": ("127.0.0.1", 1234),
            },
            receive,
            send,
        )
        status = next(m["status"] for m in sent if m["type"] == "http.response.start")
        return status, b"".join(m.get("body", b"") for m in sent)

    return asyncio.run(run())


def test_a_send_racing_a_leave_cannot_start_a_turn_whose_session_is_lost(
    hermes_sessions, tmp_path, monkeypatch
):
    """Two real requests: the send reads the mapping, the leave hands the chat to the
    Agent, and the send then runs while the App's own delete is still to come."""
    from datetime import datetime, timezone

    hermes = hermes_sessions
    bind = _engine(tmp_path)
    agent_store = create_store("agent", bind)
    app_store = create_store("app", bind)
    agent = HermesAgent(agent_store, hermes.url, "test-key")
    app = create_app(chat_agent=agent, app_store_override=app_store)
    conversation = create_conversation(app_store, datetime.now(timezone.utc), True)
    agent.start_conversation(conversation.id, temporary=True)

    read_the_mapping, go_on = threading.Event(), threading.Event()
    handed_over, commit = threading.Event(), threading.Event()
    real_get = type(agent_store).get
    real_delete = type(app_store).delete_temporary_conversations

    def get_then_wait(self, model, row_id):
        row = real_get(self, model, row_id)
        if model is AgentSession and threading.current_thread().name == "send":
            read_the_mapping.set()
            assert go_on.wait(10)
        return row

    def hand_over_then_wait(self, **kwargs):
        # The Agent has the chat; the App has not yet deleted its own rows.
        handed_over.set()
        assert commit.wait(10)
        return real_delete(self, **kwargs)

    monkeypatch.setattr(type(agent_store), "get", get_then_wait)
    monkeypatch.setattr(
        type(app_store), "delete_temporary_conversations", hand_over_then_wait
    )
    sent = {}
    chat = {
        "id": conversation.id,
        "session_id": "550e8400-e29b-41d4-a716-446655440099",
        "messages": [{"role": "user", "parts": [{"type": "text", "text": "Hi"}]}],
    }
    sender = threading.Thread(
        name="send",
        target=lambda: sent.update(result=_asgi(app, "POST", "/api/chat", chat)),
    )
    leaver = threading.Thread(
        name="leave",
        target=lambda: sent.update(
            left=_asgi(app, "DELETE", f"/api/conversations/{conversation.id}")
        ),
    )
    sender.start()
    assert read_the_mapping.wait(10)
    leaver.start()
    assert handed_over.wait(10)
    go_on.set()
    sender.join(timeout=15)
    commit.set()
    leaver.join(timeout=15)
    assert sent["left"][0] == 204
    _wait_for(lambda: not agent._active)
    # Either the turn never started, or its session is queued until Hermes confirms.
    agent.retry_pending_deletions()
    assert hermes.state.live == set()
    assert agent_store.get(AgentSession, conversation.id) is None
    assert _pending(agent_store, conversation.id) is None


def test_overlapping_first_requests_share_one_agent_and_lose_no_session(
    hermes_sessions, tmp_path, monkeypatch
):
    """The app builds its Agent on first use. With two, a leave could not see a turn
    registered on the other, and the turn's session would be lost."""
    from datetime import datetime, timezone

    hermes = hermes_sessions
    bind = _engine(tmp_path)
    agent_store = create_store("agent", bind)
    app_store = create_store("app", bind)
    conversation = create_conversation(app_store, datetime.now(timezone.utc), True)
    HermesAgent(agent_store, hermes.url, "test-key").start_conversation(
        conversation.id, temporary=True
    )
    built, constructing, finish_building = [], threading.Event(), threading.Event()

    class SlowToBuild(HermesAgent):
        def __init__(self):
            super().__init__(agent_store, hermes.url, "test-key")
            built.append(self)
            if len(built) == 1:
                # The first request is part-way through building its Agent.
                constructing.set()
                assert finish_building.wait(10)

    monkeypatch.setattr(agent_module, "HermesAgent", SlowToBuild)
    app = create_app(app_store_override=app_store)
    chat = {
        "id": conversation.id,
        "session_id": "550e8400-e29b-41d4-a716-446655440099",
        "messages": [
            {"role": "user", "parts": [{"type": "text", "text": "hold-start"}]}
        ],
    }
    results = {}
    first = threading.Thread(
        target=lambda: results.update(quota=_asgi(app, "GET", "/api/quota"))
    )
    sender = threading.Thread(
        target=lambda: results.update(sent=_asgi(app, "POST", "/api/chat", chat))
    )
    first.start()
    assert constructing.wait(10)
    sender.start()
    # With two Agents the send is already with Hermes; with one it waits for the first.
    deadline = time.monotonic() + 0.5
    while not hermes.calls and time.monotonic() < deadline:
        time.sleep(0.01)
    finish_building.set()
    first.join(timeout=15)
    _wait_for(lambda: len(hermes.calls) == 1)
    # The turn is with Hermes, its headers held, when the chat is left.
    left = _asgi(app, "DELETE", f"/api/conversations/{conversation.id}")
    assert left[0] == 204
    hermes.gates["start"].set()
    sender.join(timeout=15)
    assert len(built) == 1
    _wait_for(lambda: not any(agent._active for agent in built))
    for agent in built:
        agent.retry_pending_deletions()
    assert hermes.state.live == set()
    assert agent_store.get(AgentSession, conversation.id) is None
    assert _pending(agent_store, conversation.id) is None


def test_the_wait_for_hermes_headers_is_bounded(hermes_sessions, tmp_path, monkeypatch):
    hermes = hermes_sessions
    monkeypatch.setattr(agent_module, "HEADERS_WAIT_SECONDS", 0.3)
    store = create_store("agent", _engine(tmp_path))
    agent = HermesAgent(store, hermes.url, "test-key")
    conversation_id = "550e8400-e29b-41d4-a716-446655440951"
    agent.start_conversation(conversation_id, temporary=True)

    async def main():
        async def turn():
            return [
                part
                async for part in agent.send(conversation_id, UserMessage("hold-start"))
            ]

        task = asyncio.ensure_future(turn())
        await _until(lambda: len(hermes.calls) == 1)
        started = time.monotonic()
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        return time.monotonic() - started

    # Headers that never come do not hold the disconnect for long: this is the limit.
    assert asyncio.run(main()) < 2
    hermes.gates["start"].set()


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
    conversation_id = "550e8400-e29b-41d4-a716-446655440500"
    agent.start_conversation(conversation_id, temporary=True)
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
    assert agent.retry_pending_deletions() == 1
    assert store.get(AgentSession, conversation_id) is None
    assert _pending(store, conversation_id) is None
    assert hermes_sessions.state.live == set()


@pytest.mark.parametrize(
    "statement", ["INSERT INTO PENDING_HERMES_DELETIONS", "DELETE FROM AGENT_SESSIONS"]
)
def test_a_stop_while_moving_to_the_pending_record_loses_no_id(tmp_path, statement):
    from sqlalchemy import event

    bind = _engine(tmp_path)
    store = create_store("agent", bind)
    agent = HermesAgent(store, "http://127.0.0.1:9", "test-key")
    conversation_id = "550e8400-e29b-41d4-a716-446655440800"
    agent.start_conversation(conversation_id, temporary=True)
    store.update(
        AgentSession,
        conversation_id,
        lambda row: setattr(
            row, "data", {**row.data, "hermes_session_ids": ["hermes-9"]}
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
    # Whichever step it stopped at, the id is still in exactly one place.
    assert _sessions(store, conversation_id) == ["hermes-9"]
    assert _pending(store, conversation_id) is None
    # A restart carries on from there.
    restarted = HermesAgent(store, "http://127.0.0.1:9", "test-key")
    assert restarted.delete_conversation(conversation_id) is False
    assert store.get(AgentSession, conversation_id) is None
    assert _pending(store, conversation_id) == {"hermes_session_ids": ["hermes-9"]}


def test_a_write_failure_that_is_not_a_race_is_not_a_successful_leave(
    hermes_sessions, tmp_path
):
    bind = _engine(tmp_path)
    store = create_store("agent", bind)
    agent = HermesAgent(store, hermes_sessions.url, "test-key")
    conversation_id = "550e8400-e29b-41d4-a716-446655440900"
    agent.start_conversation(conversation_id, temporary=True)
    _turns(agent, conversation_id)
    with bind.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TRIGGER reject_pending BEFORE INSERT ON pending_hermes_deletions "
            "BEGIN SELECT RAISE(ABORT, 'rejected'); END"
        )
    # A constraint failure on the pending write is a failed handoff, never a lost race.
    with pytest.raises(Exception, match="rejected"):
        agent.delete_conversation(conversation_id)
    assert store.get(AgentSession, conversation_id) is not None
    assert _pending(store, conversation_id) is None
    assert hermes_sessions.calls[-1][0] == "POST"
    with bind.begin() as connection:
        connection.exec_driver_sql("DROP TRIGGER reject_pending")
    # After the failure goes, a leave still clears Hermes.
    assert agent.delete_conversation(conversation_id) is True
    assert hermes_sessions.state.live == set()
    assert store.get(AgentSession, conversation_id) is None


def test_an_id_written_between_the_check_and_the_delete_stays_queued(
    hermes_sessions, tmp_path, monkeypatch
):
    agent, store, [conversation_id] = _agent_with_turns(hermes_sessions, tmp_path)
    hermes_sessions.modes["delete"] = "fail"
    assert agent.delete_conversation(conversation_id) is False
    hermes_sessions.modes["delete"] = "ok"
    delete = type(store).delete
    once = []

    def add_an_id_first(self, model, row_id, expected=None):
        if model is PendingDeletion and not once:
            once.append(True)
            self.update(
                PendingDeletion,
                row_id,
                lambda row: setattr(
                    row,
                    "data",
                    {
                        "hermes_session_ids": [
                            *row.data["hermes_session_ids"],
                            "hermes-late",
                        ]
                    },
                ),
            )
        return delete(self, model, row_id, expected)

    monkeypatch.setattr(type(store), "delete", add_an_id_first)
    assert agent.retry_pending_deletions() == 0
    # The id that arrived after the check was not thrown away with the record.
    assert _pending(store, conversation_id) == {
        "hermes_session_ids": ["hermes-1", "hermes-late"]
    }
    hermes_sessions.state.live.add("hermes-late")
    assert agent.retry_pending_deletions() == 1
    assert hermes_sessions.state.live == set()
    assert _pending(store, conversation_id) is None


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
            data={"hermes_session_ids": []},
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
    agent.start_conversation(conversation.id, temporary=True)
    _turns(agent, conversation.id)
    return bind, app_store, agent, conversation.id, created


def test_an_agent_that_could_not_accept_the_leave_gets_it_later_and_hermes_is_cleared(
    hermes_sessions, tmp_path
):
    from implicity_api.models.app import Conversation
    from implicity_api.stores.app import retry_agent_handoffs

    bind, app_store, agent, conversation_id, _ = _temporary_with_a_turn(
        hermes_sessions, tmp_path, "agent-down.db"
    )
    with bind.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TRIGGER reject_pending BEFORE INSERT ON pending_hermes_deletions "
            "BEGIN SELECT RAISE(ABORT, 'rejected'); END"
        )
    # The Agent's own storage refuses the handoff, and the chat is deleted regardless.
    assert _leave_with(agent, app_store, conversation_id) is True
    assert app_store.list(Conversation) == []
    with bind.connect() as connection:
        queued = connection.exec_driver_sql(
            "SELECT id FROM pending_agent_handoffs"
        ).all()
    assert [row[0] for row in queued] == [conversation_id]
    assert hermes_sessions.state.live == {"hermes-1"}
    with bind.begin() as connection:
        connection.exec_driver_sql("DROP TRIGGER reject_pending")
    # The Agent recovers: the retry hands off, and Hermes's session is deleted.
    assert retry_agent_handoffs(lambda: agent, bind) == 1
    with bind.connect() as connection:
        assert (
            connection.exec_driver_sql("SELECT id FROM pending_agent_handoffs").all()
            == []
        )
    assert hermes_sessions.state.live == set()
    assert create_store("agent", bind).get(AgentSession, conversation_id) is None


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
    assert _deletes(hermes_sessions.calls) == ["sessions/hermes-1"]
    assert _pending(agent_store, conversation_id) is None


def test_a_backup_holds_no_mapping_for_a_chat_waiting_for_the_agent(
    hermes_sessions, tmp_path
):
    import sqlite3
    from contextlib import closing

    from implicity_api.backup import backup_database

    bind, app_store, agent, waiting, created = _temporary_with_a_turn(
        hermes_sessions, tmp_path, "live.db"
    )
    ordinary = create_conversation(app_store, created, False).id
    agent.start_conversation(ordinary)
    _turns(agent, ordinary)
    # A second temporary chat whose Hermes delete failed: an ids-only pending record.
    other = create_conversation(app_store, created, True).id
    agent.start_conversation(other, temporary=True)
    _turns(agent, other)
    hermes_sessions.modes["delete"] = "fail"
    assert _leave_with(agent, app_store, other) is True
    assert _pending(create_store("agent", bind), other) is not None
    # Now the Agent's own storage refuses: the first chat is deleted by the App and
    # waits for the handoff, with its mapping (and Hermes id) still in agent_sessions.
    with bind.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TRIGGER reject_pending BEFORE INSERT ON pending_hermes_deletions "
            "BEGIN SELECT RAISE(ABORT, 'rejected'); END"
        )
    assert _leave_with(agent, app_store, waiting) is True
    live = create_store("agent", bind)
    assert live.get(AgentSession, waiting) is not None
    hermes_sessions.calls.clear()

    snapshot = backup_database(tmp_path / "live.db", tmp_path / "backups")
    with closing(sqlite3.connect(snapshot)) as copy:
        mapped = {row[0] for row in copy.execute("SELECT id FROM agent_sessions")}
        pending = {
            row[0] for row in copy.execute("SELECT id FROM pending_hermes_deletions")
        }
        handoffs = list(copy.execute("SELECT id FROM pending_agent_handoffs"))
        raw = snapshot.read_bytes()
    # The chat waiting for the handoff leaves no mapping, nor its Hermes id's bytes.
    assert mapped == {ordinary}
    assert b"hermes-1" not in raw
    # The ids-only pending record is allowed to stay, and the handoff list is left out.
    assert pending == {other}
    assert handoffs == []
    # Both live records are kept, and Hermes was not asked anything.
    assert live.get(AgentSession, waiting) is not None
    with bind.connect() as connection:
        kept = connection.exec_driver_sql("SELECT id FROM pending_agent_handoffs").all()
    assert [row[0] for row in kept] == [waiting]
    assert hermes_sessions.calls == []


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
