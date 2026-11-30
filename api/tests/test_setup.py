import json
import subprocess
import sys
import threading
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import implicity_api.modules.event_source.posthog as posthog_api
import pytest
from implicity_api import setup
from implicity_api.modules.event_source.posthog import PostHog, register_features


@pytest.fixture(autouse=True)
def hermes_already_configured(request, monkeypatch):
    """Most tests are about other steps; the Hermes step has its own tests below."""
    if "fake_hermes" not in request.fixturenames:
        monkeypatch.setattr(setup, "_configure_hermes", lambda: "openai-codex")


def test_memory_requires_at_least_16_gib():
    assert setup.memory_sufficient(16 * 1024**3)
    assert not setup.memory_sufficient(16 * 1024**3 - 1)


def test_memory_preflight_reports_success_once(monkeypatch, capsys):
    monkeypatch.setattr(setup, "total_memory", lambda: 16 * 1024**3)
    assert setup.memory_check() == 0
    assert capsys.readouterr().out.count("Memory: OK") == 1


def test_compose_export_and_spaced_assignment_are_preserved(tmp_path):
    env = tmp_path / ".env"
    example = tmp_path / ".env.example"
    env.write_text('export VITE_POSTHOG_API_KEY = "keep-me"\n')
    example.write_text("VITE_POSTHOG_API_KEY=\n")
    assert setup.ensure_env(env, example) == {"VITE_POSTHOG_API_KEY": "keep-me"}
    assert env.read_text() == 'export VITE_POSTHOG_API_KEY = "keep-me"\n'


def test_setup_fills_empty_timezone_and_preserves_an_existing_timezone(
    tmp_path, monkeypatch
):
    monkeypatch.delenv("TZ", raising=False)
    env = tmp_path / ".env"
    example = tmp_path / ".env.example"
    example.write_text("TZ=\n")
    values = setup.ensure_env(env, example)
    assert values["TZ"]
    assert ZoneInfo(values["TZ"]).key == values["TZ"]
    env.write_text("TZ=America/Chicago\n")
    assert setup.ensure_env(env, example)["TZ"] == "America/Chicago"


def test_compose_colon_assignments_are_resolved_and_filled_in_place(tmp_path):
    env = tmp_path / ".env"
    example = tmp_path / ".env.example"
    env.write_text("export VITE_POSTHOG_API_KEY : phc_existing\nPOSTHOG_PROJECT_ID: \n")
    example.write_text("VITE_POSTHOG_API_KEY=\nPOSTHOG_PROJECT_ID=\n")
    assert setup.ensure_env(env, example) == {
        "VITE_POSTHOG_API_KEY": "phc_existing",
        "POSTHOG_PROJECT_ID": "",
    }
    setup.set_env_value(env, "POSTHOG_PROJECT_ID", "17")
    assert env.read_text() == (
        "export VITE_POSTHOG_API_KEY : phc_existing\nPOSTHOG_PROJECT_ID=17\n"
    )


def test_compose_colon_assignment_for_populated_key_is_not_duplicated(tmp_path):
    env = tmp_path / ".env"
    example = tmp_path / ".env.example"
    env.write_text("VITE_POSTHOG_API_KEY: phc_existing\n")
    example.write_text("VITE_POSTHOG_API_KEY=\n")
    assert setup.ensure_env(env, example) == {"VITE_POSTHOG_API_KEY": "phc_existing"}
    assert env.read_text() == "VITE_POSTHOG_API_KEY: phc_existing\n"


def test_compose_dotenv_interpolation_quotes_comments_and_shell_precedence(
    tmp_path, monkeypatch
):
    for key in ("PREFIX", "EMPTY", "ALT_EMPTY", "ALT_SET"):
        monkeypatch.delenv(key, raising=False)
    env = tmp_path / ".env"
    env.write_text(
        'PREFIX=phc\nexport QUOTED = "${PREFIX}_value" # note\n'
        "SINGLE='${PREFIX}_literal' # note\nINLINE=phc_key # note\nHASH=phc#fragment\n"
        "EMPTY=\nALT_EMPTY=${EMPTY:+phc_alt}\nALT_SET=${PREFIX:+phc_alt}\n"
    )
    _, values = setup._env_lines(env)
    assert values == {
        "PREFIX": "phc",
        "QUOTED": "phc_value",
        "SINGLE": "${PREFIX}_literal",
        "INLINE": "phc_key",
        "HASH": "phc#fragment",
        "EMPTY": "",
        "ALT_EMPTY": "",
        "ALT_SET": "phc_alt",
    }
    monkeypatch.setenv("QUOTED", "shell-value")
    assert setup._env_lines(env)[1]["QUOTED"] == "shell-value"


def test_populated_shell_slot_is_not_written_to_dotenv(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    example = tmp_path / ".env.example"
    env.write_text("VITE_POSTHOG_API_KEY=\n")
    example.write_text("VITE_POSTHOG_API_KEY=\n")
    monkeypatch.setenv("VITE_POSTHOG_API_KEY", "phc_shell")
    setup.ensure_env(env, example)
    setup.set_env_value(env, "VITE_POSTHOG_API_KEY", "phc_shell")
    assert env.read_text() == "VITE_POSTHOG_API_KEY=\n"


def test_shell_value_without_dotenv_assignment_is_effective(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    example = tmp_path / ".env.example"
    env.write_text("")
    example.write_text("POSTHOG_PERSONAL_API_KEY=\n")
    monkeypatch.setenv("POSTHOG_PERSONAL_API_KEY", "phx_shell")
    assert setup.ensure_env(env, example) == {"POSTHOG_PERSONAL_API_KEY": "phx_shell"}
    assert env.read_text() == ""


def test_missing_and_blank_generated_env_slots_are_filled_without_duplicates(tmp_path):
    env = tmp_path / ".env"
    example = tmp_path / ".env.example"
    env.write_text("POSTHOG_PROJECT_ID=\n")
    example.write_text("POSTHOG_PROJECT_ID=\nPOSTHOG_PERSONAL_API_KEY=\n")
    values = setup.ensure_env(env, example)
    assert values == {"POSTHOG_PROJECT_ID": "", "POSTHOG_PERSONAL_API_KEY": ""}
    assert env.read_text().count("POSTHOG_PROJECT_ID=") == 1
    assert env.read_text().count("POSTHOG_PERSONAL_API_KEY=") == 1


def test_populated_project_values_are_never_replaced(tmp_path):
    env = tmp_path / ".env"
    env.write_text("export POSTHOG_PROJECT_ID = 5\nVITE_POSTHOG_API_KEY=keep\n")
    try:
        setup.set_env_value(env, "POSTHOG_PROJECT_ID", "17")
    except RuntimeError as error:
        assert "does not match" in str(error)
    else:
        raise AssertionError("populated project id was replaced")
    assert (
        env.read_text() == "export POSTHOG_PROJECT_ID = 5\nVITE_POSTHOG_API_KEY=keep\n"
    )


def test_event_source_registers_s3_hogql_shape_and_reconciles_idempotently(tmp_path):
    s3 = json.loads(
        (Path(__file__).parent / "fixtures" / "posthog-s3-setup.json").read_text()
    )
    feature_dir = tmp_path / "features"
    feature_dir.mkdir()
    (feature_dir / "daily.yaml").write_text(
        "id: daily\nhappened: {event: section_expanded}\n"
        "could_have: {event: component_seen}\ngroup_by: [day, kind]\n"
    )

    class Client:
        saved = {}
        writes = []
        created = 0
        definitions = []

        def list_insight_variables(self, project_id):
            return self.definitions

        def create_insight_variable(self, project_id, name, default):
            self.created += 1
            item = {
                "id": f"00000000-0000-0000-0000-{self.created:012d}",
                "name": name,
                "code_name": name.replace(" ", "_"),
                "type": "String",
                "default_value": default,
            }
            self.definitions.append(item)
            return item

        def get_endpoint(self, project_id, name):
            return (
                {
                    "name": name,
                    "query": {
                        **self.saved[name],
                        "explain": None,
                        "variables": {
                            key: {**value, "isNull": None}
                            for key, value in self.saved[name]["variables"].items()
                        },
                    },
                }
                if name in self.saved
                else None
            )

        def create_endpoint(self, project_id, name, body):
            self.writes.append(("POST", project_id, name, body))
            self.saved[name] = body

        def update_endpoint(self, project_id, name, body):
            self.writes.append(("PATCH", project_id, name, body))
            self.saved[name] = body

    client = Client()
    assert s3["create"]["status"] == 201
    assert register_features(client, 17, feature_dir, "Asia/Kolkata") == (2, 0)
    query = client.writes[0][3]
    assert query["kind"] == s3["api_calls"][0]["payload"]["query"]["kind"]
    assert all(
        f"{{variables.{name}}}" in query["query"]
        for name in (
            "daily_start",
            "daily_end",
            "daily_excluded_sessions",
            "daily_zone",
        )
    )
    assert len(query["variables"]) == 4
    assert register_features(client, 17, feature_dir, "Asia/Kolkata") == (0, 2)
    assert len(client.writes) == 2
    binding = next(iter(client.saved["daily"]["variables"].values()))
    binding["value"] = "drifted"
    assert register_features(client, 17, feature_dir, "Asia/Kolkata") == (1, 1)
    assert client.writes[-1][0] == "PATCH"
    assert register_features(client, 17, feature_dir, "Asia/Kolkata") == (0, 2)
    assert len(client.writes) == 3
    assert "toDate(timestamp, {variables.daily_zone})" in query["query"]
    assert any(write[2] == "session_summaries" for write in client.writes)


def test_named_missing_project_reports_available_projects():
    class Client:
        def list_projects(self):
            return [{"id": 1, "name": "Default project"}]

    with pytest.raises(
        RuntimeError, match="PostHog project 'Implicity' was not found"
    ) as error:
        posthog_api.ensure_project(Client(), "Implicity", allow_sole=False)
    assert "Existing projects: Default project" in str(error.value)
    assert "Create it in PostHog" in str(error.value)


def test_loader_rejects_invalid_feature_contract(tmp_path):
    features = tmp_path / "features"
    features.mkdir()
    (features / "bad.yaml").write_text(
        "id: bad\ncould_have: {event: seen}\ngroup_by: [kind]\n"
    )

    class Client:
        def get_endpoint(self, *args):
            raise AssertionError("invalid feature reached the API")

    try:
        register_features(Client(), 1, features)
    except ValueError:
        pass
    else:
        raise AssertionError("engine Feature loader validation was bypassed")


def test_posthog_only_treats_lookup_404_as_absence():
    class Handler(BaseHTTPRequestHandler):
        def reply(self):
            body = b'{"detail":"missing"}'
            self.send_response(404)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            self.reply()

        def do_POST(self):
            self.reply()

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        client = PostHog(f"http://127.0.0.1:{server.server_port}", "secret")
        assert client.get_endpoint(1, "missing") is None
        try:
            client.create_endpoint(
                1, "missing", {"kind": "HogQLQuery", "query": "SELECT 1"}
            )
        except RuntimeError as error:
            assert "HTTP 404" in str(error)
        else:
            raise AssertionError("write 404 was treated as absence")
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def test_unreadable_posthog_error_body_is_handled_by_setup(
    tmp_path, monkeypatch, capsys
):
    class BrokenBody:
        def read(self, *args):
            raise ConnectionResetError("connection closed while reading body")

        def close(self):
            pass

    def failed_request(request, timeout):
        raise urllib.error.HTTPError(
            request.full_url, 500, "server error", {}, BrokenBody()
        )

    monkeypatch.setattr(posthog_api.urllib.request, "urlopen", failed_request)
    monkeypatch.setattr(setup, "ROOT", tmp_path)
    monkeypatch.setattr(setup, "total_memory", lambda: 16 * 1024**3)
    monkeypatch.setattr(setup, "_healthy_stack", lambda: False)
    monkeypatch.setattr(setup, "_container_ids", lambda: ())
    (tmp_path / ".env.example").write_text("POSTHOG_PERSONAL_API_KEY=personal\n")
    (tmp_path / ".env").write_text("POSTHOG_PERSONAL_API_KEY=personal\n")
    monkeypatch.setattr(
        setup,
        "_run",
        lambda args, **kwargs: subprocess.CompletedProcess(args, 0, "", ""),
    )

    assert setup.main() == 1
    error = capsys.readouterr().err
    assert "PostHog API GET /api/projects/ returned HTTP 500" in error
    assert "Traceback" not in error


def test_hermes_requires_positive_status_and_recognizes_logged_out():
    provider = "openai-codex"
    assert setup.hermes_signed_in("openai-codex: authenticated", provider)
    assert not setup.hermes_signed_in(
        "openai-codex: logged out (No Codex credentials stored.)", provider
    )
    assert not setup.hermes_signed_in("", provider)
    assert not setup.hermes_signed_in("other: authenticated", provider)


def test_browser_gate_requires_tty_and_honors_all_ci_values(monkeypatch):
    stdin, stdout, opener = Mock(), Mock(), Mock(return_value=True)
    stdin.isatty.return_value = stdout.isatty.return_value = True
    monkeypatch.setattr(setup.sys, "stdin", stdin)
    monkeypatch.setattr(setup.sys, "stdout", stdout)
    monkeypatch.setattr(posthog_api.webbrowser, "open", opener)
    monkeypatch.delenv("IMPLICITY_SETUP_NO_BROWSER", raising=False)
    for key in ("CI", "BROWSER", "DISPLAY", "WAYLAND_DISPLAY"):
        monkeypatch.delenv(key, raising=False)
    for value in ("true", "YES", "1"):
        monkeypatch.setenv("CI", value)
        assert not posthog_api.open_posthog_if_interactive("http://localhost")
    monkeypatch.delenv("CI")
    assert posthog_api.open_posthog_if_interactive("http://localhost")
    opener.assert_called_once_with("http://localhost")
    stdin.isatty.return_value = False
    assert not posthog_api.open_posthog_if_interactive("http://localhost")


def test_setup_entry_migrates_before_manual_stop_and_prints_exact_instructions(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setattr(setup, "ROOT", tmp_path)
    (tmp_path / ".env.example").write_text(
        "POSTHOG_PERSONAL_API_KEY=\nPOSTHOG_PORT=18000\n"
    )
    monkeypatch.setattr(setup, "total_memory", lambda: 16 * 1024**3)
    monkeypatch.setattr(setup, "_healthy_stack", lambda: False)
    monkeypatch.setattr(setup, "_container_ids", lambda: ())
    calls = []
    monkeypatch.setattr(
        setup,
        "_run",
        lambda args, **kwargs: calls.append(args)
        or subprocess.CompletedProcess(args, 0, "", ""),
    )
    monkeypatch.setenv("IMPLICITY_SETUP_NO_BROWSER", "1")
    monkeypatch.delenv("CI", raising=False)
    assert setup.main() == 2
    out = capsys.readouterr().out
    migration = next(i for i, call in enumerate(calls) if "alembic" in call)
    assert migration < len(calls)
    assert "upgrade" in calls[migration] and "head" in calls[migration]
    assert (
        "create your account and then create a personal API key with "
        "project:read, project:write, endpoint:read, endpoint:write, "
        "insight_variable:read and insight_variable:write scopes." in out
    )
    assert (
        "Save the key as POSTHOG_PERSONAL_API_KEY in .env, then run make setup again."
        in out
    )
    assert out.rstrip().endswith("setup-status: event-store-key-needed")


def test_setup_reports_alembic_diagnostic_and_stops(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(setup, "ROOT", tmp_path)
    (tmp_path / ".env.example").write_text("POSTHOG_PERSONAL_API_KEY=\n")
    monkeypatch.setattr(setup, "total_memory", lambda: 16 * 1024**3)
    monkeypatch.setattr(setup, "_healthy_stack", lambda: False)
    monkeypatch.setattr(setup, "_container_ids", lambda: ())

    def run(args, **kwargs):
        if "alembic" in args:
            raise subprocess.CalledProcessError(
                255, args, stderr="Can't locate revision identified by 'bad_revision'"
            )
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(setup, "_run", run)
    monkeypatch.setenv("IMPLICITY_SETUP_NO_BROWSER", "1")
    assert setup.main() == 255
    captured = capsys.readouterr()
    assert "Can't locate revision identified by 'bad_revision'" in captured.err
    assert "create your account" not in captured.out


def test_compose_web_wait_failure_is_propagated(monkeypatch):
    called = {}

    def failed_compose(args, *, check, **kwargs):
        called["check"] = check
        if check:
            raise subprocess.CalledProcessError(
                1, args, output="", stderr="web is unhealthy"
            )
        return subprocess.CompletedProcess(args, 1, "", "web is unhealthy")

    monkeypatch.setattr(setup.subprocess, "run", failed_compose)
    with pytest.raises(subprocess.CalledProcessError) as error:
        setup._run(
            [
                "docker",
                "compose",
                "--profile",
                "development",
                "up",
                "-d",
                "--no-deps",
                "--wait",
                "web-development",
            ]
        )
    assert called["check"] is True
    assert error.value.stderr == "web is unhealthy"


def test_setup_entry_drives_http_and_docker_boundaries_and_is_idempotent(
    tmp_path, monkeypatch, capsys
):
    state = {
        "requests": [],
        "endpoints": {},
        "responses": [],
        "order": [],
        "fail_writes": False,
        "fail_patch": False,
        "variables": [],
    }

    class Handler(BaseHTTPRequestHandler):
        def reply(self, status, data):
            state["responses"].append((status, data))
            encoded = json.dumps(data).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def do_GET(self):
            state["order"].append("http")
            state["requests"].append(("GET", self.path, None))
            if self.path == "/api/projects/":
                return self.reply(
                    200,
                    {
                        "results": [
                            {
                                "id": 17,
                                "name": "Default project",
                                "api_token": "phc_project",
                            }
                        ],
                        "next": None,
                    },
                )
            if self.path.endswith("/insight_variables/"):
                return self.reply(200, {"results": state["variables"]})
            name = self.path.rstrip("/").split("/")[-1]
            if name in state["endpoints"]:
                return self.reply(
                    200, {"name": name, "query": state["endpoints"][name]}
                )
            return self.reply(404, {})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            state["order"].append("http")
            state["requests"].append(("POST", self.path, body))
            if state["fail_writes"]:
                return self.reply(500, {"detail": "write failed"})
            if self.path.endswith("/insight_variables/"):
                item = {
                    "id": f"00000000-0000-0000-0000-{len(state['variables']) + 1:012d}",
                    "name": body["name"],
                    "code_name": body["name"].replace(" ", "_"),
                    "type": body["type"],
                    "default_value": body["default_value"],
                }
                state["variables"].append(item)
                return self.reply(201, item)
            state["endpoints"][body["name"]] = body["query"]
            return self.reply(201, {"name": body["name"], "query": body["query"]})

        def do_PATCH(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            state["order"].append("http")
            state["requests"].append(("PATCH", self.path, body))
            name = self.path.rstrip("/").split("/")[-1]
            if state["fail_patch"]:
                return self.reply(404, {"detail": "missing"})
            state["endpoints"][name] = body["query"]
            return self.reply(200, {"name": name, "query": body["query"]})

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        monkeypatch.setattr(setup, "ROOT", tmp_path)
        (tmp_path / ".env.example").write_text(
            "HERMES_API_KEY=populated-secret\nPOSTHOG_PERSONAL_API_KEY=personal\nPOSTHOG_PROJECT_ID=\nVITE_POSTHOG_API_KEY=\nPOSTHOG_PORT="
            + str(server.server_port)
            + "\nTZ=\n"
        )
        env = tmp_path / ".env"
        env.write_text(
            "HERMES_API_KEY=populated-secret\nPOSTHOG_PERSONAL_API_KEY=personal\nPOSTHOG_PORT="
            + str(server.server_port)
            + "\nTZ=\n"
        )
        features = tmp_path / "contracts" / "features"
        features.mkdir(parents=True)
        (features / "daily.yaml").write_text(
            "id: daily\nhappened: {event: expanded}\n"
            "could_have: {event: seen}\ngroup_by: [day, kind]\n"
        )
        monkeypatch.setattr(setup, "total_memory", lambda: 16 * 1024**3)
        docker_calls = []
        service_ids = ["api-id", "web-id"]
        up_calls = 0

        def docker(args, **kwargs):
            nonlocal up_calls
            docker_calls.append(list(args))
            output = ""
            if args == ["make", "up-development"]:
                assert kwargs["env"]["TZ"] == "Asia/Kolkata"
                up_calls += 1
                if up_calls == 2:
                    service_ids[:] = ["rotated-api", "rotated-web"]
            elif args[:3] == ["docker", "compose", "--profile"] and "config" in args:
                output = json.dumps(
                    {"services": {"api-development": {}, "web-development": {}}}
                )
            elif "ps" in args and "--format" in args:
                output = "\n".join(
                    json.dumps({"State": "running", "Health": "healthy"})
                    for _ in service_ids
                )
            elif "ps" in args and "-q" in args:
                output = "\n".join(service_ids)
            elif "--force-recreate" in args:
                service_ids[:] = ["rotated-api", "rotated-web"]
            if "alembic" in args:
                state["order"].append("migration")
            if "auth" in args:
                state["order"].append("auth")
                output = auth["output"]
            return subprocess.CompletedProcess(args, 0, output, "")

        auth = {"output": "openai-codex: authenticated"}
        monkeypatch.setattr(setup.subprocess, "run", docker)
        monkeypatch.setenv("IMPLICITY_SETUP_NO_BROWSER", "1")
        monkeypatch.delenv("CI", raising=False)
        monkeypatch.setenv("TZ", "Asia/Kolkata")
        assert setup.main() == 0
        first_output = capsys.readouterr().out
        assert "Compose: already healthy (no changes)" in first_output
        first_http = state["order"].index("http")
        assert (
            state["order"].index("migration")
            < first_http
            < state["order"].index("auth")
        )
        first_env = env.read_bytes()
        first_ids = setup._container_ids()
        assert first_ids == ("api-id", "web-id")
        assert docker_calls.count(["make", "up-development"]) == 1
        assert "populated-secret" in env.read_text()
        assert first_env.count(b"POSTHOG_PROJECT_ID=") == 1
        assert any("upgrade" in call and "head" in call for call in docker_calls)
        assert any(
            "--wait" in call and "web-development" in call for call in docker_calls
        )
        payload = next(
            body["query"]
            for method, path, body in state["requests"]
            if method == "POST" and path.endswith("/endpoints/")
        )
        assert len(payload["variables"]) == 4
        assert {item["value"] for item in payload["variables"].values()} == {
            "2000-01-01",
            "2100-01-01",
            "",
            "Asia/Kolkata",
        }
        assert any(
            method == "POST"
            and path.endswith("/endpoints/")
            and body["query"]["kind"] == "HogQLQuery"
            for method, path, body in state["requests"]
        )
        create_response = next(
            body
            for method, path, body in state["requests"]
            if method == "POST" and path.endswith("/endpoints/")
        )
        assert set(create_response) == {"name", "query"}
        assert setup.main() == 0
        changed_ids_output = capsys.readouterr().out
        assert "Compose: started or updated; healthy" in changed_ids_output
        assert "Compose: already healthy (no changes)" not in changed_ids_output
        assert env.read_bytes() == first_env
        assert setup._container_ids() == ("rotated-api", "rotated-web")
        assert not any("--force-recreate" in call for call in docker_calls)
        assert docker_calls.count(["make", "up-development"]) == 2
        assert not any(
            method == "POST" and path == "/api/projects/"
            for method, path, _ in state["requests"]
        )
        assert (
            sum(
                method == "POST" and path.endswith("/endpoints/")
                for method, path, _ in state["requests"]
            )
            == 2
        )
        assert (
            sum(
                method == "POST" and path.endswith("/insight_variables/")
                for method, path, _ in state["requests"]
            )
            == 8
        )
        assert setup.main() == 0
        unchanged_output = capsys.readouterr().out
        assert "Compose: already healthy (no changes)" in unchanged_output
        assert unchanged_output.rstrip().endswith("setup-status: complete")
        auth["output"] = "openai-codex: logged out (No Codex credentials stored.)"
        assert setup.main() == 2
        logged_out = capsys.readouterr().out
        assert "hermes auth add openai-codex" in logged_out
        assert "No Codex credentials stored" not in logged_out
        assert logged_out.rstrip().endswith("setup-status: sign-in-needed")
        auth["output"] = "unrecognized status: SECRET_MUST_NOT_LEAK"
        assert setup.main() == 1
        unknown_status = capsys.readouterr()
        assert "sign-in check failed" in unknown_status.err
        assert "SECRET_MUST_NOT_LEAK" not in unknown_status.out + unknown_status.err
        auth["output"] = "openai-codex: authenticated"
        original_env = env.read_text()
        for key, wrong in (
            ("POSTHOG_PROJECT_ID", "5"),
            ("VITE_POSTHOG_API_KEY", "phc_wrong"),
        ):
            current = env.read_text()
            before = current.replace(
                next(
                    line for line in current.splitlines() if line.startswith(f"{key}=")
                ),
                f"{key}={wrong}",
            )
            env.write_text(before + "\n")
            assert setup.main() == 1
            assert env.read_text() == before + "\n"
            assert f"{key} in .env does not match" in capsys.readouterr().err
            env.write_text(current)
        assert env.read_text() == original_env
        state["endpoints"]["daily"] = {"kind": "HogQLQuery", "query": "SELECT 1"}
        state["fail_patch"] = True
        auth["output"] = "openai-codex: authenticated"
        assert setup.main() == 1
        failed = capsys.readouterr()
        assert "Feature queries:" not in failed.out
        assert "HTTP 404" in failed.err
        assert any(method == "PATCH" for method, _, _ in state["requests"])
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def test_setup_persists_timezone_from_shell(tmp_path, monkeypatch):
    env, example = tmp_path / ".env", tmp_path / ".env.example"
    env.write_text("TZ=\n")
    example.write_text("TZ=\n")
    monkeypatch.setenv("TZ", "America/Chicago")
    assert setup.ensure_env(env, example)["TZ"] == "America/Chicago"
    assert env.read_text() == "TZ=America/Chicago\n"
    monkeypatch.delenv("TZ")
    assert setup.ensure_env(env, example)["TZ"] == "America/Chicago"


def test_setup_rejects_timezone_abbreviation(tmp_path, monkeypatch):
    env, example = tmp_path / ".env", tmp_path / ".env.example"
    env.write_text("TZ=\n")
    example.write_text("TZ=\n")
    monkeypatch.setenv("TZ", "IST")
    zone = "Asia/Kolkata"
    zone_file = next(
        Path(root) / zone for root in setup.TZPATH if (Path(root) / zone).is_file()
    )
    localtime = tmp_path / "localtime"
    localtime.write_bytes(zone_file.read_bytes())
    monkeypatch.setattr(setup, "LOCALTIME", localtime, raising=False)
    monkeypatch.setattr(setup, "TIMEZONE_FILE", tmp_path / "missing", raising=False)
    monkeypatch.setattr(setup, "available_timezones", lambda: {zone}, raising=False)
    assert setup.ensure_env(env, example)["TZ"] == zone
    assert env.read_text() == f"TZ={zone}\n"


def test_provider_setup_lives_in_event_source():
    source = Path(setup.__file__).read_text().lower()
    assert "posthog" not in source


def test_setup_generates_a_passcode_and_keeps_an_existing_one(tmp_path, monkeypatch):
    for name in ("PASSCODE", "PROXY_SECRET"):
        monkeypatch.delenv(f"IMPLICITY_{name}", raising=False)
    example = Path(__file__).parents[2] / ".env.example"
    env = tmp_path / ".env"
    values = setup.ensure_env(env, example)
    first = values["IMPLICITY_PASSCODE"]
    assert len(first) >= 32 and not first.startswith("replace-with-")
    # The proxy's secret is its own, never the passcode.
    assert len(values["IMPLICITY_PROXY_SECRET"]) >= 32
    assert values["IMPLICITY_PROXY_SECRET"] != first
    assert "IMPLICITY_HOST_GATE_SECRET" not in values
    assert setup.ensure_env(env, example)["IMPLICITY_PASSCODE"] == first


def test_memory_preflight_runs_before_the_workspace_is_installed():
    # A fresh clone has installed nothing, so the check must import no package.
    root = Path(__file__).resolve().parents[2]
    program = (
        "import runpy, sys;"
        "sys.modules['implicity_contracts'] = None;"
        "sys.modules['implicity_engine'] = None;"
        "sys.modules['sqlalchemy'] = None;"
        "import implicity_api.machine as machine;"
        "machine.total_memory = lambda: 16 * 1024**3;"
        "sys.argv = ['setup.py', '--check-memory'];"
        "runpy.run_path('scripts/setup.py', run_name='__main__')"
    )
    result = subprocess.run(
        [sys.executable, "-c", program],
        cwd=root,
        capture_output=True,
        text=True,
        env={
            "PYTHONPATH": str(root / "api" / "src"),
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        },
    )
    assert "Error" not in result.stderr
    assert result.returncode == 0
    assert "Memory: OK" in result.stdout


class FakeHermes:
    """The Hermes CLI and the Compose commands setup runs, as a state machine."""

    URL = "http://api-development:8000/mcp"

    def __init__(self):
        self.config = {
            "model": {
                "default": "anthropic/claude-opus-4.6",
                "provider": "auto",
                "base_url": "https://openrouter.ai/api/v1",
            },
            "mcp_servers": {"other": {"url": "http://elsewhere/mcp", "enabled": True}},
        }
        self.loaded = json.dumps(self.config)  # what the running gateway read
        self.tools = ["catalogue", "render"]
        self.restarts = 0
        self.fail_restart = False
        self.listing_tools = "all"
        self.describe = "Validate and save one message spec"

    def _get(self, key):
        node = self.config
        for part in key.split("."):
            if not isinstance(node, dict) or part not in node:
                return None
            node = node[part]
        return node

    def __call__(self, args, **kwargs):
        args = list(args)
        out = ""
        if args[-2:] == ["restart", "hermes"]:
            if self.fail_restart:
                raise subprocess.CalledProcessError(1, args)
            self.restarts += 1
            self.loaded = json.dumps(self.config)
        elif "sh" in args:
            return subprocess.CompletedProcess(
                args, 0 if self.loaded != json.dumps(self.config) else 1, "", ""
            )
        elif "exec" in args and args[args.index("exec") + 3] == "hermes":
            out = self._hermes(args[args.index("exec") + 4 :], args)
        return subprocess.CompletedProcess(args, 0, out, "")

    def _hermes(self, command, args):
        if command[:2] == ["config", "get"]:
            value = self._get(command[2])
            if value is None:
                raise subprocess.CalledProcessError(1, args)
            return json.dumps(value)
        if command[:2] in (["config", "set"], ["config", "unset"]):
            *parents, leaf = command[2].split(".")
            node = self.config
            for part in parents:
                node = node.setdefault(part, {})
            if command[1] == "unset":
                if leaf not in node:
                    raise subprocess.CalledProcessError(1, args)
                node.pop(leaf)
            else:
                node[leaf] = {"true": True}.get(command[3], command[3])
                if command[2] == "model.provider":
                    node.pop("base_url", None)  # as the real CLI does
            return ""
        if command[:2] == ["mcp", "list"]:
            entry = self._get("mcp_servers.implicity")
            if not entry:
                return "  No MCP servers configured.\n"
            state = "enabled" if entry.get("enabled") else "disabled"
            return (
                "  other   http://elsewhere/mcp   all   ✓ enabled\n"
                f"  implicity   http://api-development:80...   {self.listing_tools}"
                f"   ✓ {state}\n"
            )
        if command[:2] == ["mcp", "test"]:
            entry = self._get("mcp_servers.implicity") or {}
            if entry.get("url") != self.URL:
                raise subprocess.CalledProcessError(1, args)
            lines = "".join(f"    {t:<30} {self.describe}\n" for t in self.tools)
            found = f"  ✓ Tools discovered: {len(self.tools)}"
            return f"  ✓ Connected (7ms)\n{found}\n\n{lines}"
        raise AssertionError(command)


@pytest.fixture
def fake_hermes(monkeypatch):
    fake = FakeHermes()
    monkeypatch.setattr(setup.subprocess, "run", fake)
    monkeypatch.setattr(setup, "ROOT", Path(__file__).resolve().parents[2])
    return fake


def test_a_fresh_hermes_is_set_to_the_configured_provider_and_tool_server(
    fake_hermes, capsys
):
    assert setup._configure_hermes() == "openai-codex"
    model = fake_hermes.config["model"]
    assert model == {"provider": "openai-codex"}
    assert fake_hermes.config["mcp_servers"]["implicity"] == {
        "url": FakeHermes.URL,
        "enabled": True,
    }
    assert "other" in fake_hermes.config["mcp_servers"]
    assert fake_hermes.restarts == 1
    assert "catalogue and render discovered" in capsys.readouterr().out


def test_a_second_setup_changes_and_restarts_nothing(fake_hermes):
    setup._configure_hermes()
    before = json.dumps(fake_hermes.config)
    setup._configure_hermes()
    assert json.dumps(fake_hermes.config) == before and fake_hermes.restarts == 1


def test_a_disabled_or_wrong_entry_is_corrected_and_loaded(fake_hermes):
    fake_hermes.config["mcp_servers"]["implicity"] = {
        "url": "http://api-development:8000/wrong",
        "enabled": False,
    }
    setup._configure_hermes()
    entry = fake_hermes.config["mcp_servers"]["implicity"]
    assert entry == {"url": FakeHermes.URL, "enabled": True}
    assert fake_hermes.restarts == 1


def test_an_interrupted_setup_still_loads_what_it_saved(fake_hermes):
    # Everything was saved, then setup stopped before Hermes restarted.
    setup._configure_hermes()
    fake_hermes.config["model"]["provider"] = "openai-codex"
    fake_hermes.loaded = "the gateway still runs the old configuration"
    setup._configure_hermes()
    assert fake_hermes.restarts == 2


def test_a_hermes_that_cannot_restart_stays_red(fake_hermes):
    fake_hermes.fail_restart = True
    with pytest.raises(RuntimeError, match="did not come back healthy"):
        setup._configure_hermes()


def test_a_missing_render_tool_stays_red(fake_hermes):
    fake_hermes.tools = ["catalogue"]
    with pytest.raises(RuntimeError, match="render"):
        setup._configure_hermes()


def test_tools_turned_off_in_hermes_stay_red(fake_hermes):
    fake_hermes.listing_tools = "1 of 2"
    with pytest.raises(RuntimeError, match="some tools off"):
        setup._configure_hermes()


def test_setup_names_the_sign_in_for_the_configured_provider():
    command = setup.hermes_sign_in_command(setup.hermes_model()["provider"])
    assert (
        command
        == "docker compose exec hermes hermes auth add openai-codex --type oauth"
    )


def test_setting_the_provider_clears_the_endpoint_so_unsetting_it_after_is_fine(
    fake_hermes,
):
    # Hermes drops base_url itself when the provider changes.
    assert "base_url" in fake_hermes.config["model"]
    assert setup._configure_hermes() == "openai-codex"
    assert fake_hermes.config["model"] == {"provider": "openai-codex"}


def test_a_tool_named_for_render_cannot_stand_in_for_render(
    fake_hermes,
):
    fake_hermes.tools = ["catalogue", "render_plan"]
    with pytest.raises(RuntimeError, match="render"):
        setup._configure_hermes()


def test_a_description_that_mentions_render_does_not_count_either(fake_hermes):
    fake_hermes.tools = ["catalogue", "plan"]
    fake_hermes.describe = "Render a plan and the catalogue of render targets"
    with pytest.raises(RuntimeError, match="render"):
        setup._configure_hermes()


def test_the_gateway_check_looks_at_the_gateways_own_process_not_pid_1():
    command = " ".join(setup._gateway_stale_command())
    assert "writer_pid" in command and '-nt "/proc/$pid"' in command
    assert "/proc/1 " not in command and "Authorization" in command
    assert "ACCESS" not in command  # no credential value is written into the command
