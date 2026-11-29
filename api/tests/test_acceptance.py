import importlib.util
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "acceptance", Path(__file__).resolve().parents[2] / "scripts" / "acceptance.py"
)
acceptance = importlib.util.module_from_spec(spec)
spec.loader.exec_module(acceptance)

RENDER, CATALOGUE = "mcp__implicity__render", "mcp__implicity__catalogue"
PARTS = [
    {"type": "start", "messageId": "m"},
    {"type": "text-delta", "id": "t", "delta": "PO"},
    {"type": "text-delta", "id": "t", "delta": "NG"},
    {"type": "tool-input-available", "toolCallId": "a", "toolName": RENDER},
    {"type": "tool-input-available", "toolCallId": "b", "toolName": CATALOGUE},
    {"type": "tool-output-available", "toolCallId": "b", "output": {"x": 1}},
    {"type": "tool-output-available", "toolCallId": "a", "output": {"id": "s1"}},
    {"type": "finish"},
]
STREAM = [f"data: {json.dumps(part)}\n".encode() for part in PARTS] + [
    b"\n",
    b"data: [DONE]\n",
]


def test_stream_parts_give_the_answer_and_only_the_render_results():
    parts = acceptance.sse_parts(STREAM)
    assert [part["type"] for part in parts][:3] == ["start", "text-delta", "text-delta"]
    assert acceptance.answer_text(parts) == "PONG"
    assert acceptance.render_outputs(parts) == [{"id": "s1"}]


def test_a_turn_without_a_render_call_has_no_render_result():
    parts = acceptance.sse_parts([s for s in STREAM if RENDER.encode() not in s])
    assert acceptance.render_outputs(parts) == []


def test_a_person_is_needed_only_when_nothing_failed():
    ok, human, fail = ("PASS", ""), ("NEEDS A PERSON", ""), ("FAIL", "")
    assert acceptance.exit_code({"a": ok, "b": ok}) == 0
    assert acceptance.exit_code({"a": ok, "b": human}) == 3
    assert acceptance.exit_code({"a": fail, "b": human}) == 1


def test_env_values_are_read_and_free_ports_differ():
    assert acceptance.parse_env("# note\nA=1\nB = two \nnot a pair\n") == {
        "A": "1",
        "B": "two",
    }
    assert len(set(acceptance.free_ports(3))) == 3


def _stub_web(render_works):
    """A web server that answers like the chat API, for check 2's logic."""
    turns = []

    class Handler(BaseHTTPRequestHandler):
        def reply(self, body, kind="application/json"):
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.end_headers()
            self.wfile.write(
                body if isinstance(body, bytes) else json.dumps(body).encode()
            )

        def do_POST(self):
            size = int(self.headers["Content-Length"])
            body = json.loads(self.rfile.read(size))
            if self.path == "/api/conversations":
                return self.reply({"id": "c1"})
            turns.append(body["messages"][-1]["parts"][0]["text"])
            parts = [{"type": "text-delta", "id": "t", "delta": "PONG"}]
            if len(turns) == 2 and render_works:
                parts = PARTS
            self.reply(
                "".join(f"data: {json.dumps(p)}\n\n" for p in parts).encode(),
                "text/event-stream",
            )

        def do_GET(self):
            self.reply({"messages": [{"role": "user"}, {"role": "assistant"}]})

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_port}"


def test_chat_check_passes_only_when_the_model_calls_render(monkeypatch):
    monkeypatch.setattr(acceptance, "codex_signed_in", lambda cwd: True)
    for render_works, expected in ((True, "PASS"), (False, "FAIL")):
        server, web = _stub_web(render_works)
        try:
            status, detail = acceptance.check_chat(Path("."), web)
        finally:
            server.shutdown()
        assert status == expected, detail


def test_chat_check_asks_the_owner_to_sign_in_and_never_fakes_it(monkeypatch):
    monkeypatch.setattr(acceptance, "codex_signed_in", lambda cwd: False)
    status, detail = acceptance.check_chat(Path("/stack"), "http://127.0.0.1:1")
    assert status == "NEEDS A PERSON"
    assert "hermes auth add openai-codex" in detail and "/stack" in detail


def test_a_render_result_counts_only_when_it_carries_a_spec_id():
    wrapped = {"content": [{"type": "text", "text": '{"id": "s1"}'}]}
    assert acceptance.spec_id({"id": "s1"}) == "s1"
    assert acceptance.spec_id(wrapped) == "s1"
    assert acceptance.spec_id({"content": [{"text": "Invalid message spec"}]}) is None
    assert acceptance.spec_id("Invalid message spec: bad") is None
