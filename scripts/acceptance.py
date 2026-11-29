"""Stage 1 acceptance: the five checks in docs/stage-1-spec.md ("Done means five things").

    make acceptance          fresh clone -> make setup -> checks 1 to 5 -> teardown
    make acceptance-stack    checks 2 to 5 against the stack in this directory

Exit 0: every check passed. 1: a check failed. 3: nothing failed, but a check needs a person
(the Codex sign-in belongs to the owner, so this script never fakes it).
"""

import argparse
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PASS, FAIL, HUMAN = "PASS", "FAIL", "NEEDS A PERSON"
SCOPES = [
    "project:read", "project:write", "endpoint:read", "endpoint:write",
    "insight_variable:read", "insight_variable:write",
]  # fmt: skip

CODEX_SIGN_IN = "docker compose exec hermes hermes auth add openai-codex --type oauth"
RENDER_PROMPT = (
    "Call the catalogue tool, then call the render tool once with a message spec "
    "holding a single Card whose props follow the catalogue. Then say done."
)

# Run inside PostHog's own container, as the owner would in its UI (README: Setup).
MINT_KEY = """
from posthog.models.personal_api_key import PersonalAPIKey
from posthog.models.utils import generate_random_token_personal, hash_key_value, mask_key_value

key = generate_random_token_personal()
PersonalAPIKey.objects.create(user=user, team=team, label=%r, scopes=%r,
    secure_value=hash_key_value(key), mask_value=mask_key_value(key))
print("ACCEPTANCE_KEY=" + key)
"""
NEW_ACCOUNT = """
import time
from posthog.models import User

_, team, user = User.objects.bootstrap(
    organization_name="Acceptance", email=f"acceptance-{time.time_ns()}@example.invalid",
    password="acceptance-password-123", first_name="Acceptance", is_staff=True)
"""
EXISTING_ACCOUNT = """
from posthog.models import Team

team = Team.objects.get(id=%s)
user = team.organization.members.first()
"""


def posthog_key(cwd: Path, account: str, label: str, scopes: list[str]) -> str:
    """A personal API key made inside the stack's PostHog; the person's own is never read."""
    script = account + MINT_KEY % (label, scopes)
    out = compose(cwd, "exec", "-T", "posthog", "python", "manage.py", "shell",
                  input=script, capture_output=True).stdout  # fmt: skip
    return re.search(r"ACCEPTANCE_KEY=(\S+)", out)[1]


def parse_env(text: str) -> dict[str, str]:
    values = {}
    for line in text.splitlines():
        key, separator, value = line.partition("=")
        if separator and re.fullmatch(r"[A-Za-z_]\w*", key.strip()):
            values[key.strip()] = value.strip()
    return values


def free_ports(count: int) -> list[int]:
    sockets = [socket.socket() for _ in range(count)]
    try:
        for each in sockets:
            each.bind(("127.0.0.1", 0))
        return [each.getsockname()[1] for each in sockets]
    finally:
        for each in sockets:
            each.close()


def sse_parts(stream) -> list[dict]:
    """The JSON parts of an AI SDK event stream, in order."""
    parts = []
    for raw in stream:
        line = raw.decode().strip() if isinstance(raw, bytes) else raw.strip()
        if line.startswith("data: ") and line != "data: [DONE]":
            parts.append(json.loads(line[6:]))
    return parts


def answer_text(parts: list[dict]) -> str:
    return "".join(part["delta"] for part in parts if part["type"] == "text-delta")


def render_outputs(parts: list[dict]) -> list[dict]:
    calls = {
        part["toolCallId"]
        for part in parts
        if part["type"] == "tool-input-available"
        and part.get("toolName") == "mcp__implicity__render"
    }
    return [
        part["output"]
        for part in parts
        if part["type"] == "tool-output-available" and part["toolCallId"] in calls
    ]


def spec_id(value, depth=0):
    """The id `render` returned, wherever Hermes wrapped it (as the chat relay reads it)."""
    if depth > 5:
        return None
    if isinstance(value, dict):
        if isinstance(value.get("id"), str):
            return value["id"]
        value = [
            value[key]
            for key in ("result", "text", "content", "output")
            if key in value
        ]
    if isinstance(value, list):
        return next(
            (found for item in value if (found := spec_id(item, depth + 1))), None
        )
    if isinstance(value, str):
        try:
            return spec_id(json.loads(value), depth + 1)
        except json.JSONDecodeError:
            return None
    return None


def exit_code(results: dict[str, tuple[str, str]]) -> int:
    statuses = {status for status, _ in results.values()}
    return 1 if FAIL in statuses else 3 if HUMAN in statuses else 0


def run(args, *, cwd=ROOT, env=None, check=True, **kwargs):
    return subprocess.run(
        args,
        cwd=cwd,
        env={**os.environ, **(env or {})},
        text=True,
        check=check,
        **kwargs,
    )


def compose(cwd: Path, *args, **kwargs):
    return run(
        ["docker", "compose", "--profile", "development", *args], cwd=cwd, **kwargs
    )


def stack_healthy(cwd: Path) -> tuple[bool, str]:
    expected = set(
        json.loads(
            compose(cwd, "config", "--format", "json", capture_output=True).stdout
        )["services"]
    )
    rows = [
        json.loads(line)
        for line in compose(
            cwd, "ps", "-a", "--format", "json", capture_output=True
        ).stdout.splitlines()
        if line.strip()
    ]
    bad = [
        row["Service"]
        for row in rows
        if row.get("State") != "running" or row.get("Health") != "healthy"
    ]
    missing = expected - {row["Service"] for row in rows}
    return (
        not bad and not missing,
        f"{len(rows) - len(bad)}/{len(expected)} services healthy"
        + (f"; not healthy: {sorted(bad + sorted(missing))}" if bad or missing else ""),
    )


def http(method, url, body=None, headers=None, timeout=60):
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={"Content-Type": "application/json", **(headers or {})},
    )
    return urllib.request.urlopen(request, timeout=timeout)


def codex_signed_in(cwd: Path) -> bool:
    result = compose(cwd, "exec", "-T", "hermes", "hermes", "auth", "status", "openai-codex",
                     capture_output=True, check=False)  # fmt: skip
    return bool(
        re.search(
            r"(?im)^openai-codex:\s*(?:authenticated|logged in)\b",
            result.stdout + result.stderr,
        )
    )


def check_chat(cwd: Path, web: str) -> tuple[str, str]:
    """Check 2: a chat works end to end through Hermes on the Codex subscription."""
    if not codex_signed_in(cwd):
        return HUMAN, (
            "Hermes is signed out of Codex, and only the owner can sign in. Run "
            f"`! cd {cwd} && {CODEX_SIGN_IN}`, finish the sign-in, then `make acceptance-stack`."
        )

    def turn(conversation: str, text: str) -> list[dict]:
        body = {"id": conversation, "session_id": str(uuid.uuid4()),
                "messages": [{"role": "user", "parts": [{"type": "text", "text": text}]}]}  # fmt: skip
        with http("POST", f"{web}/api/chat", body, timeout=300) as response:
            return sse_parts(response)

    with http("POST", f"{web}/api/conversations", {}) as response:
        conversation = json.load(response)["id"]
    parts = turn(conversation, "Reply with the single word PONG.")
    errors = [part["errorText"] for part in parts if part["type"] == "error"]
    if errors or "pong" not in answer_text(parts).lower():
        return FAIL, f"chat turn failed: {errors or answer_text(parts)!r}"
    with http("GET", f"{web}/api/conversations/{conversation}") as response:
        roles = [message["role"] for message in json.load(response)["messages"]]
    if roles != ["user", "assistant"]:
        return (
            FAIL,
            f"the turn was not stored as a user and an assistant message: {roles}",
        )
    parts = turn(conversation, RENDER_PROMPT)
    errors = [part["errorText"] for part in parts if part["type"] == "error"]
    rendered = [
        output for output in render_outputs(parts) if isinstance(output, dict) or output
    ]
    if errors or not rendered:
        return (
            FAIL,
            f"the model did not complete a Render tool call: {errors or 'no render output'}",
        )
    return (
        PASS,
        f"a turn answered through Hermes, and the model called Render and the app stored its message spec ({rendered[0]})",
    )


def browser(cwd: Path, spec: str, env: dict[str, str]) -> tuple[str, str]:
    result = run(
        ["npx", "--yes", "pnpm@12.23.0", "--filter", "@implicity/web", "exec", "playwright", "test",
         "-c", "playwright.acceptance.config.ts", spec],
        cwd=cwd, env=env, check=False, capture_output=True,
    )  # fmt: skip
    tail = "\n".join((result.stdout + result.stderr).strip().splitlines()[-25:])
    return (PASS if result.returncode == 0 else FAIL), tail


def stack_checks(cwd: Path, env: dict[str, str]) -> dict[str, tuple[str, str]]:
    web = f"http://127.0.0.1:{env['WEB_PORT']}"
    posthog = f"http://127.0.0.1:{env['POSTHOG_PORT']}"
    browser_env = {
        "ACCEPTANCE_WEB_URL": web,
        "ACCEPTANCE_POSTHOG_URL": posthog,
        # Reading events needs query:read, which the setup key does not carry.
        "ACCEPTANCE_POSTHOG_KEY": posthog_key(
            cwd,
            EXISTING_ACCOUNT % env["POSTHOG_PROJECT_ID"],
            "Acceptance query",
            ["query:read"],
        ),
        "ACCEPTANCE_POSTHOG_PROJECT": env.get("POSTHOG_PROJECT_ID", ""),
    }
    return {
        "2 chat through Hermes": check_chat(cwd, web),
        "3 gallery, 39 skeletons": browser(cwd, "gallery", browser_env),
        "4 events in PostHog": browser(cwd, "events", browser_env),
        "5 engine demo": browser(cwd, "engine-demo", browser_env),
    }


def fresh(keep: bool) -> dict[str, tuple[str, str]]:
    if subprocess.run(
        ["git", "status", "--porcelain"], cwd=ROOT, capture_output=True, text=True
    ).stdout.strip():
        print(
            "Note: the clone holds the last commit, not your uncommitted changes.",
            file=sys.stderr,
        )
    clone = Path(tempfile.mkdtemp(prefix="implicity-acceptance-"))
    run(["git", "clone", "--no-hardlinks", "--quiet", str(ROOT), str(clone)])
    web, hermes, posthog = free_ports(3)
    project = f"implicity-acceptance-{secrets.token_hex(4)}"
    # Compose reads this file from the clone, so every command run there names the same project.
    (clone / ".env").write_text(
        f"COMPOSE_PROJECT_NAME={project}\nWEB_PORT={web}\nHERMES_PORT={hermes}\nPOSTHOG_PORT={posthog}\n"
    )
    setup_env = {"IMPLICITY_SETUP_NO_BROWSER": "1"}
    results: dict[str, tuple[str, str]] = {}
    try:
        first = run(["make", "setup"], cwd=clone, env=setup_env, check=False)
        healthy, detail = stack_healthy(clone)
        results["1 one command brings it up"] = (
            (PASS if healthy and first.returncode == 2 else FAIL),
            f"`make setup` stopped at PostHog's one-time key (exit {first.returncode}); {detail}",
        )
        if not healthy:
            return results
        # The one-time PostHog account and key are made in its UI by a person; here the same objects are made directly.
        key = posthog_key(clone, NEW_ACCOUNT, "Acceptance setup", SCOPES)
        with (clone / ".env").open("a") as stream:
            stream.write(f"POSTHOG_PERSONAL_API_KEY={key}\n")
        second = run(["make", "setup"], cwd=clone, env=setup_env, check=False)
        again = run(
            ["make", "setup"],
            cwd=clone,
            env=setup_env,
            check=False,
            capture_output=True,
        )
        if second.returncode not in (0, 2) or again.returncode != second.returncode:
            results["1 one command brings it up"] = (
                FAIL,
                f"make setup after the PostHog key exited {second.returncode}, then {again.returncode}",
            )
            return results
        results.update(stack_checks(clone, parse_env((clone / ".env").read_text())))
        return results
    finally:
        print(
            f"\nClone: {clone}\nCompose project: {project}  web http://127.0.0.1:{web}"
        )
        if keep or any(status == HUMAN for status, _ in results.values()):
            print(f"Stack left running. Tear it down with: cd {clone} && make down")
        else:
            compose(
                clone,
                "down",
                "--volumes",
                "--remove-orphans",
                "--rmi",
                "local",
                check=False,
            )
            shutil.rmtree(clone, ignore_errors=True)


def report(results: dict[str, tuple[str, str]]) -> int:
    print("\nStage 1 acceptance")
    for name, (status, detail) in results.items():
        print(f"  [{status}] {name}\n      " + detail.replace("\n", "\n      "))
    return exit_code(results)


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("mode", choices=["fresh", "stack"])
    parser.add_argument(
        "--keep", action="store_true", help="leave the fresh stack running"
    )
    arguments = parser.parse_args()
    if arguments.mode == "stack":
        env = parse_env((ROOT / ".env").read_text())
        env.setdefault("WEB_PORT", "5173")
        env.setdefault("POSTHOG_PORT", "18000")
        return report(stack_checks(ROOT, env))
    return report(fresh(arguments.keep))


if __name__ == "__main__":
    raise SystemExit(main())
