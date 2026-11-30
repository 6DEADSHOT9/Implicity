import json
import os
import re
import secrets
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path
from zoneinfo import TZPATH, ZoneInfo, ZoneInfoNotFoundError, available_timezones

from implicity_api.machine import TOO_SMALL, memory_sufficient, total_memory
from implicity_api.machine import memory_check as check_memory
from implicity_api.modules import event_source

ROOT = Path(__file__).resolve().parents[3]
SECRET_BYTES = {
    "HERMES_API_KEY": 32,
    **event_source.EVENT_STORE_SECRET_BYTES,
}


def _assignment(line: str):
    match = re.fullmatch(
        r"\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*[:=]\s*(.*?)\s*", line
    )
    if not match:
        return None
    key, value = match.groups()
    if value.startswith(("'", '"')):
        quote = value[0]
        end = next(
            (
                i
                for i in range(1, len(value))
                if value[i] == quote and value[i - 1] != "\\"
            ),
            None,
        )
        if end is not None and (
            not value[end + 1 :].strip() or value[end + 1 :].lstrip().startswith("#")
        ):
            content = value[1:end]
            if quote == "'":
                return key, content.replace("\\'", "'").replace("\\\\", "\\"), False
            escapes = {"n": "\n", "r": "\r", "t": "\t", '"': '"', "\\": "\\"}
            content = re.sub(r"\\([nrt\"\\])", lambda m: escapes[m[1]], content)
            return key, content, True
    return key, re.sub(r"\s+#.*$", "", value).strip(), True


def _expand(value: str, lookup, depth: int = 0) -> str:
    if depth > 10:
        raise ValueError(".env interpolation is nested too deeply")
    escaped = "\0DOLLAR\0"

    def replace(match):
        if match[0] == "$$":
            return escaped
        expression = match[1] or match[2]
        if expression is None:
            return lookup(match[3]) or ""
        token = re.fullmatch(
            r"([A-Za-z_][A-Za-z0-9_]*)(?:(:-|-|:\+|\+)(.*))?", expression
        )
        if not token:
            return match[0]
        name, operator, default = token.groups()
        current = lookup(name)
        if operator == ":-" and not current or operator == "-" and current is None:
            current = _expand(default, lookup, depth + 1)
        elif operator in (":+", "+"):
            current = (
                _expand(default, lookup, depth + 1)
                if current is not None and (operator == "+" or current)
                else ""
            )
        return current or "" if current is not None else ""

    value = re.sub(r"\$\$|\$\{([^}]+)\}|\$([A-Za-z_][A-Za-z0-9_]*)", replace, value)
    return value.replace(escaped, "$")


def _env_lines(
    path: Path, *, ignore_shell_tz=False, environ=None
) -> tuple[list[str], dict[str, str]]:
    environ = os.environ if environ is None else environ
    lines = path.read_text().splitlines() if path.exists() else []
    parsed = {}
    for line in lines:
        assignment = _assignment(line)
        if assignment:
            key, value, interpolate = assignment
            parsed[key] = (value, interpolate)
    resolved = {}
    resolving = set()

    def lookup(key):
        if key in environ and not (key == "TZ" and ignore_shell_tz):
            return environ[key]
        if key in resolved:
            return resolved[key]
        if key not in parsed or key in resolving:
            return None
        resolving.add(key)
        value, interpolate = parsed[key]
        resolved[key] = _expand(value, lookup) if interpolate else value
        resolving.remove(key)
        return resolved[key]

    return lines, {key: lookup(key) or "" for key in parsed}


def read_env(path: Path, environ=None) -> dict[str, str]:
    """A dotenv file's own values, read as setup reads them (export, quotes, comments,
    colon assignments, interpolation).

    `environ` is what `${VAR}` may be filled from, and what may override a file value.
    By default nothing is, so the file alone decides.
    """
    return _env_lines(path, environ={} if environ is None else environ)[1]


def _write_env(path: Path, lines: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=".env-")
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w") as stream:
            stream.write("\n".join(lines) + "\n")
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def set_env_value(path: Path, key: str, value: str) -> None:
    lines, values = _env_lines(path)
    if key in os.environ:
        if os.environ[key] != value:
            raise RuntimeError(
                f"{key} in the environment does not match the value returned by setup"
            )
        return
    if values.get(key):
        if values[key] != value:
            raise RuntimeError(
                f"{key} in .env does not match the value returned by setup; "
                "reconcile it and rerun setup"
            )
        return
    found = False
    for index in range(len(lines) - 1, -1, -1):
        line = lines[index]
        if re.fullmatch(rf"\s*(?:export\s+)?{re.escape(key)}\s*[:=].*", line):
            lines[index] = f"{key}={value}"
            found = True
            break
    if not found:
        lines.append(f"{key}={value}")
    _write_env(path, lines)


LOCALTIME = Path("/etc/localtime")
TIMEZONE_FILE = Path("/etc/timezone")


def _valid_zone(value: str) -> bool:
    if not value or (value.isupper() and "/" not in value and value != "UTC"):
        return False
    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError):
        return False
    return True


def _machine_timezone() -> str:
    localtime = LOCALTIME.resolve()
    marker = "/zoneinfo/"
    if marker in str(localtime):
        value = str(localtime).rsplit(marker, 1)[1]
        if _valid_zone(value):
            return value
    if TIMEZONE_FILE.is_file():
        value = TIMEZONE_FILE.read_text().strip()
        if _valid_zone(value):
            return value
    if localtime.is_file():
        data = localtime.read_bytes()
        for zone in sorted(available_timezones()):
            if not _valid_zone(zone):
                continue
            for directory in TZPATH:
                candidate = Path(directory) / zone
                if candidate.is_file() and candidate.read_bytes() == data:
                    return zone
    return "UTC"


def ensure_env(
    path: Path,
    example: Path,
    token_hex=secrets.token_hex,
) -> dict[str, str]:
    existed = path.exists()
    lines, values = _env_lines(path)
    template = example.read_text().splitlines()
    shell_zone = os.environ.get("TZ", "")
    if not _valid_zone(shell_zone):
        shell_zone = ""
    for line in template:
        key, separator, value = line.partition("=")
        if not separator or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            if not path.exists():
                lines.append(line)
            continue
        if key == "TZ":
            _, file_values = _env_lines(path, ignore_shell_tz=True)
            if file_zone := file_values.get(key):
                values[key] = shell_zone or file_zone
                continue
            generated = shell_zone or _machine_timezone()
        elif not values.get(key) and key not in os.environ:
            generated = value
            if key in SECRET_BYTES:
                generated = token_hex(SECRET_BYTES[key])
            elif value.startswith("replace-with-"):
                generated = token_hex(32)
        else:
            continue
        existing = next(
            (
                i
                for i in range(len(lines) - 1, -1, -1)
                if re.fullmatch(
                    rf"\s*(?:export\s+)?{re.escape(key)}\s*[:=].*", lines[i]
                )
            ),
            None,
        )
        if existing is not None:
            lines[existing] = f"{key}={generated}"
        else:
            lines.append(f"{key}={generated}")
        values[key] = generated
    if not existed or lines != path.read_text().splitlines():
        _write_env(path, lines)
    else:
        os.chmod(path, 0o600)
    values.update(
        {
            key: os.environ[key]
            for line in template
            if (key := line.partition("=")[0]) in os.environ and key != "TZ"
        }
    )
    return values


def _run(
    args: list[str], *, capture=False, env=None, input=None
) -> subprocess.CompletedProcess:
    return subprocess.run(
        args, check=True, text=True, capture_output=capture, env=env, input=input
    )


def _healthy_stack() -> bool:
    expected = json.loads(
        _run(
            [
                "docker",
                "compose",
                "--profile",
                "development",
                "config",
                "--format",
                "json",
            ],
            capture=True,
        ).stdout
    )["services"]
    result = _run(
        ["docker", "compose", "--profile", "development", "ps", "--format", "json"],
        capture=True,
    )
    rows = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
    return len(rows) == len(expected) and all(
        row.get("State") == "running" and row.get("Health") == "healthy" for row in rows
    )


def _container_ids() -> tuple[str, ...]:
    result = _run(
        ["docker", "compose", "--profile", "development", "ps", "-q"],
        capture=True,
    )
    return tuple(sorted(result.stdout.splitlines()))


def hermes_model() -> dict:
    """The model Hermes is set to use, from this repository's Hermes configuration.

    Implicity's code never names a provider: the choice lives in this file, which setup
    applies to Hermes and acceptance checks Hermes against.
    """
    return json.loads((ROOT / "deploy" / "hermes" / "model.json").read_text())


def hermes_sign_in_command(provider: str) -> str:
    """The command to sign Hermes in, naming the stack setup is running against.

    Setup runs under the Compose selection it was given, and a command pasted later from
    another shell would run under that shell's. The project, file and dotenv
    given are written into the command, so it cannot reach another stack.
    """
    pinned = []
    if project := os.environ.get("COMPOSE_PROJECT_NAME"):
        pinned += ["-p", project]
    # COMPOSE_FILE may name several files; the command names each of them.
    for file in filter(None, os.environ.get("COMPOSE_FILE", "").split(os.pathsep)):
        pinned += ["-f", file]
    if env_file := os.environ.get("COMPOSE_ENV_FILES"):
        pinned += ["--env-file", env_file]
    return shlex.join(
        ["docker", "compose", *pinned, "exec", "hermes", "hermes", "auth", "add"]
        + [provider, "--type", "oauth"]
    )


def _auth_status(provider: str) -> str:
    result = subprocess.run(
        [*HERMES, "exec", "-T", "hermes", "hermes", "auth", "status", provider],
        check=False,
        text=True,
        capture_output=True,
    )
    if result.returncode:
        return "unknown"
    status = result.stdout + result.stderr
    if hermes_signed_in(status, provider):
        return "signed-in"
    if re.search(rf"(?im)^{re.escape(provider)}:\s*logged out\b", status):
        return "logged-out"
    return "unknown"


def hermes_signed_in(status: str, provider: str) -> bool:
    return bool(
        re.search(
            rf"(?im)^{re.escape(provider)}:\s*(?:authenticated|logged in)\b", status
        )
    )


def _refresh_capture() -> None:
    _run(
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


MCP_URL = "http://api-development:8000/mcp"
HERMES = ["docker", "compose", "--profile", "development"]


def _hermes(*args: str) -> str:
    return _run([*HERMES, "exec", "-T", "hermes", "hermes", *args], capture=True).stdout


def _hermes_value(key: str):
    """A Hermes configuration value as JSON, or None when it is not set."""
    try:
        return json.loads(_hermes("config", "get", key, "--json"))
    except (subprocess.CalledProcessError, json.JSONDecodeError):
        return None


def _hermes_unset(key: str) -> None:
    """Remove a setting. One already gone counts as removed, as it does on a rerun."""
    try:
        _hermes("config", "unset", key)
    except subprocess.CalledProcessError:
        if _hermes_value(key) is not None:
            raise


def discovered_tools(output: str) -> set[str]:
    """The exact tool names `hermes mcp test` lists, one per line after its header."""
    after = output.partition("Tools discovered")[2]
    return {
        match[1]
        for line in after.splitlines()[1:]
        if (match := re.match(r"\s{2,}([A-Za-z0-9_.:-]+)(?:\s{2,}|$)", line))
    }


def _gateway_stale_command() -> list[str]:
    """Whether config.yaml is newer than the gateway process that serves chats.

    The process is the one the gateway reports as its own (writer_pid), not PID 1. The
    key is read inside the container, so no credential is on this command line.
    """
    script = (
        'pid=$(curl -fsS -H "Authorization: Bearer $API_SERVER_KEY" '
        "http://127.0.0.1:8642/health/detailed "
        "| grep -o '\"writer_pid\": *[0-9]*' | grep -o '[0-9]*$') || exit 2; "
        'test -n "$pid" || exit 2; '
        'test /opt/data/config.yaml -nt "/proc/$pid"'
    )
    return [*HERMES, "exec", "-T", "hermes", "sh", "-c", script]


def _hermes_config_is_newer_than_gateway() -> bool:
    """A change saved but never loaded, say by a setup that was interrupted.

    If the gateway's process cannot be found, treat it as not loaded.
    """
    return subprocess.run(_gateway_stale_command(), check=False).returncode != 1


def _configure_hermes() -> str:
    """Make Hermes use the configured model and Implicity's tool server, and prove it.

    Returns the provider. Idempotent: it changes what differs, restarts Hermes only when
    a change has not been loaded yet, and leaves other settings and connections alone.
    """
    wanted = hermes_model()
    changed = False
    current = _hermes_value("model") or {}
    for key, value in {
        "provider": wanted["provider"],
        "default": wanted.get("default"),
        "base_url": None,
    }.items():
        if current.get(key) != value:
            if value is None:
                _hermes_unset(f"model.{key}")
            else:
                _hermes("config", "set", f"model.{key}", value)
            changed = True
    entry = _hermes_value("mcp_servers.implicity") or {}
    for key, value in {"url": MCP_URL, "enabled": "true"}.items():
        if entry.get(key) != (value == "true" if key == "enabled" else value):
            _hermes("config", "set", f"mcp_servers.implicity.{key}", value)
            changed = True
    if changed or _hermes_config_is_newer_than_gateway():
        try:
            _run([*HERMES, "restart", "hermes"])
            _run([*HERMES, "up", "-d", "--no-deps", "--wait", "hermes"])
        except subprocess.CalledProcessError as error:
            raise RuntimeError(
                "Hermes did not come back healthy after its configuration changed"
            ) from error
    model = _hermes_value("model") or {}
    if model.get("provider") != wanted["provider"] or model.get("base_url"):
        raise RuntimeError(f"Hermes is not set to use {wanted['provider']}: {model}")
    listing = _hermes("mcp", "list")
    row = re.search(
        r"(?m)^\s*implicity\s+\S+\s+(?P<tools>\S+)\s+\S*\s*(?P<state>enabled|disabled)\b",
        listing,
    )
    if not row or row["state"] != "enabled" or row["tools"] != "all":
        raise RuntimeError(
            "Hermes has Implicity's tool server disabled or with some tools off: run "
            "`hermes mcp configure implicity` in its container, then run setup again"
        )
    try:
        tested = _hermes("mcp", "test", "implicity")
    except subprocess.CalledProcessError as error:
        raise RuntimeError(
            f"Hermes cannot reach Implicity's tool server at {MCP_URL}"
        ) from error
    missing = [t for t in ("catalogue", "render") if t not in discovered_tools(tested)]
    if missing:
        raise RuntimeError(f"Hermes did not discover the tool(s): {', '.join(missing)}")
    print(f"Hermes: set to {wanted['provider']}; tools catalogue and render discovered")
    return wanted["provider"]


def print_sign_in_needed(provider: str) -> None:
    """Say the sign-in is the person's to do, and mark the checkpoint for acceptance.

    A run that manages the stack sets IMPLICITY_SETUP_QUIET_SIGNIN and prints the
    instruction itself once it knows the stack is its own; a person gets it here.
    """
    if os.environ.get("IMPLICITY_SETUP_QUIET_SIGNIN"):
        print(f"Hermes sign-in to {provider} is required.")
    else:
        print(
            f"Hermes sign-in to {provider} is required. Run "
            f"`{hermes_sign_in_command(provider)}`, finish sign-in, then "
            "run `make setup` again."
        )
    print("setup-status: sign-in-needed")


def _setup() -> int:
    if not memory_sufficient(total_memory()):
        print(TOO_SMALL, file=sys.stderr)
        return 1
    env_path = ROOT / ".env"
    env_existed = env_path.exists()
    old_env = env_path.read_text() if env_existed else ""
    values = ensure_env(env_path, ROOT / ".env.example")
    env_changed = not env_existed or old_env != env_path.read_text()
    print(
        "Environment: created"
        if not env_existed
        else "Environment: updated"
        if env_changed
        else "Environment: already complete (skipped)"
    )
    stack_was_healthy = _healthy_stack()
    previous_containers = _container_ids()
    compose_env = {**os.environ, "TZ": values["TZ"]} if values.get("TZ") else None
    _run(["make", "up-development"], env=compose_env)
    unchanged_stack = stack_was_healthy and previous_containers == _container_ids()
    print(
        "Compose: already healthy (no changes)"
        if unchanged_stack
        else "Compose: started or updated; healthy"
    )

    try:
        _run(
            [
                "docker",
                "compose",
                "exec",
                "-T",
                "api-development",
                "uv",
                "run",
                "--locked",
                "alembic",
                "-c",
                "api/alembic.ini",
                "upgrade",
                "head",
            ],
            capture=True,
        )
    except subprocess.CalledProcessError as error:
        diagnostic = (
            error.stderr or error.stdout or "Alembic migration failed"
        ).strip()
        print(diagnostic, file=sys.stderr)
        return error.returncode or 1
    print("Alembic: at head")

    provider = _configure_hermes()

    event_store_status = event_source.configure_event_store(
        values,
        ROOT / "contracts" / "features",
        save_setting=lambda key, value: set_env_value(env_path, key, value),
        refresh_capture=_refresh_capture,
    )
    if event_store_status:
        # One machine-readable line per stopping point, for the acceptance run.
        if event_store_status == 2:
            print("setup-status: event-store-key-needed")
        return event_store_status

    auth_status = _auth_status(provider)
    if auth_status == "logged-out":
        print_sign_in_needed(provider)
        return 2
    if auth_status != "signed-in":
        print(
            "Hermes sign-in check failed; run "
            f"`hermes auth status {provider}` inside the Hermes container and retry.",
            file=sys.stderr,
        )
        return 1
    print(f"Hermes sign-in to {provider}: present")
    print("setup-status: complete")
    return 0


def memory_check() -> int:
    return check_memory(total_memory())


def main() -> int:
    try:
        return _setup()
    except RuntimeError as error:
        print(str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    if sys.argv[1:] == ["--check-memory"]:
        raise SystemExit(memory_check())
    raise SystemExit(main())
