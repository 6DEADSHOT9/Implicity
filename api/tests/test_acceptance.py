import importlib.util
import json
import os
import shlex
import subprocess
import sys
import tempfile
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from test_event_acceptance import Shell

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "acceptance.py"
API_SRC = SCRIPT.parents[1] / "api" / "src"
spec = importlib.util.spec_from_file_location("acceptance", SCRIPT)
acceptance = importlib.util.module_from_spec(spec)
spec.loader.exec_module(acceptance)

RENDER, CATALOGUE = acceptance.RENDER, acceptance.CATALOGUE


def part(kind, **fields):
    return {"type": kind, **fields}


SPEC = "33d9b476-8ea3-4583-8105-2ea31731e37d"


def wrapped(inner):
    """How Hermes hands a tool result back: text holding JSON holding the tool JSON."""
    return [{"type": "input_text", "text": json.dumps({"result": json.dumps(inner)})}]


CATALOGUE_OK = wrapped({"registry_version": 9, "components": [{"name": "Card"}]})
RENDER_OK = wrapped({"id": SPEC})
RENDER_ERROR = [
    {"type": "input_text", "text": json.dumps({"error": "Invalid message spec: x"})}
]


def good_render_turn(
    output=None, render=RENDER, catalogue_first=True, catalogue=None, rid="a"
):
    output = RENDER_OK if output is None else output
    catalogue = CATALOGUE_OK if catalogue is None else catalogue
    first = [
        part("tool-input-available", toolCallId="b", toolName=CATALOGUE),
        part("tool-output-available", toolCallId="b", output=catalogue),
    ]
    call = [
        part("tool-input-available", toolCallId=rid, toolName=render),
        part("tool-output-available", toolCallId=rid, output=output),
    ]
    steps = first + call if catalogue_first else call + first
    return [
        part("start"),
        *steps,
        part("text-delta", id="t", delta="done"),
        part("finish"),
    ]


PONG = [part("text-delta", id="t", delta="PONG"), part("finish")]


def sse(parts):
    return "".join(f"data: {json.dumps(p)}\n\n" for p in parts).encode()


def test_render_counts_only_a_completed_catalogue_then_a_render_with_a_spec_id():
    assert acceptance.render_result(good_render_turn()) == (SPEC, "")
    found, why = acceptance.render_result(good_render_turn(render="mcp__other__render"))
    assert found is None and "never called" in why
    found, why = acceptance.render_result(good_render_turn(catalogue_first=False))
    assert found is None and "Catalogue did not finish" in why


@pytest.mark.parametrize(
    "output",
    [
        {},
        "Invalid message spec",
        RENDER_ERROR,
        wrapped({"id": SPEC, "error": "Invalid message spec"}),  # an error with an id
        [{"type": "input_text", "text": json.dumps({"error": "x", "id": SPEC})}],
        wrapped({"id": "bogus"}),  # not the app's UUID
        wrapped({"id": SPEC.upper()}),
        wrapped({"id": ""}),
    ],
)
def test_render_fails_unless_it_succeeded_with_a_uuid_spec_id(output):
    found, why = acceptance.render_result(good_render_turn(output))
    assert found is None and "no valid spec id" in why


def test_a_failed_catalogue_does_not_count_as_having_finished():
    for failed in (
        wrapped({"error": "boom"}),
        [{"type": "input_text", "text": json.dumps({"error": "boom"})}],
        {},
    ):
        found, why = acceptance.render_result(good_render_turn(catalogue=failed))
        assert found is None and "Catalogue" in why


def test_a_tool_that_errored_at_the_stream_level_is_not_a_success():
    parts = good_render_turn()
    for p in parts:
        if p.get("toolCallId") == "a" and p["type"] == "tool-output-available":
            p["type"] = "tool-output-error"
            p["errorText"] = "failed"
    found, why = acceptance.render_result(parts)
    assert found is None


FIRST_TURN = [{"id": "m1", "role": "user"}, {"id": "m2", "role": "assistant"}]


def stub_web(turns, stored=None, status=200):
    """A web server that answers like the chat API, one prepared stream per turn."""
    seen, reads = [], []

    class Handler(BaseHTTPRequestHandler):
        def reply(self, body, kind="application/json", code=200):
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.end_headers()
            self.wfile.write(
                body if isinstance(body, bytes) else json.dumps(body).encode()
            )

        def do_POST(self):
            size = int(self.headers["Content-Length"])
            body = json.loads(self.rfile.read(size))
            if status != 200:
                return self.reply({"detail": "broken"}, code=status)
            if self.path == "/api/conversations":
                return self.reply({"id": "c1"})
            seen.append(body["messages"][-1]["parts"][0]["text"])
            self.reply(sse(turns[len(seen) - 1]), "text/event-stream")

        def do_GET(self):
            reads.append(1)
            # The first read follows the first turn, the second the Render turn.
            self.reply({"messages": FIRST_TURN if len(reads) == 1 else stored})

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_port}"


def run_chat(turns, stored, status=200, state=lambda: ("ok", "")):
    server, web = stub_web(turns, stored, status)
    try:
        return acceptance.check_chat(Path("/stack"), web, state)
    finally:
        server.shutdown()


ATTACHED = [
    *FIRST_TURN,
    {"id": "m3", "role": "user"},
    {"id": "m4", "role": "assistant", "message_spec_id": SPEC},
]


def test_chat_check_passes_a_completed_turn_and_a_render_stored_on_the_answer():
    status, detail = run_chat([PONG, good_render_turn()], ATTACHED)
    assert status == "PASS", detail
    assert SPEC in detail


@pytest.mark.parametrize("output", [RENDER_ERROR, wrapped({"id": "bogus"})])
def test_chat_check_fails_a_render_with_no_valid_spec_id(output):
    status, detail = run_chat([PONG, good_render_turn(output)], ATTACHED)
    assert status == "FAIL" and "no valid spec id" in detail


def test_chat_check_fails_an_error_that_carries_an_id_even_when_the_answer_has_it():
    error = wrapped({"id": "bogus", "error": "Invalid message spec"})
    stored = [
        *FIRST_TURN,
        {"id": "m4", "role": "assistant", "message_spec_id": "bogus"},
    ]
    status, detail = run_chat([PONG, good_render_turn(error)], stored)
    assert status == "FAIL"


def test_chat_check_fails_a_spec_the_stored_answer_does_not_carry():
    mine = [*FIRST_TURN, {"id": "m3", "role": "user"}]
    for stored in (
        [*mine, {"id": "m4", "role": "assistant"}],
        [*mine, {"id": "m4", "role": "assistant", "message_spec_id": "other"}],
        [*mine, {"id": "m4", "role": "user", "message_spec_id": SPEC}],
        [],
    ):
        status, detail = run_chat([PONG, good_render_turn()], stored)
        assert status == "FAIL" and "stored assistant message" in detail


def test_chat_check_needs_the_answer_to_be_a_new_message_of_this_turn():
    # The spec is on an assistant message that was already there before the Render turn.
    old = [
        {"id": "m1", "role": "user"},
        {"id": "m2", "role": "assistant", "message_spec_id": SPEC},
    ]
    stored = [*old, {"id": "m3", "role": "user"}, {"id": "m4", "role": "assistant"}]
    assert run_chat([PONG, good_render_turn()], stored)[0] == "FAIL"
    assert run_chat([PONG, good_render_turn()], old)[0] == "FAIL"


def test_chat_check_fails_an_incomplete_or_errored_stream():
    unfinished = good_render_turn()[:-1]
    status, detail = run_chat([PONG, unfinished], ATTACHED)
    assert status == "FAIL" and "never completed" in detail
    errored = [
        *good_render_turn()[:-1],
        part("error", errorText="boom"),
        part("finish"),
    ]
    status, detail = run_chat([PONG, errored], ATTACHED)
    assert status == "FAIL" and "boom" in detail
    status, detail = run_chat([[part("finish")], good_render_turn()], ATTACHED)
    assert status == "FAIL" and "not PONG" in detail


def test_chat_check_fails_when_the_api_fails():
    status, detail = run_chat([], [], status=500)
    assert status == "FAIL" and "chat API failed" in detail
    status, detail = acceptance.check_chat(
        Path("/s"), "http://127.0.0.1:1", lambda: ("ok", "")
    )
    assert status == "FAIL" and "chat API failed" in detail


def test_chat_check_asks_for_a_sign_in_it_can_print_and_never_fakes_it():
    status, detail = acceptance.check_chat(
        Path("/stack"),
        "http://127.0.0.1:1",
        lambda: ("signed-out", ""),
        sign_in="cd /stack && the pinned sign-in command",
    )
    assert status == "NEEDS A PERSON"
    assert "cd /stack && the pinned sign-in command" in detail


@pytest.mark.parametrize("state", ["wrong-provider", "error"])
def test_chat_check_fails_when_hermes_is_not_set_up_to_answer(state):
    status, _ = acceptance.check_chat(
        Path("/s"), "http://127.0.0.1:1", lambda: (state, "why")
    )
    assert status == "FAIL"


class FakeStack:
    def __init__(self, model, auth):
        self.model, self.auth = model, auth

    def hermes(self, *args):
        if args[:2] == ("config", "get"):
            return subprocess.CompletedProcess(args, 0, json.dumps(self.model), "")
        return subprocess.CompletedProcess(args, *self.auth)


@pytest.mark.parametrize(
    ("model", "auth", "expected"),
    [
        ({"provider": "openai-codex"}, (0, "openai-codex: authenticated", ""), "ok"),
        (
            {"provider": "openai-codex"},
            (0, "openai-codex: logged out (x)", ""),
            "signed-out",
        ),
        # Credentials for the configured provider exist, but another one is active.
        (
            {"provider": "auto", "base_url": "https://x"},
            (0, "openai-codex: authenticated", ""),
            "wrong-provider",
        ),
        (
            {"provider": "anthropic"},
            (0, "openai-codex: authenticated", ""),
            "wrong-provider",
        ),
        ({"provider": "openai-codex"}, (1, "", "boom"), "error"),
        ({"provider": "openai-codex"}, (0, "something else", ""), "error"),
    ],
)
def test_hermes_state_reads_the_active_provider_from_hermes(model, auth, expected):
    assert acceptance.hermes_state(FakeStack(model, auth))[0] == expected


class SetupStack:
    """A stack whose setup runs are scripted, for check 1."""

    def __init__(self, runs, health=None, snapshots=None):
        self.runs = list(runs)
        self.health = list(health or [(True, "14/14 services healthy")] * 9)
        self.snapshots = list(snapshots or [{"a": 1}] * 2)

    def make_setup(self):
        return self.runs.pop(0)

    def healthy(self):
        return self.health.pop(0)

    def snapshot(self):
        return self.snapshots.pop(0)


KEY = (2, "...\nsetup-status: event-store-key-needed\nmake: *** [setup] Error 2\n")
SIGN_IN = (2, "...\nsetup-status: sign-in-needed\nmake: *** [setup] Error 2\n")
DONE = (0, "setup-status: complete\n")
RECIPE_ERROR = (2, "alembic: Can't locate revision\nmake: *** [setup] Error 2\n")


def check_setup(stack):
    bootstrapped = []
    result = acceptance.check_setup(stack, lambda: bootstrapped.append(1))
    return result, bootstrapped


def test_setup_passes_when_it_stops_where_it_says_and_a_repeat_changes_nothing():
    (status, detail), bootstrapped = check_setup(SetupStack([KEY, SIGN_IN, SIGN_IN]))
    assert status == "PASS", detail
    assert bootstrapped == [1]
    assert check_setup(SetupStack([KEY, DONE, DONE]))[0][0] == "PASS"


def test_setup_fails_on_an_unrelated_recipe_error_even_though_make_also_exits_2():
    (status, detail), bootstrapped = check_setup(SetupStack([RECIPE_ERROR]))
    assert status == "FAIL" and "None" in detail and not bootstrapped
    assert check_setup(SetupStack([KEY, RECIPE_ERROR]))[0][0] == "FAIL"


def test_setup_fails_on_two_identical_unexpected_failures_after_the_key():
    status, detail = check_setup(SetupStack([KEY, RECIPE_ERROR, RECIPE_ERROR]))[0]
    assert status == "FAIL" and "run after the key" in detail


def test_setup_fails_when_a_step_leaves_a_service_unhealthy():
    bad = (False, "13/14 services healthy; not healthy: ['hermes']")
    for index in range(3):
        health = [(True, "ok")] * 3
        health[index] = bad
        status, detail = check_setup(SetupStack([KEY, SIGN_IN, SIGN_IN], health))[0]
        assert status == "FAIL" and "hermes" in detail


def test_setup_fails_when_a_repeat_run_changes_what_it_manages():
    stack = SetupStack(
        [KEY, SIGN_IN, SIGN_IN], snapshots=[{"tools": "a"}, {"tools": "b"}]
    )
    status, detail = check_setup(stack)[0]
    assert status == "FAIL" and "changed ['tools']" in detail


class InspectedStack(acceptance.Stack):
    """A stack whose observations are scripted, to test what check 1 compares."""

    def __init__(self, tmp_path, **seen):
        (tmp_path / ".env.example").write_text("")
        (tmp_path / ".env").write_text("A=1\n")
        super().__init__(tmp_path, "p", base_env={})
        self.seen = {
            "ids": ["c1", "c2"],
            "started": {"c1": "t1", "c2": "t2"},
            "migration": (0, "0005 (head)\n"),
            "queries": {"daily": "SELECT 1"},
            "model": '{"provider": "openai-codex"}',
            "tools": '{"implicity": {"url": "u", "enabled": true}}',
            **seen,
        }

    def compose(self, *args, **kwargs):
        out = ""
        if args[:2] == ("ps", "-q"):
            out = "\n".join(self.seen["ids"])
        if "alembic" in args:
            code, out = self.seen["migration"]
            return subprocess.CompletedProcess(args, code, out, "")
        return subprocess.CompletedProcess(args, 0, out, "")

    def hermes(self, *args):
        key = "model" if "model" in args else "tools"
        code = self.seen.get(f"{key}_rc", 0)
        return subprocess.CompletedProcess(args, code, self.seen[key], "")

    def started_at(self, ids):
        return {i: self.seen["started"][i] for i in ids}

    def registered_queries(self):
        return self.seen["queries"]


def test_a_snapshot_sees_lifecycle_and_the_event_stores_registered_queries(tmp_path):
    base = InspectedStack(tmp_path).snapshot()
    assert base == InspectedStack(tmp_path).snapshot()  # a quiet repeat is equal
    restarted = InspectedStack(tmp_path, started={"c1": "t1", "c2": "t9"})
    assert restarted.snapshot() != base  # same ids, restarted
    changed = InspectedStack(tmp_path, queries={"daily": "SELECT 2"}).snapshot()
    assert changed != base
    other_tools = InspectedStack(tmp_path, tools="{}").snapshot()
    assert other_tools != base


def test_a_snapshot_that_cannot_read_the_migration_state_is_an_error(tmp_path):
    with pytest.raises(RuntimeError, match="migration"):
        InspectedStack(tmp_path, migration=(1, "")).snapshot()


@pytest.mark.parametrize("which", ["model", "tools"])
def test_a_snapshot_needs_both_hermes_reads_to_succeed_and_to_be_json(tmp_path, which):
    with pytest.raises(RuntimeError, match="Hermes"):
        InspectedStack(tmp_path, **{f"{which}_rc": 1, which: ""}).snapshot()
    with pytest.raises(RuntimeError, match="Hermes"):
        InspectedStack(tmp_path, **{which: "not json"}).snapshot()


class ReadsFailOnThe(SetupStack):
    """A healthy setup whose Hermes reads fail on one of its two snapshots."""

    def __init__(self, tmp_path, fail_on, which):
        super().__init__([KEY, SIGN_IN, SIGN_IN])
        self.tmp_path, self.fail_on, self.which, self.taken = (
            tmp_path,
            fail_on,
            which,
            0,
        )

    def snapshot(self):
        self.taken += 1
        seen = (
            {f"{self.which}_rc": 1, self.which: ""}
            if self.taken == self.fail_on
            else {}
        )
        return InspectedStack(self.tmp_path, **seen).snapshot()


@pytest.mark.parametrize("fail_on", [1, 2])
@pytest.mark.parametrize("which", ["model", "tools"])
def test_check_1_fails_when_a_hermes_setting_cannot_be_read_on_either_snapshot(
    tmp_path, fail_on, which
):
    status, detail = check_setup(ReadsFailOnThe(tmp_path, fail_on, which))[0]
    assert status == "FAIL" and "Hermes" in detail
    healthy = check_setup(ReadsFailOnThe(tmp_path, 0, which))[0]
    assert healthy[0] == "PASS"


class BrokenSnapshot(SetupStack):
    def snapshot(self):
        raise RuntimeError("could not read the migration state")


def test_check_1_fails_when_the_state_cannot_be_read():
    status, detail = check_setup(BrokenSnapshot([KEY, SIGN_IN, SIGN_IN]))[0]
    assert status == "FAIL" and "migration state" in detail


def test_the_runner_never_names_the_event_store():
    # Rule 6: only the event source implementation and the capture wrapper may.
    assert "posthog" not in SCRIPT.read_text().lower()


def test_exit_code_and_env_parsing():
    ok, human, fail = ("PASS", ""), ("NEEDS A PERSON", ""), ("FAIL", "")
    assert acceptance.exit_code({"a": ok}) == 0
    assert acceptance.exit_code({"a": ok, "b": human}) == 3
    assert acceptance.exit_code({"a": fail, "b": human}) == 1
    assert len(set(acceptance.free_ports(3))) == 3
    assert len(set(acceptance.free_ports(3))) == 3


def test_stray_compose_and_port_overrides_are_dropped():
    clean = acceptance.clean_environ(
        {
            "COMPOSE_PROJECT_NAME": "someone-else",
            "COMPOSE_FILE": "/x.yaml",
            "COMPOSE_PROFILES": "production",
            "WEB_PORT": "1",
            "POSTHOG_PORT": "2",
            "HERMES_API_KEY": "k",
            "VITE_POSTHOG_API_KEY": "v",
            "PATH": "/bin",
            "HOME": "/h",
        },
        SCRIPT.parents[1],
    )
    assert clean == {"PATH": "/bin", "HOME": "/h"}


FIXTURE = """
name: fixture
services:
  sleeper:
    image: postgres:15.12-alpine
    command: ["sleep", "300"]
    volumes: [data:/data]
volumes:
  data: {}
"""


def docker_available():
    return subprocess.run(["docker", "info"], capture_output=True).returncode == 0


def compose_project(directory, project, *args, env=None):
    (directory / "compose.yaml").write_text(FIXTURE)
    (directory / ".env.example").write_text("")
    (directory / ".env").write_text("")
    return subprocess.run(
        [
            "docker",
            "compose",
            "-p",
            project,
            "-f",
            str(directory / "compose.yaml"),
            *args,
        ],
        cwd=directory,
        env={**os.environ, **(env or {})},
        check=True,
        capture_output=True,
        text=True,
    )


def listed(project):
    out = subprocess.run(
        [
            "docker",
            "ps",
            "-a",
            "-q",
            "--filter",
            f"label=com.docker.compose.project={project}",
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    volumes = subprocess.run(
        [
            "docker",
            "volume",
            "ls",
            "-q",
            "--filter",
            f"label=com.docker.compose.project={project}",
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    return out, volumes


@pytest.mark.skipif(not docker_available(), reason="needs Docker")
def test_a_fresh_run_removes_only_its_own_project_whatever_the_caller_exported(
    tmp_path, monkeypatch
):
    unrelated, own, impostor = (f"acc-test-{n}-{uuid.uuid4().hex[:6]}" for n in "uoi")
    a, b, c = (tmp_path / n for n in "abc")
    for d in (a, b, c):
        d.mkdir()
    try:
        compose_project(a, unrelated, "up", "-d")
        # The caller has the unrelated project selected, as an exported override.
        monkeypatch.setenv("COMPOSE_PROJECT_NAME", unrelated)
        monkeypatch.setenv("COMPOSE_FILE", str(a / "compose.yaml"))
        monkeypatch.setenv("COMPOSE_PROFILES", "production")
        for name in ("compose.yaml", ".env.example", ".env"):
            (b / name).write_text(FIXTURE if name == "compose.yaml" else "")
        stack = acceptance.Stack(b, own)
        stack.claim()  # nothing has this project's name yet
        stack.record_owner()  # as a fresh run does, before it creates anything
        stack.compose("up", "-d", "--no-build", "--pull", "never")
        assert listed(own)[0] and listed(unrelated)[0]
        # A nested command, like the compose calls in setup, sees this run's project.
        nested = subprocess.run(
            ["docker", "compose", "ps", "-q"],
            cwd=b, env=stack.env, capture_output=True, text=True, check=True,
        ).stdout.split()  # fmt: skip
        assert sorted(n[:12] for n in nested) == sorted(listed(own)[0])
        # The command printed for the retained stack acts on it, from any directory.
        printed = shlex.split(stack.command("ps", "-q"))
        out = subprocess.run(
            printed, cwd=tmp_path, capture_output=True, text=True, check=True
        ).stdout.split()
        assert sorted(n[:12] for n in out) == sorted(listed(own)[0])
        before = listed(unrelated)
        assert stack.teardown() == "removed"
        assert listed(own) == ([], [])
        assert listed(unrelated) == before  # untouched: containers and volume both
        # A project this directory never recorded making is left in place.
        compose_project(c, impostor, "up", "-d")
        refused = acceptance.Stack(b, impostor)
        assert "not this run's" in refused.teardown()
        assert listed(impostor)[0]
        with pytest.raises(RuntimeError, match="already has resources"):
            refused.claim()
    finally:
        for project, directory in ((unrelated, a), (own, b), (impostor, c)):
            subprocess.run(
                [
                    "docker",
                    "compose",
                    "-p",
                    project,
                    "-f",
                    str(directory / "compose.yaml"),
                    "down",
                    "--volumes",
                    "--remove-orphans",
                ],
                capture_output=True,
                cwd=directory,
            )


def retained(
    tmp_path, name="implicity review", project="implicity-acceptance-1", record=True
):
    directory = tmp_path / name
    directory.mkdir()
    (directory / "compose.yaml").write_text(FIXTURE)
    (directory / ".env.example").write_text("")
    (directory / ".env").write_text(f"COMPOSE_PROJECT_NAME={project}\n")
    stack = acceptance.Stack(directory, project)
    if record:
        stack.record_owner()  # what a fresh run writes when it creates the stack
    return stack


def test_follow_up_commands_name_this_stack_and_survive_a_path_with_spaces(tmp_path):
    stack = retained(tmp_path)
    argv = shlex.split(stack.command("down", "--volumes", "--remove-orphans"))
    assert argv[:4] == ["docker", "compose", "-p", "implicity-acceptance-1"]
    assert argv[argv.index("-f") + 1] == str(stack.directory / "compose.yaml")
    assert argv[argv.index("--env-file") + 1] == str(stack.directory / ".env")
    assert argv[-3:] == ["down", "--volumes", "--remove-orphans"]
    resume = shlex.split(stack.resume_command())
    assert resume[:2] == ["cd", str(stack.directory)] and resume[2] == "&&"
    sign_in = stack.sign_in_message()
    assert "hermes auth add openai-codex --type oauth" in sign_in
    assert shlex.quote(str(stack.directory)) in sign_in


def test_a_retained_clone_acts_on_its_own_recorded_project_not_an_exported_one(
    tmp_path,
):
    stack = retained(tmp_path)
    exported = {"COMPOSE_PROJECT_NAME": "someone-else", "COMPOSE_FILE": "/x.yaml"}
    assert acceptance.resolve_project(stack.directory, exported) == (
        "implicity-acceptance-1"
    )
    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / ".env").write_text("WEB_PORT=1\n")
    assert acceptance.resolve_project(plain, {}) == "implicity-6deadshot9-local"
    assert acceptance.resolve_project(plain, exported) == "someone-else"


def test_a_failed_teardown_is_not_reported_as_removed_and_the_clone_is_kept(
    tmp_path, monkeypatch
):
    stack = retained(tmp_path)
    monkeypatch.setattr(stack, "owned", lambda: (True, ""))
    failed = subprocess.CompletedProcess([], 1, "", "")
    monkeypatch.setattr(stack, "compose", lambda *a, **k: failed)
    monkeypatch.setattr(stack, "existing", lambda: [])
    assert stack.teardown() != "removed"
    # Compose said yes, but resources of the project are still there.
    ok = subprocess.CompletedProcess([], 0, "", "")
    monkeypatch.setattr(stack, "compose", lambda *a, **k: ok)
    monkeypatch.setattr(stack, "existing", lambda: ["volume-1"])
    assert stack.teardown() != "removed"
    monkeypatch.setattr(stack, "existing", lambda: [])
    assert stack.teardown() == "removed"
    kept = acceptance.finish(stack, stack.directory, "left in place")
    assert stack.directory.exists() and kept == "left in place"
    acceptance.finish(stack, stack.directory, "removed")
    assert not stack.directory.exists()


class StackWithKeys:
    """A stack for check 4: only its event store's keys matter here."""

    directory = Path("/stack")

    def __init__(self):
        self.shell = Shell(keys=("owners-key",))

    def compose(self, *args, input="", **kwargs):
        return subprocess.CompletedProcess(args, 0, self.shell(*args, input=input), "")


@pytest.mark.parametrize("outcome", ["passes", "browser fails", "reading breaks"])
def test_check_4_leaves_the_stack_with_the_keys_it_started_with(
    monkeypatch, tmp_path, outcome
):
    stack = StackWithKeys()
    chat = "bfea71ba-eca0-43b1-a207-a1da92409f24"

    def browser(directory, spec, env):
        if outcome == "browser fails":
            return "FAIL", "the browser broke"
        run = {"conversationId": chat, "sessionId": chat, "completedReply": False}
        Path(env["ACCEPTANCE_RUN_FILE"]).write_text(json.dumps(run))
        return "PASS", ""

    def wait(*args, **kwargs):
        if outcome == "reading breaks":
            raise OSError("event store unreachable")
        return [{"event": "message_sent"}], []

    monkeypatch.setattr(acceptance, "browser", browser)
    monkeypatch.setattr(acceptance.events, "wait_for_events", wait)
    monkeypatch.setattr(
        acceptance.events, "expectations", lambda *a: {"token": "t", "vocabulary": {}}
    )
    status, detail = acceptance.check_events(stack, VALUES, "http://127.0.0.1:1")
    assert status == ("PASS" if outcome == "passes" else "FAIL"), detail
    assert stack.shell.keys == ["owners-key"]
    assert sum("objects.create" in x for x in stack.shell.scripts) == 1


VALUES = {"POSTHOG_PROJECT_ID": "7", "POSTHOG_PORT": "18999"}


def test_check_1_passes_at_the_repeat_run_that_changes_nothing():
    # Setup is the one command: it passes at the repeat run, healthy, changing nothing.
    stack = SetupStack([KEY, SIGN_IN, SIGN_IN])
    assert acceptance.check_setup(stack, lambda: None)[0] == "PASS"
    assert (
        not stack.runs and not stack.snapshots
    )  # all three runs and both snapshots were used
    # Stopping where it says, twice, is not yet a pass: the repeat run is missing.
    short = SetupStack([KEY, SIGN_IN])
    with pytest.raises(IndexError):
        acceptance.check_setup(short, lambda: None)


def test_the_sign_in_the_runner_prints_is_the_pinned_command_for_this_stack(
    tmp_path, monkeypatch
):
    stack = retained(tmp_path)
    monkeypatch.setattr(acceptance, "hermes_state", lambda s: ("signed-out", ""))
    monkeypatch.setattr(acceptance, "browser", lambda *a: ("PASS", ""))
    monkeypatch.setattr(acceptance, "check_events", lambda *a: ("PASS", ""))
    results = acceptance.stack_checks(stack, {"WEB_PORT": "1"})
    status, detail = results["2 chat through Hermes"]
    assert status == "NEEDS A PERSON"
    assert stack.command("exec", "hermes", "hermes", "auth", "add") in detail
    assert stack.resume_command() in detail


def test_the_render_prompt_asks_in_plain_words_and_does_not_hand_over_the_spec_shape():
    # #176 made Render advertise the spec schema, so an ordinary request must do.
    prompt = acceptance.RENDER_PROMPT
    assert not any(
        word in prompt for word in ("{", "registry_version", "elements", "root")
    )
    assert "card" in prompt.lower() or "table" in prompt.lower()


class Foreign(Exception):
    pass


def foreign_stack(tmp_path, monkeypatch):
    stack = retained(tmp_path)
    calls = []
    monkeypatch.setattr(
        stack,
        "owned",
        lambda: (
            False,
            "container 0123456789ab of project p was started in '/elsewhere'",
        ),
    )
    monkeypatch.setattr(
        stack, "compose", lambda *a, **k: calls.append(a) or pytest.fail("touched it")
    )
    return stack, calls


def test_a_refused_teardown_names_the_container_and_suggests_no_destructive_command(
    tmp_path, monkeypatch
):
    stack, calls = foreign_stack(tmp_path, monkeypatch)
    outcome = stack.teardown()
    assert outcome.refused and outcome != "removed" and not calls
    text = acceptance.handoff(stack, stack.directory, kept=False, outcome=outcome)
    assert "0123456789ab" in text and str(stack.directory) in text
    assert "docker" not in text and "--volumes" not in text
    assert "make acceptance-down" not in text  # nothing to retry: it is not this run's
    assert stack.directory.exists()


def test_a_stack_left_for_a_sign_in_is_checked_before_any_command_is_printed(
    tmp_path, monkeypatch
):
    stack, calls = foreign_stack(tmp_path, monkeypatch)
    text = acceptance.handoff(stack, stack.directory, kept=True, outcome=None)
    assert "0123456789ab" in text and "docker" not in text
    assert "--volumes" not in text and "acceptance-down" not in text


def test_a_failed_removal_keeps_the_clone_and_retries_through_the_ownership_check(
    tmp_path, monkeypatch
):
    stack = retained(tmp_path)
    monkeypatch.setattr(stack, "owned", lambda: (True, ""))
    failed = subprocess.CompletedProcess([], 1, "", "")
    monkeypatch.setattr(stack, "compose", lambda *a, **k: failed)
    outcome = stack.teardown()
    assert not outcome.refused and outcome != "removed"
    text = acceptance.handoff(stack, stack.directory, kept=False, outcome=outcome)
    assert "make acceptance-down" in text and str(stack.directory) in text
    assert "--volumes" not in text  # the retry is the checked entry, not a raw command
    kept = acceptance.finish(stack, stack.directory, outcome)
    assert stack.directory.exists() and kept == outcome


def test_a_stack_left_running_offers_a_checked_removal_and_a_pinned_stop(
    tmp_path, monkeypatch
):
    stack = retained(tmp_path)
    monkeypatch.setattr(stack, "owned", lambda: (True, ""))
    text = acceptance.handoff(stack, stack.directory, kept=True, outcome=None)
    assert stack.command("down", "--remove-orphans") in text
    assert "make acceptance-down" in text and "--volumes" not in text


def test_the_teardown_entry_point_removes_only_what_the_ownership_check_allows(
    tmp_path, monkeypatch
):
    stack, calls = foreign_stack(tmp_path, monkeypatch)
    monkeypatch.setattr(acceptance, "Stack", lambda *a, **k: stack)
    code, text = acceptance.teardown_here(stack.directory, {})
    assert code == 1 and not calls and "0123456789ab" in text


def test_every_sign_in_command_setup_prints_names_the_stack_it_runs_in(monkeypatch):
    from implicity_api import setup

    monkeypatch.delenv("COMPOSE_PROJECT_NAME", raising=False)
    monkeypatch.delenv("COMPOSE_FILE", raising=False)
    monkeypatch.delenv("COMPOSE_ENV_FILES", raising=False)
    assert setup.hermes_sign_in_command("openai-codex") == (
        "docker compose exec hermes hermes auth add openai-codex --type oauth"
    )
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "implicity-acceptance-1")
    monkeypatch.setenv("COMPOSE_FILE", "/tmp/implicity review/compose.yaml")
    monkeypatch.setenv("COMPOSE_ENV_FILES", "/tmp/implicity review/.env")
    argv = shlex.split(setup.hermes_sign_in_command("openai-codex"))
    assert argv[:4] == ["docker", "compose", "-p", "implicity-acceptance-1"]
    assert argv[argv.index("-f") + 1] == "/tmp/implicity review/compose.yaml"
    assert argv[argv.index("--env-file") + 1] == "/tmp/implicity review/.env"
    assert argv[-8:] == "exec hermes hermes auth add openai-codex --type oauth".split()


DOTENV = """# comment
export COMPOSE_PROJECT_NAME="implicity-acceptance-7"
WEB_PORT=15373   # the app
POSTHOG_PROJECT_ID: 7
HERMES_PORT='18642'
BASE=http://127.0.0.1
URL=${BASE}:${WEB_PORT}
"""


def test_the_runner_reads_a_dotenv_as_setup_does_ignoring_the_callers_environment(
    tmp_path, monkeypatch
):
    path = tmp_path / ".env"
    path.write_text(DOTENV)
    monkeypatch.setenv("WEB_PORT", "1")  # exported by the caller: not the file's value
    values = acceptance.read_env(path)
    assert values["COMPOSE_PROJECT_NAME"] == "implicity-acceptance-7"
    assert values["WEB_PORT"] == "15373"  # no quotes, no inline comment
    assert values["POSTHOG_PROJECT_ID"] == "7"  # the colon form
    assert values["HERMES_PORT"] == "18642"
    assert values["URL"] == "http://127.0.0.1:15373"  # interpolation
    assert acceptance.read_env(tmp_path / "missing") == {}


def test_a_quoted_project_name_still_beats_an_exported_one(tmp_path):
    (tmp_path / ".env").write_text(DOTENV)
    exported = {"COMPOSE_PROJECT_NAME": "someone-else"}
    assert acceptance.resolve_project(tmp_path, exported) == "implicity-acceptance-7"


def test_setup_reads_the_same_forms_the_runner_does(tmp_path):
    from implicity_api import setup

    path = tmp_path / ".env"
    path.write_text(DOTENV)
    assert setup.read_env(path) == acceptance.read_env(path)


def test_setup_under_the_runners_environment_prints_a_pinned_sign_in(
    tmp_path,
):
    # The runner gives setup the Stack's environment; a caller's selection must not win.
    stack = retained(tmp_path)
    ambient = {
        "COMPOSE_PROJECT_NAME": "someone-else",
        "COMPOSE_FILE": "/other/compose.yaml",
        "PATH": os.environ["PATH"],
    }
    env = {**ambient, **stack.env, "PYTHONPATH": str(SCRIPT.parents[1] / "api/src")}
    out = subprocess.run(
        [
            sys.executable,
            "-c",
            "from implicity_api import setup;"
            "print(setup.hermes_sign_in_command('openai-codex'))",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    argv = shlex.split(out)
    assert argv[argv.index("-p") + 1] == stack.project
    assert argv[argv.index("-f") + 1] == str(stack.directory / "compose.yaml")
    assert argv[argv.index("--env-file") + 1] == str(stack.directory / ".env")
    assert "someone-else" not in out and "/other/" not in out


def test_a_shell_variable_a_dotenv_interpolates_still_resolves(tmp_path, monkeypatch):
    # Compose fills `${SOME_SHELL_VAR}` in .env from the shell; so must the runner. It
    # still ignores an exported WEB_PORT or COMPOSE_PROJECT_NAME.
    (tmp_path / ".env.example").write_text("WEB_PORT=\n")
    (tmp_path / ".env").write_text(
        "COMPOSE_PROJECT_NAME=implicity-acceptance-2\nWEB_PORT=${SOME_SHELL_VAR}\n"
    )
    monkeypatch.setenv("SOME_SHELL_VAR", "15373")
    monkeypatch.setenv("WEB_PORT", "1")
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "someone-else")
    values = acceptance.read_env(tmp_path / ".env")
    assert values["WEB_PORT"] == "15373"
    assert acceptance.resolve_project(tmp_path, os.environ) == "implicity-acceptance-2"


PORT_FIXTURE = """
name: fixture
services:
  sleeper:
    image: postgres:15.12-alpine
    command: ["sleep", "300"]
    ports: ["127.0.0.1:${WEB_PORT}:80"]
"""


@pytest.mark.skipif(not docker_available(), reason="needs Docker")
def test_the_port_acceptance_resolves_is_the_port_docker_published(
    tmp_path, monkeypatch
):
    project = f"acc-test-port-{uuid.uuid4().hex[:6]}"
    (tmp_path / "compose.yaml").write_text(PORT_FIXTURE)
    (tmp_path / ".env.example").write_text("WEB_PORT=\n")
    (tmp_path / ".env").write_text(
        f"COMPOSE_PROJECT_NAME={project}\nWEB_PORT=${{SOME_SHELL_VAR}}\n"
    )
    chosen = str(acceptance.free_ports(1)[0])
    monkeypatch.setenv("SOME_SHELL_VAR", chosen)
    stack = acceptance.Stack(tmp_path, project)
    try:
        stack.compose("up", "-d", "--no-build", "--pull", "never")
        published = stack.compose(
            "port", "sleeper", "80", capture_output=True
        ).stdout.strip()
        values = acceptance.read_env(tmp_path / ".env")
        assert published.rsplit(":", 1)[1] == values["WEB_PORT"] == chosen
    finally:
        stack.compose("down", "--volumes", "--remove-orphans", check=False)


def test_a_project_with_no_containers_is_still_refused_without_an_ownership_record(
    tmp_path, monkeypatch
):
    # A stopped project has no containers to carry a label, but its volumes remain.
    stack = retained(tmp_path, record=False)
    calls = []
    monkeypatch.setattr(stack, "owned", lambda: (True, ""))  # nothing to contradict it
    monkeypatch.setattr(stack, "compose", lambda *a, **k: calls.append(a))
    outcome = stack.teardown()
    assert outcome.refused and not calls
    assert "ownership record" in outcome.why


def test_an_ownership_record_for_another_project_or_directory_does_not_count(tmp_path):
    stack = retained(tmp_path)
    assert stack.may_act() == (True, "")
    other = acceptance.Stack(stack.directory, "some-other-project")
    assert not other.may_act()[0]  # the record names a different project
    record = json.loads((stack.directory / ".acceptance-owner").read_text())
    record["directory"] = "/somewhere/else"
    (stack.directory / ".acceptance-owner").write_text(json.dumps(record))
    assert not stack.may_act()[0]


@pytest.mark.skipif(not docker_available(), reason="needs Docker")
def test_a_stopped_foreign_project_with_volumes_is_refused_and_its_data_survives(
    tmp_path, monkeypatch
):
    foreign, mine = (f"acc-test-{n}-{uuid.uuid4().hex[:6]}" for n in "fm")
    a, b, c = tmp_path / "a", tmp_path / "b", tmp_path / "c"
    for d in (a, b, c):
        d.mkdir()
    try:
        compose_project(a, foreign, "up", "-d")
        compose_project(a, foreign, "stop")  # a stop: containers go, volumes stay
        assert listed(foreign)[1]
        # The review directory's .env names that project, but it never made it.
        for name in ("compose.yaml", ".env.example"):
            (b / name).write_text(FIXTURE if name == "compose.yaml" else "")
        (b / ".env").write_text(f"COMPOSE_PROJECT_NAME={foreign}\n")
        attempted = []
        real = acceptance.Stack.compose
        monkeypatch.setattr(
            acceptance.Stack,
            "compose",
            lambda self, *args, **kw: attempted.append(args) or real(self, *args, **kw),
        )
        code, text = acceptance.teardown_here(b, {})
        assert code == 1 and "ownership record" in text
        assert not any("down" in call or "rm" in call for call in attempted)
        assert listed(foreign)[1]  # the volume survived
        assert "docker compose" not in text and "--volumes" not in text
        # The owner records its project, then creates it: stop, then the checked
        # removal takes everything, volumes and network included.
        project_dir(c, mine)
        owner = acceptance.Stack(c, mine)
        owner.record_owner()
        owner.compose("up", "-d", "--no-build", "--pull", "never")
        owner.compose("stop")
        assert listed(mine)[1]
        code, text = acceptance.teardown_here(c, {})
        assert code == 0, text
        assert listed(mine) == ([], [])
        assert listed(foreign)[1]  # and the foreign volume is still there
    finally:
        for project, directory in ((foreign, a), (foreign, b), (mine, c)):
            compose_file = str(directory / "compose.yaml")
            subprocess.run(
                ["docker", "compose", "-p", project, "-f", compose_file]
                + ["down", "--volumes", "--remove-orphans"],
                capture_output=True,
                cwd=directory,
            )


def test_after_a_late_refusal_the_whole_console_has_no_command_for_that_project(
    tmp_path, monkeypatch, capsys
):
    stack = retained(tmp_path)
    results = {
        "1 one command brings it up": ("PASS", "ok"),
        "2 chat through Hermes": ("NEEDS A PERSON", stack.sign_in_message()),
    }
    assert stack.resume_command() in results["2 chat through Hermes"][1]
    # Ownership is refused only now, after the checks ran.
    monkeypatch.setattr(
        stack, "may_act", lambda: (False, "container c1 was started in '/x'")
    )
    results = acceptance.close_out(stack, stack.directory, results, keep=True)
    acceptance.report(results)
    printed = capsys.readouterr().out
    for command in (
        "docker compose",
        "make acceptance-stack",
        "make acceptance-down",
        "--volumes",
    ):
        assert command not in printed, command
    assert "c1" in printed and stack.directory.exists()


def project_dir(directory, name):
    directory.mkdir(exist_ok=True)
    for file, text in (
        ("compose.yaml", FIXTURE),
        (".env.example", ""),
        (".env", f"COMPOSE_PROJECT_NAME={name}\n"),
    ):
        (directory / file).write_text(text)


def run_project(directory, name, *args):
    subprocess.run(
        ["docker", "compose", "-p", name, "-f", str(directory / "compose.yaml"), *args],
        cwd=directory, check=True, capture_output=True, text=True,
    )  # fmt: skip


def spy(monkeypatch):
    """Record every Compose command the runner attempts, still running it."""
    attempted = []
    real = acceptance.Stack.compose
    monkeypatch.setattr(
        acceptance.Stack,
        "compose",
        lambda self, *args, **kw: attempted.append(args) or real(self, *args, **kw),
    )
    return attempted


def removal_attempted(attempted):
    return any("down" in call or "rm" in call for call in attempted)


def tear_down(name, *directories):
    for directory in directories:
        if directory.exists():
            subprocess.run(
                ["docker", "compose", "-p", name, "-f", str(directory / "compose.yaml")]
                + ["down", "--volumes", "--remove-orphans"],
                capture_output=True,
                cwd=directory,
            )


def owner_stack(directory, name):
    """A stack made the way a fresh run makes one: recorded first, then created."""
    project_dir(directory, name)
    owner = acceptance.Stack(directory, name)
    owner.record_owner()
    owner.compose("up", "-d", "--no-build", "--pull", "never")
    return owner


@pytest.mark.skipif(not docker_available(), reason="needs Docker")
def test_a_replacement_stack_with_the_same_name_is_never_this_runs_to_remove(
    tmp_path, monkeypatch
):
    name = f"acc-test-stale-{uuid.uuid4().hex[:6]}"
    a, b = tmp_path / "a", tmp_path / "b"
    try:
        owner_stack(a, name)
        saved = (a / ".acceptance-owner").read_text()
        code, text = acceptance.teardown_here(a, {})
        assert code == 0 and listed(name) == ([], []), text
        assert not (
            a / ".acceptance-owner"
        ).exists()  # a used record authorises nothing
        # Someone else reuses the name in another directory, and stops it.
        project_dir(b, name)
        run_project(b, name, "up", "-d")
        run_project(b, name, "stop")
        replacement = listed(name)
        assert replacement[1]
        attempted = spy(monkeypatch)
        # With the record gone, the old directory is refused.
        assert acceptance.teardown_here(a, {})[0] == 1
        # A failed cleanup is simulated by restoring the record. It carries the token,
        # and the replacement's volume and network do not.
        (a / ".acceptance-owner").write_text(saved)
        code, text = acceptance.teardown_here(a, {})
        assert code == 1 and "not made by this run" in text, text
        # Closeout used to adopt whatever shared the name, then offer to remove it.
        stack = acceptance.Stack(a, name)
        results = {"2 chat through Hermes": ("NEEDS A PERSON", "sign in")}
        acceptance.close_out(stack, a, results, keep=True)
        code, text = acceptance.teardown_here(a, {})
        assert code == 1  # still refused: closeout recorded nothing
        assert not removal_attempted(attempted)
        assert listed(name) == replacement  # the replacement's resources survived
    finally:
        tear_down(name, a, b)


@pytest.mark.skipif(not docker_available(), reason="needs Docker")
def test_a_volume_recreated_in_the_same_second_is_still_not_this_runs(
    tmp_path, monkeypatch
):
    # A name and a one-second creation time would collide here; a label cannot.
    name = f"acc-test-same-{uuid.uuid4().hex[:6]}"
    a = tmp_path / "a"
    try:
        owner = owner_stack(a, name)
        volume = f"{name}_data"
        owner.compose("stop")
        owner.compose("rm", "-f")
        subprocess.run(
            ["docker", "volume", "rm", volume], check=True, capture_output=True
        )
        subprocess.run(  # the same name, made at once, by someone else: no run token
            ["docker", "volume", "create", volume]
            + ["--label", f"com.docker.compose.project={name}"],
            check=True, capture_output=True,
        )  # fmt: skip
        attempted = spy(monkeypatch)
        code, text = acceptance.teardown_here(a, {})
        assert code == 1 and volume in text, text
        assert not removal_attempted(attempted)
        assert (
            volume
            in subprocess.run(
                ["docker", "volume", "ls", "-q"], capture_output=True, text=True
            ).stdout
        )
    finally:
        tear_down(name, a)
        subprocess.run(["docker", "volume", "rm", f"{name}_data"], capture_output=True)


@pytest.mark.skipif(not docker_available(), reason="needs Docker")
def test_the_names_teardown_could_remove_follow_the_compose_configuration(tmp_path):
    directory = tmp_path / "a"
    project_dir(directory, "acc-test-names")
    (directory / "compose.yaml").write_text(
        """
name: names
services:
  main:
    image: postgres:15.12-alpine
    volumes: [plain:/a, renamed:/b, outside:/c]
  optional:
    image: postgres:15.12-alpine
    profiles: [extra]
    volumes: [only-with-profile:/d]
volumes:
  plain: {}
  renamed: {name: chosen-name}
  outside: {external: true}
  only-with-profile: {}
"""
    )
    stack = acceptance.Stack(directory, "acc-test-names")
    declared = stack._declared()
    assert declared["volume"] == {
        "acc-test-names_plain",
        "chosen-name",
        "acc-test-names_only-with-profile",
    }  # the external volume is never removed by `down`
    assert "acc-test-names_default" in declared["network"]


@pytest.mark.skipif(not docker_available(), reason="needs Docker")
def test_a_same_name_volume_with_no_labels_at_all_is_refused_and_survives(
    tmp_path, monkeypatch
):
    # `down --volumes` removes volumes by the names in the Compose file, so the check
    # has to cover those names, not only the volumes with the project label.
    name = f"acc-test-bare-{uuid.uuid4().hex[:6]}"
    a = tmp_path / "a"
    try:
        owner = owner_stack(a, name)
        volume = f"{name}_data"
        saved = (a / ".acceptance-owner").read_text()
        owner.compose("down", "--volumes", "--remove-orphans")
        subprocess.run(  # an independent local volume: no labels at all
            ["docker", "volume", "create", volume], check=True, capture_output=True
        )
        (a / ".acceptance-owner").write_text(saved)
        attempted = spy(monkeypatch)
        code, text = acceptance.teardown_here(a, {})
        assert code == 1 and volume in text, text
        assert not removal_attempted(attempted)
        assert (
            volume
            in subprocess.run(
                ["docker", "volume", "ls", "-q"], capture_output=True, text=True
            ).stdout
        )
    finally:
        tear_down(name, a)
        subprocess.run(["docker", "volume", "rm", f"{name}_data"], capture_output=True)


@pytest.mark.skipif(not docker_available(), reason="needs Docker")
def test_a_same_name_network_with_no_labels_at_all_is_refused_and_survives(
    tmp_path, monkeypatch
):
    # `network ls -q` gives ids, the configuration gives names: they must be matched.
    name = f"acc-test-net-{uuid.uuid4().hex[:6]}"
    a = tmp_path / "a"
    network = f"{name}_default"
    try:
        owner = owner_stack(a, name)
        saved = (a / ".acceptance-owner").read_text()
        owner.compose("down", "--volumes", "--remove-orphans")
        subprocess.run(  # an independent network: no labels at all
            ["docker", "network", "create", network], check=True, capture_output=True
        )
        (a / ".acceptance-owner").write_text(saved)
        attempted = spy(monkeypatch)
        code, text = acceptance.teardown_here(a, {})
        assert code == 1 and network in text, text
        assert not removal_attempted(attempted)
        assert (
            network
            in subprocess.run(
                ["docker", "network", "ls", "--format", "{{.Name}}"],
                capture_output=True, text=True,
            ).stdout.split()
        )  # fmt: skip
    finally:
        tear_down(name, a)
        subprocess.run(["docker", "network", "rm", network], capture_output=True)


@pytest.mark.skipif(not docker_available(), reason="needs Docker")
def test_the_runs_own_volumes_and_network_carry_its_token_and_nothing_else_does(
    tmp_path,
):
    name = f"acc-test-label-{uuid.uuid4().hex[:6]}"
    a = tmp_path / "a"
    try:
        owner_stack(a, name)
        token = json.loads((a / ".acceptance-owner").read_text())["token"]
        label = '{{index .Labels "implicity.acceptance.run"}}'
        project = f"label=com.docker.compose.project={name}"
        for kind in ("volume", "network"):
            names = subprocess.run(
                ["docker", kind, "ls", "-q", "--filter", project],
                capture_output=True, text=True, check=True,
            ).stdout.split()  # fmt: skip
            assert names
            for item in names:
                out = subprocess.run(
                    ["docker", kind, "inspect", item, "--format", label],
                    capture_output=True, text=True, check=True,
                ).stdout.strip()  # fmt: skip
                assert out == token
    finally:
        tear_down(name, a)


@pytest.mark.skipif(not docker_available(), reason="needs Docker")
def test_a_failed_cleanup_keeps_the_proof_so_the_owner_can_retry(tmp_path, monkeypatch):
    name = f"acc-test-retry-{uuid.uuid4().hex[:6]}"
    a = tmp_path / "a"
    try:
        owner_stack(a, name)
        real = acceptance.Stack.compose

        def failing(self, *args, **kw):
            if args[:1] == ("down",):
                return subprocess.CompletedProcess(args, 1, "", "")
            return real(self, *args, **kw)

        monkeypatch.setattr(acceptance.Stack, "compose", failing)
        code, _ = acceptance.teardown_here(a, {})
        assert code == 1 and (a / ".acceptance-owner").exists()
        monkeypatch.setattr(acceptance.Stack, "compose", real)
        code, text = acceptance.teardown_here(a, {})
        assert code == 0 and listed(name) == ([], []), text
    finally:
        tear_down(name, a)


def nested_setup_output(stack):
    """What setup prints when it stops for the sign-in, run as acceptance runs it."""
    program = (
        "from implicity_api import setup;"
        "setup.print_sign_in_needed(setup.hermes_model()['provider'])"
    )
    env = {**stack.env, "PYTHONPATH": str(SCRIPT.parents[1] / "api/src")}
    return subprocess.run(
        [sys.executable, "-c", program],
        env=env, capture_output=True, text=True, check=True,
    ).stdout  # fmt: skip


COMMANDS = ("docker compose", "hermes auth add", "make acceptance-stack")
COMMANDS += ("make acceptance-down", "--volumes")


def test_nested_setup_run_by_acceptance_prints_no_executable_sign_in(tmp_path):
    stack = retained(tmp_path)
    out = nested_setup_output(stack)
    assert (
        "setup-status: sign-in-needed" in out
    )  # the checkpoint still reaches the runner
    assert not any(command in out for command in COMMANDS), out
    # Run by a person, setup still tells them exactly what to run.
    program = (
        "from implicity_api import setup;setup.print_sign_in_needed('openai-codex')"
    )
    plain = subprocess.run(
        [sys.executable, "-c", program],
        env={"PATH": os.environ["PATH"], "PYTHONPATH": str(API_SRC)},
        capture_output=True, text=True, check=True,
    ).stdout  # fmt: skip
    assert "docker compose exec hermes hermes auth add openai-codex" in plain


def test_after_a_late_refusal_the_nested_setup_lines_are_clean_too(
    tmp_path, monkeypatch, capsys
):
    stack = retained(tmp_path)
    console = nested_setup_output(stack)  # streamed before any ownership decision
    results = {"2 chat through Hermes": ("NEEDS A PERSON", stack.sign_in_message())}
    monkeypatch.setattr(
        stack, "may_remove", lambda: (False, "container c1 is elsewhere")
    )
    results = acceptance.close_out(stack, stack.directory, results, keep=True)
    acceptance.report(results)
    console += capsys.readouterr().out
    assert not any(command in console for command in COMMANDS), console
    assert "c1" in console


def test_the_handoff_and_the_report_share_one_ownership_decision(tmp_path, capsys):
    # The record is gone: the handoff refused it, and the report must agree.
    stack = retained(tmp_path)
    results = {"2 chat through Hermes": ("NEEDS A PERSON", stack.sign_in_message())}
    assert stack.resume_command() in results["2 chat through Hermes"][1]
    (stack.directory / ".acceptance-owner").unlink()
    results = acceptance.close_out(stack, stack.directory, results, keep=True)
    acceptance.report(results)
    printed = capsys.readouterr().out
    assert not any(command in printed for command in COMMANDS), printed
    assert "ownership record" in printed


def test_an_owned_stack_prints_the_pinned_instructions_once(tmp_path, capsys):
    stack = retained(tmp_path)
    results = {"2 chat through Hermes": ("NEEDS A PERSON", stack.sign_in_message())}
    results = acceptance.close_out(stack, stack.directory, results, keep=True)
    acceptance.report(results)
    printed = capsys.readouterr().out
    assert printed.count(stack.resume_command()) == 1
    assert printed.count("auth add") == 1


@pytest.mark.skipif(not docker_available(), reason="needs Docker")
def test_acceptance_routes_to_the_ports_the_running_stack_published_not_a_later_shell(
    tmp_path, monkeypatch
):
    name = f"acc-test-route-{uuid.uuid4().hex[:6]}"
    started, later = (str(p) for p in acceptance.free_ports(2))
    (tmp_path / "compose.yaml").write_text(PORT_FIXTURE)
    (tmp_path / ".env.example").write_text("WEB_PORT=\n")
    (tmp_path / ".env").write_text(
        f"COMPOSE_PROJECT_NAME={name}\nWEB_PORT=${{SOME_SHELL_VAR}}\n"
    )
    monkeypatch.setenv("SOME_SHELL_VAR", started)
    stack = acceptance.Stack(tmp_path, name)
    try:
        stack.compose("up", "-d", "--no-build", "--pull", "never")
        monkeypatch.setenv("SOME_SHELL_VAR", later)  # a later shell, other values
        values = acceptance.read_env(tmp_path / ".env")
        assert values["WEB_PORT"] == later  # what dotenv alone would say now
        wanted = {"WEB_PORT": ("sleeper", 80)}
        resolved = acceptance.resolve_endpoints(stack, values, wanted)
        assert resolved["WEB_PORT"] == started  # the port Docker really bound
        with pytest.raises(RuntimeError, match="publishes no port"):
            acceptance.resolve_endpoints(stack, values, {"WEB_PORT": ("sleeper", 81)})
    finally:
        stack.compose("down", "--volumes", "--remove-orphans", check=False)


def test_the_clone_never_inherits_the_callers_python_environment(tmp_path):
    # An exported PYTHONPATH can put another jsonschema ahead of the clone's own, and
    # setup then fails importing Draft202012Validator. The clone must not see it.
    old = tmp_path / "old"
    old.mkdir()
    (old / "jsonschema.py").write_text(
        "# an old release without Draft202012Validator\n"
    )
    (tmp_path / "stack-parent").mkdir()
    stack = retained(tmp_path / "stack-parent")
    program = "from jsonschema import Draft202012Validator"
    ambient = {"PATH": os.environ["PATH"], "PYTHONPATH": str(old)}
    leaked = subprocess.run(
        [sys.executable, "-c", program], env=ambient, capture_output=True, text=True
    )
    assert leaked.returncode != 0 and "Draft202012Validator" in leaked.stderr
    for name in ("PYTHONPATH", "PYTHONHOME", "UV_PROJECT_ENVIRONMENT", "UV_PYTHON"):
        assert name not in acceptance.clean_environ(
            {**ambient, name: "x"}, stack.directory
        )
    clean = acceptance.clean_environ(ambient, stack.directory)
    ok = subprocess.run(
        [sys.executable, "-c", program], env=clean, capture_output=True, text=True
    )
    assert ok.returncode == 0, ok.stderr


def test_the_fresh_clone_lives_outside_the_cleaned_temporary_directory(
    tmp_path, monkeypatch
):
    # macOS removes files in $TMPDIR last accessed over three days ago, and a clone's
    # package files keep their old cache dates, so a clone there loses most of its .venv
    # and node_modules when the nightly cleanup runs, even in the middle of a run.
    real_home = Path.home()
    temporary = Path(tempfile.gettempdir()).resolve()
    assert temporary not in real_home.resolve().parents
    monkeypatch.delenv("IMPLICITY_ACCEPTANCE_DIR", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    parent = acceptance.clone_parent(os.environ)
    assert parent == tmp_path / "home" / ".cache" / "implicity-acceptance"
    assert parent.is_dir()
    chosen = tmp_path / "elsewhere"
    assert acceptance.clone_parent({"IMPLICITY_ACCEPTANCE_DIR": str(chosen)}) == chosen
    assert chosen.is_dir()


def undeletable_clone(tmp_path):
    """A clone directory with a file nobody can delete: its folder is read-only."""
    clone = tmp_path / "clone"
    (clone / "node_modules").mkdir(parents=True)
    (clone / "node_modules" / "left-behind.txt").write_text("x")
    (clone / "node_modules").chmod(0o500)
    return clone


def test_a_clone_that_cannot_be_deleted_is_not_reported_as_removed(tmp_path):
    stack = (
        retained(tmp_path / "parent") if (tmp_path / "parent").mkdir() is None else 0
    )
    clone = undeletable_clone(tmp_path)
    try:
        outcome = acceptance.finish(stack, clone, acceptance.Outcome("removed"))
        assert outcome != "removed" and not outcome.refused
        assert str(clone) in outcome and "by hand" in outcome
        assert clone.exists()
    finally:
        (clone / "node_modules").chmod(0o700)


def test_closeout_reports_the_leftover_directory_and_the_exit_status_follows(
    tmp_path, monkeypatch, capsys
):
    (tmp_path / "parent").mkdir()
    stack = retained(tmp_path / "parent")
    clone = undeletable_clone(tmp_path)
    monkeypatch.setattr(stack, "may_remove", lambda: (True, ""))
    monkeypatch.setattr(stack, "teardown", lambda: acceptance.Outcome("removed"))
    results = {"1 one command brings it up": ("PASS", "ok")}
    try:
        results = acceptance.close_out(stack, clone, results, keep=False)
        code = acceptance.report(results)
        printed = capsys.readouterr().out
        assert str(clone) in printed and "by hand" in printed
        assert code == 1 and results["cleanup"][0] == "FAIL"
    finally:
        (clone / "node_modules").chmod(0o700)
