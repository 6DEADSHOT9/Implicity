import importlib.util
import json
import os
import subprocess
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from test_event_acceptance import Shell

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "acceptance.py"
spec = importlib.util.spec_from_file_location("acceptance", SCRIPT)
acceptance = importlib.util.module_from_spec(spec)
spec.loader.exec_module(acceptance)

RENDER, CATALOGUE = acceptance.RENDER, acceptance.CATALOGUE


def part(kind, **fields):
    return {"type": kind, **fields}


def good_render_turn(output=None, render=RENDER, catalogue_first=True):
    output = {"id": "spec_1"} if output is None else output
    catalogue = [
        part("tool-input-available", toolCallId="b", toolName=CATALOGUE),
        part("tool-output-available", toolCallId="b", output={"components": []}),
    ]
    call = [
        part("tool-input-available", toolCallId="a", toolName=render),
        part("tool-output-available", toolCallId="a", output=output),
    ]
    steps = catalogue + call if catalogue_first else call + catalogue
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
    assert acceptance.render_result(good_render_turn()) == ("spec_1", "")
    wrapped = {"content": [{"type": "text", "text": '{"id": "spec_1"}'}]}
    assert acceptance.render_result(good_render_turn(wrapped))[0] == "spec_1"
    for output in ({}, "Invalid message spec", {"error": "Invalid message spec"}):
        found, why = acceptance.render_result(good_render_turn(output))
        assert found is None and "no spec id" in why
    found, why = acceptance.render_result(good_render_turn(render="mcp__other__render"))
    assert found is None and "never called" in why
    found, why = acceptance.render_result(good_render_turn(catalogue_first=False))
    assert found is None and "Catalogue did not finish" in why


def stub_web(turns, stored=None, status=200):
    """A web server that answers like the chat API, one prepared stream per turn."""
    seen = []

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
            self.reply({"messages": stored if stored is not None else []})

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


ATTACHED = [{"role": "user"}, {"role": "assistant", "message_spec_id": "spec_1"}]


def test_chat_check_passes_a_completed_turn_and_a_render_stored_on_the_answer():
    status, detail = run_chat([PONG, good_render_turn()], ATTACHED)
    assert status == "PASS", detail
    assert "spec_1" in detail


@pytest.mark.parametrize(
    "output", [{}, "Invalid message spec", {"error": "Invalid message spec"}]
)
def test_chat_check_fails_a_render_with_no_spec_id(output):
    status, detail = run_chat([PONG, good_render_turn(output)], ATTACHED)
    assert status == "FAIL" and "no spec id" in detail


def test_chat_check_fails_a_spec_the_stored_answer_does_not_carry():
    for stored in (
        [{"role": "assistant"}],
        [{"role": "assistant", "message_spec_id": "spec_2"}],
        [{"role": "user", "message_spec_id": "spec_1"}],
        [],
    ):
        status, detail = run_chat([PONG, good_render_turn()], stored)
        assert status == "FAIL" and "stored assistant message" in detail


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
        Path("/stack"), "http://127.0.0.1:1", lambda: ("signed-out", "")
    )
    assert status == "NEEDS A PERSON"
    command = "cd /stack && docker compose exec hermes hermes auth add "
    command += "openai-codex --type oauth"
    assert command in detail and "!" not in detail.replace("make", "")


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


def test_the_runner_never_names_the_event_store():
    # Rule 6: only the event source implementation and the capture wrapper may.
    assert "posthog" not in SCRIPT.read_text().lower()


def test_exit_code_and_env_parsing():
    ok, human, fail = ("PASS", ""), ("NEEDS A PERSON", ""), ("FAIL", "")
    assert acceptance.exit_code({"a": ok}) == 0
    assert acceptance.exit_code({"a": ok, "b": human}) == 3
    assert acceptance.exit_code({"a": fail, "b": human}) == 1
    assert acceptance.parse_env("# n\nA=1\nB = two \nx\n") == {"A": "1", "B": "two"}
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
        stack.compose("up", "-d", "--no-build", "--pull", "never")
        assert listed(own)[0] and listed(unrelated)[0]
        # A nested command, like the compose calls in setup, sees this run's project.
        nested = subprocess.run(
            ["docker", "compose", "ps", "-q"],
            cwd=b, env=stack.env, capture_output=True, text=True, check=True,
        ).stdout.split()  # fmt: skip
        assert sorted(n[:12] for n in nested) == sorted(listed(own)[0])
        before = listed(unrelated)
        assert stack.teardown() == "removed"
        assert listed(own) == ([], [])
        assert listed(unrelated) == before  # untouched: containers and volume both
        # A project name that is somebody else's directory is left in place.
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
    status, detail = acceptance.check_events(stack, VALUES, "http://127.0.0.1:1")
    assert status == ("PASS" if outcome == "passes" else "FAIL"), detail
    assert stack.shell.keys == ["owners-key"]
    assert stack.shell.counter == 1


VALUES = {"POSTHOG_PROJECT_ID": "7", "POSTHOG_PORT": "18999"}


def test_check_1_passes_at_the_repeat_run_that_changes_nothing():
    # Setup is the one command; it passes at the repeat run, healthy and changing nothing.
    stack = SetupStack([KEY, SIGN_IN, SIGN_IN])
    assert acceptance.check_setup(stack, lambda: None)[0] == "PASS"
    assert (
        not stack.runs and not stack.snapshots
    )  # all three runs and both snapshots were used
    # Stopping where it says, twice, is not yet a pass: the repeat run is missing.
    short = SetupStack([KEY, SIGN_IN])
    with pytest.raises(IndexError):
        acceptance.check_setup(short, lambda: None)
