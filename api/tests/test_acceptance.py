import importlib.util
import json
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
