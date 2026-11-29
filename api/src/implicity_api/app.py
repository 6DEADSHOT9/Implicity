import asyncio
import json
import logging
import os
import threading
import traceback
import uuid
from contextlib import asynccontextmanager
from dataclasses import asdict
from typing import Any

from anyio import Lock, create_task_group, sleep_forever
from anyio.abc import TaskGroup, TaskStatus
from fastapi import Body, FastAPI, HTTPException
from fastapi.responses import Response, StreamingResponse
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from implicity_api.access import RequireDevicePasscode
from implicity_api.backup import daily_backups
from implicity_api.db import engine
from implicity_api.stores.agent_snapshot import retry_pending_hermes_deletions
from implicity_api.stores.app import (
    discard_expired_temporary_chats,
    discard_unattached_message_specs,
    retry_agent_handoffs,
)

logger = logging.getLogger(__name__)
MCP_PATH = "/mcp"
AI_SDK_STREAM_HEADERS = {"x-vercel-ai-ui-message-stream": "v1"}


class _AdmittedStreamingResponse(StreamingResponse):
    def __init__(self, content, *, release, on_disconnect, **kwargs):
        super().__init__(content, **kwargs)
        self.release = release
        self.on_disconnect = on_disconnect
        self.disconnected = False

    async def __call__(self, scope, receive, send):
        def mark_disconnected():
            if not self.disconnected:
                self.disconnected = True
                self.on_disconnect()

        async def track_disconnect():
            message = await receive()
            if message["type"] == "http.disconnect":
                mark_disconnected()
            return message

        try:
            await super().__call__(scope, track_disconnect, send)
        except BaseException:
            mark_disconnected()
            raise
        finally:
            try:
                if self.disconnected:
                    close = getattr(self.body_iterator, "aclose", None)
                    if close:
                        try:
                            await close()
                        except BaseException:
                            pass
            finally:
                self.release()


def _rendered_spec_id(value, depth=0):
    if depth > 5:
        return None
    if isinstance(value, dict):
        if isinstance(value.get("id"), str):
            return value["id"]
        for key in ("result", "text", "content", "output"):
            if key in value:
                found = _rendered_spec_id(value[key], depth + 1)
                if found:
                    return found
    elif isinstance(value, list):
        for item in value:
            found = _rendered_spec_id(item, depth + 1)
            if found:
                return found
    elif isinstance(value, str):
        try:
            return _rendered_spec_id(json.loads(value), depth + 1)
        except json.JSONDecodeError:
            return None
    return None


def _chat_error_response(message):
    async def events():
        for part in (
            {"type": "error", "errorText": message},
            {"type": "finish"},
        ):
            yield f"data: {json.dumps(part, separators=(',', ':'))}\n\n"
        yield "data: [DONE]\n\n"

    return StreamingResponse(
        events(), media_type="text/event-stream", headers=AI_SDK_STREAM_HEADERS
    )


def _log_chat_failure(message, error, conversation_id, session_id):
    stack = " <- ".join(
        f"{frame.filename}:{frame.lineno} in {frame.name}"
        for frame in traceback.extract_tb(error.__traceback__)
    )
    logger.error(
        "%s for conversation %s session %s (%s): %s",
        message,
        conversation_id,
        session_id,
        type(error).__name__,
        stack,
    )


async def cleanup_message_specs() -> None:
    # shortcut: one worker thread; revisit if expiry volume grows.
    try:
        await asyncio.to_thread(discard_unattached_message_specs)
    except Exception:
        logger.exception("Unattached message spec cleanup failed")


async def cleanup_temporary_chats(get_agent=None, bind=engine) -> None:
    try:
        await asyncio.to_thread(discard_expired_temporary_chats, get_agent, bind)
        await asyncio.to_thread(retry_agent_handoffs, get_agent, bind)
        # The Agent's own housekeeping: it checks its own table, the App never does.
        await asyncio.to_thread(retry_pending_hermes_deletions, get_agent, bind)
    except Exception:
        logger.exception("Temporary chat cleanup failed")


async def daily_message_spec_cleanup(get_agent=None) -> None:
    while True:
        await asyncio.sleep(24 * 60 * 60)
        await cleanup_message_specs()
        await cleanup_temporary_chats(get_agent)


def create_app(
    allowed_hosts: list[str] | None = None,
    *,
    chat_agent=None,
    app_store_override=None,
    consent_store_override=None,
    passcode: str | None = None,
    proxy_secret: str | None = None,
) -> FastAPI:
    passcode = passcode or os.getenv("IMPLICITY_PASSCODE")
    proxy_secret = proxy_secret or os.getenv("IMPLICITY_PROXY_SECRET")
    if allowed_hosts is None:
        allowed_hosts = os.getenv(
            "MCP_ALLOWED_HOSTS", "localhost:*,127.0.0.1:*,[::1]:*"
        ).split(",")
    mcp_http: ASGIApp | None = None
    mcp_start: tuple[TaskGroup, Lock] | None = None

    def create_mcp_transport():
        from mcp.server.transport_security import TransportSecuritySettings

        from implicity_api.mcp import create_server

        server = create_server()
        transport = server.streamable_http_app(
            streamable_http_path=MCP_PATH,
            transport_security=TransportSecuritySettings(allowed_hosts=allowed_hosts),
        )
        return server, transport

    async def run_mcp(*, task_status: TaskStatus[ASGIApp]) -> None:
        server, transport = await asyncio.to_thread(create_mcp_transport)
        async with server.session_manager.run():
            task_status.started(transport)
            await sleep_forever()

    class MCPTransport:
        async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
            nonlocal mcp_http
            if mcp_start is None:
                raise RuntimeError("MCP requires the API lifespan")
            task_group, lock = mcp_start
            async with lock:
                if mcp_http is None:
                    mcp_http = await task_group.start(run_mcp)
            await mcp_http(scope, receive, send)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        nonlocal mcp_http, mcp_start
        async with create_task_group() as task_group:
            await cleanup_message_specs()
            await cleanup_temporary_chats(get_agent)
            tasks = [
                asyncio.create_task(daily_backups()),
                asyncio.create_task(daily_message_spec_cleanup(get_agent)),
            ]
            mcp_start = task_group, Lock()
            try:
                yield
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                task_group.cancel_scope.cancel()
                mcp_http = None
                mcp_start = None

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(
        RequireDevicePasscode, passcode=passcode, proxy_secret=proxy_secret
    )
    agent = chat_agent
    conversation_store = app_store_override
    consent_store = consent_store_override

    agent_lock = threading.Lock()

    def get_agent():
        # One Agent for the whole app: a leave can only see the turns registered on the
        # Agent it uses, so two first requests must not each build one. The cleanup
        # runs on threads, hence a thread lock.
        nonlocal agent
        with agent_lock:
            if agent is None:
                from implicity_api.modules.agent import HermesAgent

                agent = HermesAgent()
            return agent

    def get_conversation_store():
        nonlocal conversation_store
        if conversation_store is None:
            from implicity_api.modules.app import store

            conversation_store = store
        return conversation_store

    def get_consent_store():
        nonlocal consent_store
        if consent_store is None:
            from implicity_api.modules.memory import store

            consent_store = store
        return consent_store

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/consent")
    def read_consent() -> dict:
        from implicity_api.modules.memory.consent import get_consent

        choices = get_consent(get_consent_store())
        if choices is None:
            raise HTTPException(status_code=404, detail="Consent has not been given")
        return choices

    @app.put("/consent")
    def save_consent(body: Any = Body(None)) -> dict:
        from implicity_api.modules.memory.consent import put_consent

        try:
            return put_consent(get_consent_store(), body)
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @app.get("/api/quota")
    def quota() -> dict:
        return asdict(get_agent().quota())

    @app.post("/api/conversations")
    def new_conversation(body: dict | None = None) -> dict:
        from implicity_api.modules.app.chat import create_conversation

        temporary = (body or {}).get("temporary", False)
        if not isinstance(temporary, bool):
            raise HTTPException(status_code=422, detail="temporary must be a boolean")
        conversation = create_conversation(
            get_conversation_store(), temporary=temporary
        )
        if temporary:
            get_agent().start_conversation(conversation.id, temporary=True)
        else:
            get_agent().start_conversation(conversation.id)
        return {"id": conversation.id, **conversation.data}

    @app.get("/api/conversations")
    def conversations() -> list[dict]:
        from implicity_api.modules.app.chat import list_conversations

        return list_conversations(get_conversation_store())

    @app.delete("/api/conversations/{conversation_id}", status_code=204)
    def leave_conversation(conversation_id: str) -> Response:
        from implicity_api.modules.app.chat import delete_temporary_conversation

        try:
            deleted = delete_temporary_conversation(
                get_conversation_store(), conversation_id, get_agent
            )
        except ValueError as error:
            raise HTTPException(
                status_code=422, detail="Invalid conversation id"
            ) from error
        except Exception as error:
            # The delete and the saved handoff are one commit: neither happened.
            logger.exception("Could not delete a temporary chat")
            raise HTTPException(
                status_code=503, detail="The chat could not be deleted yet"
            ) from error
        if not deleted:
            raise HTTPException(
                status_code=404, detail="Temporary conversation does not exist"
            )
        return Response(status_code=204)

    @app.get("/api/conversations/{conversation_id}")
    def conversation(conversation_id: str) -> dict:
        from implicity_api.modules.app.chat import get_conversation

        try:
            result = get_conversation(get_conversation_store(), conversation_id)
        except ValueError as error:
            raise HTTPException(
                status_code=422, detail="Invalid conversation id"
            ) from error
        if result is None:
            raise HTTPException(status_code=404, detail="Conversation does not exist")
        return result

    @app.post("/api/chat")
    async def chat(body: dict):
        from implicity_api.modules.agent import UserMessage, stream_parts_sse
        from implicity_api.modules.app import (
            MessageAlreadyHasSpecError,
            MessageSpecAlreadyAttachedError,
            MessageSpecNotFoundError,
            attach_message_spec,
        )
        from implicity_api.modules.app.chat import (
            conversation_exists,
            save_message,
            temporary_history,
        )

        conversation_store = get_conversation_store()
        agent = get_agent()
        try:
            conversation_id = str(uuid.UUID(body.get("id", "")))
        except (AttributeError, TypeError, ValueError) as error:
            raise HTTPException(
                status_code=422, detail="Invalid conversation id"
            ) from error
        try:
            session_id = str(uuid.UUID(body.get("session_id", "")))
        except (AttributeError, TypeError, ValueError) as error:
            raise HTTPException(status_code=422, detail="Invalid session id") from error
        if not conversation_exists(conversation_store, conversation_id):
            raise HTTPException(status_code=404, detail="Conversation does not exist")
        messages = body.get("messages")
        last = messages[-1] if isinstance(messages, list) and messages else None
        if not isinstance(last, dict) or last.get("role") != "user":
            raise HTTPException(
                status_code=422, detail="The last message must be from the user"
            )
        parts = last.get("parts")
        if not isinstance(parts, list) or any(
            not isinstance(part, dict)
            or part.get("type") != "text"
            or not isinstance(part.get("text"), str)
            for part in parts
        ):
            raise HTTPException(status_code=422, detail="Message parts must be text")
        text = "".join(part["text"] for part in parts)
        if not text.strip():
            raise HTTPException(status_code=422, detail="A text message is required")

        try:
            agent_parts, release = agent.admit(
                conversation_id,
                UserMessage(
                    text, history=temporary_history(conversation_store, conversation_id)
                ),
            )
        except Exception as error:
            if isinstance(error, (RuntimeError, ValueError)):
                if str(error) == "Hermes API key is not configured":
                    return _chat_error_response("Hermes API key is not configured.")
                if str(error) == "Conversation is already streaming":
                    return _chat_error_response(
                        "This conversation is already responding."
                    )
            _log_chat_failure(
                "Chat admission failed", error, conversation_id, session_id
            )
            return _chat_error_response(
                "The agent could not start this turn. Check Hermes and try again."
            )

        try:
            save_message(conversation_store, conversation_id, session_id, "user", text)
        except Exception:
            release()
            raise

        disconnect_state = {"disconnected": False}

        async def relay():
            answer = []
            text_part_id = None
            render_calls = set()
            rendered_spec_ids = []
            completed = False
            result_handled = False

            def save_result():
                assistant_message = save_message(
                    conversation_store,
                    conversation_id,
                    session_id,
                    "assistant",
                    "".join(answer),
                )
                for spec_id in rendered_spec_ids:
                    try:
                        attach_message_spec(
                            assistant_message.id, spec_id, conversation_store
                        )
                        break
                    except (
                        MessageSpecNotFoundError,
                        MessageSpecAlreadyAttachedError,
                        MessageAlreadyHasSpecError,
                    ):
                        continue

            try:
                try:
                    async for event in stream_parts_sse(agent_parts):
                        terminal = False
                        for line in event.splitlines():
                            if not line.startswith("data: "):
                                continue
                            if line[6:] == "[DONE]":
                                terminal = True
                                continue
                            try:
                                part = json.loads(line[6:])
                            except json.JSONDecodeError:
                                continue
                            if part.get("type") == "finish":
                                terminal = True
                                break
                            if part.get("type") == "text-delta":
                                if (
                                    text_part_id is not None
                                    and text_part_id != part.get("id")
                                ):
                                    answer.append("\n\n")
                                answer.append(part.get("delta", ""))
                                text_part_id = part.get("id")
                            if part.get("type") in {
                                "tool-input-start",
                                "tool-input-available",
                            }:
                                tool_name = str(part.get("toolName", ""))
                                if tool_name == "mcp__implicity__render":
                                    render_calls.add(part.get("toolCallId"))
                            if (
                                part.get("type") == "tool-output-available"
                                and part.get("toolCallId") in render_calls
                            ):
                                spec_id = _rendered_spec_id(part.get("output"))
                                if spec_id and spec_id not in rendered_spec_ids:
                                    rendered_spec_ids.append(spec_id)
                        if terminal:
                            completed = True
                            break
                        yield event
                except asyncio.CancelledError:
                    disconnect_state["disconnected"] = True
                    raise
                except Exception as error:
                    if str(error) in {
                        "Hermes API key is not configured",
                        "Conversation is already streaming",
                    }:
                        message = (
                            "Hermes API key is not configured."
                            if str(error) == "Hermes API key is not configured"
                            else "This conversation is already responding."
                        )
                    else:
                        _log_chat_failure(
                            "Chat relay failed", error, conversation_id, session_id
                        )
                        message = "The answer could not be loaded. Try again."
                    stream_error = message
                else:
                    stream_error = None

                persistence_failed = False
                if answer or rendered_spec_ids:
                    try:
                        save_result()
                    except Exception as error:
                        persistence_failed = True
                        _log_chat_failure(
                            "Could not persist assistant result",
                            error,
                            conversation_id,
                            session_id,
                        )
                result_handled = True
                if persistence_failed:
                    stream_error = "Could not save the answer. Try again."
                if stream_error:
                    for part in (
                        {"type": "error", "errorText": stream_error},
                        {"type": "finish"},
                    ):
                        yield f"data: {json.dumps(part, separators=(',', ':'))}\n\n"
                    yield "data: [DONE]\n\n"
                elif completed:
                    yield 'data: {"type":"finish"}\n\n'
                    yield "data: [DONE]\n\n"
            finally:
                if disconnect_state["disconnected"] and not result_handled:
                    result_handled = True
                    if answer or rendered_spec_ids:
                        try:
                            save_result()
                        except Exception as error:
                            _log_chat_failure(
                                "Could not persist partial assistant result",
                                error,
                                conversation_id,
                                session_id,
                            )
                    agent.cancel(conversation_id)

        return _AdmittedStreamingResponse(
            relay(),
            release=release,
            on_disconnect=lambda: disconnect_state.__setitem__("disconnected", True),
            media_type="text/event-stream",
            headers=AI_SDK_STREAM_HEADERS,
        )

    app.mount("/", Starlette(routes=[Route(MCP_PATH, MCPTransport())]))
    return app


app = create_app()
