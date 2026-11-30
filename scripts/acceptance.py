"""Stage 1 acceptance: the five checks in docs/stage-1-spec.md ("Done means five things").

    make acceptance          fresh clone -> make setup -> checks 1 to 5 -> teardown
    make acceptance-stack    checks 2 to 5 against the stack in this directory
    make acceptance-down     remove the stack this directory started, after checking it is its own

Exit 0: every check passed. 1: a check failed. 3: nothing failed, but a check needs a person
(the Codex sign-in is the owner's, so this script never fakes it). `make` reports 3 as
"Error 3", which is that status and not a failure of make.
"""

import argparse
import hashlib
import json
import os
import re
import secrets
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import urllib.request
import uuid
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "api" / "src"))

from implicity_api import setup  # noqa: E402
from implicity_api.modules.event_source import acceptance as events  # noqa: E402

PASS, FAIL, HUMAN = "PASS", "FAIL", "NEEDS A PERSON"
OWNER_FILE = ".acceptance-owner"
LABELS_FILE = "compose.acceptance.yaml"
RUN_LABEL = "implicity.acceptance.run"
PROJECT_LABEL = "com.docker.compose.project"
WORKDIR_LABEL = "com.docker.compose.project.working_dir"
RENDER, CATALOGUE = "mcp__implicity__render", "mcp__implicity__catalogue"
# Plain words, no spec shape: the Render tool advertises its own schema, so an ordinary request must do. Catalogue
# is named only as the lookup the check then requires to have succeeded first.
RENDER_PROMPT = (
    "Look up the components you can show, then show me a small card titled Acceptance "
    "that says It works. Then say done."
)
# Words nobody types by accident, so finding one in a stored event proves a leak.
TYPED = ["zebra-quartz-7741"]


def read_env(path: Path) -> dict[str, str]:
    """A dotenv file as setup reads it, filled from the shell as Compose fills it.

    `${SOME_VAR}` in the file comes from the caller's shell, as it does for Compose. A value
    the run itself pins (COMPOSE_*, anything .env.example names) never overrides the file.
    """
    return setup.read_env(path, environ=clean_environ(dict(os.environ), path.parent))


def clone_parent(environ) -> Path:
    """Where fresh clones live: not in the temporary directory.

    macOS deletes files in $TMPDIR not accessed for three days, and a clone's package files
    keep the old access times of the caches they came from, so a clone there loses most of its
    .venv and node_modules when the nightly cleanup runs, even in the middle of a run. A cache
    directory in the home folder is left alone. IMPLICITY_ACCEPTANCE_DIR chooses another.
    """
    chosen = environ.get("IMPLICITY_ACCEPTANCE_DIR")
    parent = Path(chosen) if chosen else Path.home() / ".cache" / "implicity-acceptance"
    parent.mkdir(parents=True, exist_ok=True)
    return parent


def free_ports(count: int) -> list[int]:
    sockets = [socket.socket() for _ in range(count)]
    try:
        for each in sockets:
            each.bind(("127.0.0.1", 0))
        return [each.getsockname()[1] for each in sockets]
    finally:
        for each in sockets:
            each.close()


def clean_environ(base: dict[str, str], directory: Path) -> dict[str, str]:
    """The caller's environment without anything that could steer Compose or setup.

    Compose lets an exported variable beat the project's .env and flags, and setup lets one
    beat the values it generates, so a stray COMPOSE_PROJECT_NAME or WEB_PORT would send
    this run to someone else's stack, and an exported PYTHONPATH or virtualenv can put the
    caller's packages ahead of the clone's own. Everything .env.example names, every COMPOSE_*
    and PYTHON* variable and the caller's virtualenv are dropped; the run then sets its own.
    """
    example = directory / ".env.example"
    named = (set(setup.read_env(example)) if example.exists() else set()) | {"WEB_PORT"}
    return {
        key: value
        for key, value in base.items()
        if key not in named
        and not key.startswith(("COMPOSE_", "VITE_", "IMPLICITY_", "PYTHON"))
        and key not in ("VIRTUAL_ENV", "UV_PROJECT_ENVIRONMENT", "UV_PYTHON")
    }


class Outcome(str):
    """What a teardown did. `refused` marks one that touched nothing because the project's
    containers belong to another directory: there is then nothing to retry or suggest."""

    refused = False
    leftover = False  # the Docker stack is gone, but its directory could not be deleted
    why = ""


def refusal(why: str) -> Outcome:
    outcome = Outcome(f"left in place, not this run's: {why}")
    outcome.refused, outcome.why = True, why
    return outcome


class Stack:
    """One Compose project in one directory. Every command names both explicitly."""

    def __init__(self, directory: Path, project: str, base_env=None):
        self.directory = directory
        self.project = project
        self.files = [directory / "compose.yaml"]
        if (directory / LABELS_FILE).exists():
            self.files.append(directory / LABELS_FILE)
        self.env = {
            **clean_environ(dict(os.environ if base_env is None else base_env), directory),
            "COMPOSE_PROJECT_NAME": project,
            "COMPOSE_FILE": os.pathsep.join(map(str, self.files)),
            "COMPOSE_ENV_FILES": str(directory / ".env"),
            "IMPLICITY_SETUP_NO_BROWSER": "1",
            # Nested setup reports the checkpoint but leaves the instruction to this runner,
            # which prints it only once it has decided the stack is its own.
            "IMPLICITY_SETUP_QUIET_SIGNIN": "1",
        }  # fmt: skip

    def _compose_args(self, *args: str) -> list[str]:
        return [
            "docker", "compose", "-p", self.project,
            *[part for file in self.files for part in ("-f", str(file))],
            "--env-file", str(self.directory / ".env"),
            "--profile", "development", *args,
        ]  # fmt: skip

    def command(self, *args: str) -> str:
        """A shell-ready Compose command for this stack, to print for a person to paste."""
        return shlex.join(self._compose_args(*args))

    def resume_command(self) -> str:
        return f"cd {shlex.quote(str(self.directory))} && make acceptance-stack"

    def sign_in_message(self) -> str:
        ok, why = self.may_act()
        if not ok:
            return f"Hermes is signed out. No command is suggested for project {self.project}: {why}"
        provider = setup.hermes_model()["provider"]
        # The same pinned project, file and dotenv as every other command here.
        sign_in = self.command(
            "exec", "hermes", "hermes", "auth", "add", provider, "--type", "oauth"
        )
        return (
            "Hermes is signed out, and only the owner can sign in. In a terminal run\n"
            f"{sign_in}\n"
            f"finish the sign-in in the browser, then run\n{self.resume_command()}"
        )

    def compose(self, *args: str, **kwargs) -> subprocess.CompletedProcess:
        kwargs.setdefault("check", True)
        return subprocess.run(
            self._compose_args(*args),
            cwd=self.directory,
            env=self.env,
            text=True,
            **kwargs,
        )

    def hermes(self, *args: str) -> subprocess.CompletedProcess:
        return self.compose(
            "exec", "-T", "hermes", "hermes", *args, capture_output=True, check=False
        )

    def make_setup(self) -> tuple[int, str]:
        """Run `make setup`, show it as it goes, and return its exit code and output."""
        process = subprocess.Popen(
            ["make", "setup"], cwd=self.directory, env=self.env, text=True,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )  # fmt: skip
        lines = []
        for line in process.stdout:
            sys.stdout.write(line)
            lines.append(line)
        return process.wait(), "".join(lines)

    def healthy(self) -> tuple[bool, str]:
        config = self.compose("config", "--format", "json", capture_output=True).stdout
        expected = set(json.loads(config)["services"])
        listing = self.compose(
            "ps", "-a", "--format", "json", capture_output=True
        ).stdout
        rows = [json.loads(line) for line in listing.splitlines() if line.strip()]
        unhealthy = {
            row["Service"]
            for row in rows
            if row.get("State") != "running" or row.get("Health") != "healthy"
        }
        bad = sorted(unhealthy | (expected - {row["Service"] for row in rows}))
        detail = f"{len(expected) - len(bad)}/{len(expected)} services healthy"
        return not bad, detail + (f"; not healthy: {bad}" if bad else "")

    def hermes_setting(self, key: str):
        """One Hermes setting as parsed JSON; a failed or unreadable read is an error, not a value."""
        read = self.hermes("config", "get", key, "--json")
        if read.returncode:
            raise RuntimeError(
                f"could not read Hermes's {key} setting (exit {read.returncode})"
            )
        try:
            return json.loads(read.stdout)
        except json.JSONDecodeError as error:
            raise RuntimeError(f"Hermes's {key} setting is not JSON") from error

    def started_at(self, ids: list[str]) -> dict[str, str]:
        """When each container last started: a restart keeps the id and changes this."""
        out = subprocess.run(
            ["docker", "inspect", "--format", "{{.Id}} {{.State.StartedAt}}", *ids],
            capture_output=True, text=True, check=True,
        ).stdout  # fmt: skip
        return dict(line.split(" ", 1) for line in out.splitlines() if line)

    def registered_queries(self) -> dict:
        """The event store's saved queries, as setup registered them."""
        values = read_env(self.directory / ".env")
        return events.managed_queries(values, self.directory / "contracts" / "features")

    def snapshot(self) -> dict:
        """What a repeated setup must leave exactly as it was; unreadable state is an error."""
        ids = self.compose("ps", "-q", capture_output=True).stdout.split()
        migration = self.compose(
            "exec", "-T", "api-development", "uv", "run", "--locked", "alembic",
            "-c", "api/alembic.ini", "current", capture_output=True, check=False,
        )  # fmt: skip
        lines = migration.stdout.strip().splitlines()
        if migration.returncode or not lines:
            raise RuntimeError("could not read the migration state")
        return {
            "containers": sorted(ids),
            "started": self.started_at(ids),
            "env": hashlib.sha256((self.directory / ".env").read_bytes()).hexdigest(),
            "model": self.hermes_setting("model"),
            "tools": self.hermes_setting("mcp_servers"),
            "migration": lines[-1],
            "feature queries": self.registered_queries(),
        }

    def existing(self) -> list[str]:
        """Resources already labelled with this project, whoever made them."""
        found = []
        for listing in (
            ["ps", "-a", "-q"],
            ["volume", "ls", "-q"],
            ["network", "ls", "-q"],
        ):
            found += subprocess.run(
                ["docker", *listing, "--filter", f"label={PROJECT_LABEL}={self.project}"],
                capture_output=True, text=True, check=True,
            ).stdout.split()  # fmt: skip
        return found

    def owned(self) -> tuple[bool, str]:
        """Whether every container of this project came from this directory.

        Only containers record where they were started; a volume or network is covered by
        the project name being new when this run began (see `claim`).
        """
        here = os.path.realpath(self.directory)
        template = f'{{{{index .Config.Labels "{WORKDIR_LABEL}"}}}}'
        containers = subprocess.run(
            ["docker", "ps", "-a", "-q", "--filter", f"label={PROJECT_LABEL}={self.project}"],
            capture_output=True, text=True, check=True,
        ).stdout.split()  # fmt: skip
        for item in containers:
            directory = subprocess.run(
                ["docker", "inspect", item, "--format", template],
                capture_output=True, text=True, check=True,
            ).stdout.strip()  # fmt: skip
            if os.path.realpath(directory) != here:
                return (
                    False,
                    f"container {item[:12]} of project {self.project} was started in {directory!r}",
                )
        return True, ""

    def _record(self) -> dict:
        return {
            "project": self.project,
            "directory": os.path.realpath(self.directory),
            "compose_file": os.path.realpath(self.directory / "compose.yaml"),
            "env_file": os.path.realpath(self.directory / ".env"),
        }

    def _declared(self) -> dict[str, set[str]]:
        """The volume and network names `down` could remove: the project's own and every name the
        Compose configuration gives, whatever the project label says. Raises if Compose cannot say."""
        shown = subprocess.run(  # read-only, so it does not go through `compose`
            self._compose_args("--profile", "*", "config", "--format", "json"),
            cwd=self.directory, env=self.env, text=True, capture_output=True,
        )  # fmt: skip
        if shown.returncode:
            raise RuntimeError(f"compose cannot name the project's resources: {shown.stderr.strip()}")
        config = json.loads(shown.stdout)
        names: dict[str, set[str]] = {"volume": set(), "network": set()}
        for kind, section in (("volume", "volumes"), ("network", "networks")):
            for key, item in (config.get(section) or {}).items():
                if not (item or {}).get("external"):
                    names[kind].add((item or {}).get("name") or f"{self.project}_{key}")
        return names

    def _unmarked(self) -> list[str]:
        """The volumes and networks `down` could remove that do not carry this run's token."""
        token = json.loads((self.directory / OWNER_FILE).read_text()).get("token")
        project = f"label={PROJECT_LABEL}={self.project}"
        template = f'{{{{index .Labels "{RUN_LABEL}"}}}}'
        declared = self._declared()
        offenders = []
        for kind in ("volume", "network"):
            # By name: `ls -q` gives a network's id, which the configured names never equal.
            listing = lambda *filters: set(subprocess.run(  # noqa: E731
                ["docker", kind, "ls", "--format", "{{.Name}}", *filters],
                capture_output=True, text=True, check=True,
            ).stdout.split())  # fmt: skip
            names = listing("--filter", project) | (declared[kind] & listing())
            for name in sorted(names):
                marked = subprocess.run(
                    ["docker", kind, "inspect", name, "--format", template],
                    capture_output=True, text=True, check=True,
                ).stdout.strip()  # fmt: skip
                if not token or marked != token:
                    offenders.append(f"{kind} {name}")
        return offenders

    def record_owner(self) -> None:
        """Mark this directory as the maker of the project, before anything is created.

        A random token goes into the record and, through a Compose file written here, onto every
        volume and network the stack creates. Removal then needs the token on all of them, which
        no stack made by anyone else can have, whatever it is named and whenever it was made.
        A container's own label does not survive a stop; this does.
        """
        token = uuid.uuid4().hex
        labels = {RUN_LABEL: token}
        declared = {}
        compose = self.directory / "compose.yaml"
        if compose.exists():
            declared = yaml.safe_load(compose.read_text()) or {}
        marked = {
            "volumes": {
                name: {"labels": labels} for name in declared.get("volumes") or {}
            },
            "networks": {
                name: {"labels": labels}
                for name in {"default", *(declared.get("networks") or {})}
            },
        }
        (self.directory / LABELS_FILE).write_text(json.dumps(marked))
        (self.directory / OWNER_FILE).write_text(
            json.dumps({**self._record(), "token": token})
        )
        self.files = [compose, self.directory / LABELS_FILE]
        self.env["COMPOSE_FILE"] = os.pathsep.join(map(str, self.files))

    def _recorded(self) -> tuple[bool, str]:
        path = self.directory / OWNER_FILE
        if not path.exists():
            return (
                False,
                f"no ownership record for project {self.project} in {self.directory}",
            )
        try:
            written = json.loads(path.read_text())
        except ValueError:
            written = {}
        proof = {key: written.get(key) for key in self._record()}
        if proof != self._record():
            return False, (
                f"the ownership record in {self.directory} is not for project {self.project} here"
            )
        try:
            offenders = self._unmarked()
        except (RuntimeError, ValueError, subprocess.CalledProcessError) as error:
            # unable to say what teardown would remove
            return False, str(error)
        if offenders:
            return False, (
                f"{offenders[0]} of project {self.project} was not made by this run "
                f"(it does not carry this record's token)"
            )
        return True, ""

    def may_act(self) -> tuple[bool, str]:
        """Whether to say anything about this project: a record that is here must match, and
        no container may belong to another directory."""
        if (self.directory / OWNER_FILE).exists():
            ok, why = self._recorded()
            if not ok:
                return False, why
        return self.owned()

    def may_remove(self) -> tuple[bool, str]:
        """Whether to remove anything: this directory must have recorded making the project."""
        ok, why = self._recorded()
        return (ok, why) if not ok else self.may_act()

    def claim(self) -> None:
        """Refuse a project name that already has resources: they would not be this run's."""
        if found := self.existing():
            raise RuntimeError(
                f"Compose project {self.project} already has resources: {found}"
            )

    def teardown(self) -> Outcome:
        """Remove this run's own resources, after checking they are its own and that all went."""
        ok, why = self.may_remove()
        if not ok:
            return refusal(why)
        done = self.compose(
            "down", "--volumes", "--remove-orphans", "--rmi", "local", check=False
        )
        if done.returncode:
            return Outcome(
                f"teardown failed (compose exited {done.returncode}); resources remain"
            )
        if left := self.existing():
            return Outcome(f"teardown left resources behind: {left}")
        (self.directory / OWNER_FILE).unlink(
            missing_ok=True
        )  # a used record authorises nothing
        return Outcome("removed")


def finish(stack: Stack, clone: Path, outcome: str) -> str:
    """Delete the clone only when its stack is gone; a stack still there keeps its directory.

    A directory that cannot be deleted is a leftover, not a removal: it is reported with its
    path, and left for the person, since clones now live in a cache that is never pruned.
    """
    if outcome != "removed":
        return outcome
    problems = []
    shutil.rmtree(clone, onexc=lambda _f, path, error: problems.append((path, error)))
    if clone.exists():
        path, error = problems[0] if problems else (clone, "it is still there")
        left = Outcome(
            f"the stack is removed, but {clone} could not be deleted ({error}: {path}); "
            f"remove it by hand"
        )
        left.leftover = True
        return left
    return outcome


def handoff(
    stack: Stack, clone: Path, kept: bool, outcome: str | None, decision=None
) -> str:
    """What to tell the person once the run is over. Nothing destructive is ever suggested for a
    project whose containers are not this clone's, and removal is offered only through
    `make acceptance-down`, which runs the same ownership check as automatic cleanup."""
    if outcome is None:
        ok, why = decision if decision is not None else stack.may_remove()
        outcome = Outcome("") if ok else refusal(why)
    if outcome.refused:
        return (
            f"Not touching Compose project {stack.project}: {outcome.why}.\n"
            f"The clone is kept at {clone}. No command is suggested for that project."
        )
    retry = f"cd {shlex.quote(str(clone))} && make acceptance-down"
    if kept:
        return (
            "The stack is left running, for the sign-in. To stop it and keep its data, run\n"
            f"{stack.command('down', '--remove-orphans')}\n"
            f"To remove it all, run\n{retry}"
        )
    if outcome == "removed":
        return "Teardown: removed"
    if getattr(outcome, "leftover", False):
        return f"Teardown: {outcome}"  # nothing to retry: only the directory is left
    return (
        f"Teardown: {outcome}\nThe clone is kept at {clone}. To try again, run\n{retry}"
    )


def close_out(stack: Stack, clone: Path, results: dict, keep: bool) -> dict:
    """End of a fresh run: tidy up or hand over, then make the results agree with that.

    Ownership is decided once, here, and the handoff and the report both follow it. If it is
    refused, even after checks that printed commands for the project, those commands are taken
    out: nothing is suggested for a project this directory does not own. The results are
    changed in place and returned.
    """
    decision = stack.may_remove()
    ok, why = decision
    kept = keep or any(status == HUMAN for status, _ in results.values())
    if not ok:
        outcome = refusal(why)
    else:
        outcome = None if kept else finish(stack, clone, stack.teardown())
    print(handoff(stack, clone, kept, outcome, decision))
    if outcome is not None and outcome != "removed":
        results["cleanup"] = (
            FAIL,
            str(outcome),
        )  # the exit status must show a leftover
    if not ok:
        for name, (status, detail) in list(results.items()):
            if status == HUMAN:
                results[name] = (
                    status,
                    f"Hermes is signed out. No command is suggested for project "
                    f"{stack.project}: {why}",
                )
    return results


ENDPOINTS = {"WEB_PORT": ("web-development", 5173), **events.PUBLISHED}


def resolve_endpoints(stack: Stack, values: dict, endpoints=None) -> dict:
    """The dotenv values with each port replaced by the one the running stack really published.

    Docker fixed its bindings when the stack started; the shell that runs acceptance later may
    interpolate other values. Asking the running project keeps routing on what is actually
    there, and a service that publishes nothing is an error, not a guess.
    """
    resolved = dict(values)
    for setting, (service, port) in (endpoints or ENDPOINTS).items():
        out = stack.compose(
            "port", service, str(port), capture_output=True, check=False
        )
        if out.returncode or not out.stdout.strip():
            raise RuntimeError(f"{service} publishes no port {port}: is the stack up?")
        resolved[setting] = out.stdout.strip().splitlines()[0].rsplit(":", 1)[1]
    return resolved


def teardown_here(directory: Path, environ) -> tuple[int, str]:
    """`make acceptance-down`: remove the stack this directory started, if it is really its own."""
    stack = Stack(directory, resolve_project(directory, environ))
    outcome = stack.teardown()
    if outcome == "removed":
        return (
            0,
            f"Removed Compose project {stack.project}. Delete {directory} when you are done.",
        )
    return 1, handoff(stack, directory, kept=False, outcome=outcome)


def resolve_project(directory: Path, environ) -> str:
    """The Compose project a directory's stack runs as.

    The directory's own .env records it for a retained clone, and beats anything exported,
    so a stray COMPOSE_PROJECT_NAME can never point this at another project.
    """
    recorded = read_env(directory / ".env")
    return (
        recorded.get("COMPOSE_PROJECT_NAME")
        or environ.get("COMPOSE_PROJECT_NAME")
        or "implicity-6deadshot9-local"
    )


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


UUID_FORM = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}"
)


def results_in(value, depth=0) -> list[dict]:
    """The JSON objects inside what Hermes handed back for a tool, however it wrapped them."""
    if depth > 12:
        return []
    if isinstance(value, str):
        try:
            return results_in(json.loads(value), depth + 1)
        except json.JSONDecodeError:
            return []
    if isinstance(value, list):
        return [found for item in value for found in results_in(item, depth + 1)]
    if not isinstance(value, dict):
        return []
    inner = [
        value[key] for key in ("result", "text", "content", "output") if key in value
    ]
    return [value, *results_in(inner, depth + 1)]


def spec_id(value):
    """The id of a Render that succeeded: no error anywhere in its result, and the app's UUID form."""
    found = results_in(value)
    if any(item.get("error") for item in found):
        return None
    return next(
        (
            i["id"]
            for i in found
            if isinstance(i.get("id"), str) and UUID_FORM.fullmatch(i["id"])
        ),
        None,
    )


def catalogue_succeeded(value) -> bool:
    found = results_in(value)
    return not any(item.get("error") for item in found) and any(
        "registry_version" in item and "components" in item for item in found
    )


def render_result(parts: list[dict]) -> tuple[str | None, str]:
    """The spec id of the turn's successful Render call, or None and the reason there is none."""
    called = {
        p["toolCallId"]: p.get("toolName")
        for p in parts
        if p["type"] == "tool-input-available"
    }
    renders = {call for call, name in called.items() if name == RENDER}
    if not renders:
        return None, "the model never called the Render tool"
    ids = [
        found
        for p in parts
        if p["type"] == "tool-output-available" and p["toolCallId"] in renders
        if (found := spec_id(p["output"]))
    ]
    if not ids:
        return (
            None,
            "Render returned no valid spec id (an error, or not the app's UUID)",
        )
    render_started = min(
        i for i, p in enumerate(parts)
        if p["type"] == "tool-input-available" and p["toolCallId"] in renders
    )  # fmt: skip
    catalogue_done = [
        i for i, p in enumerate(parts)
        if p["type"] == "tool-output-available"
        and called.get(p["toolCallId"]) == CATALOGUE
        and catalogue_succeeded(p["output"])
    ]  # fmt: skip
    if not catalogue_done or min(catalogue_done) > render_started:
        return None, "Catalogue did not finish successfully before Render was called"
    return ids[-1], ""


def exit_code(results: dict[str, tuple[str, str]]) -> int:
    statuses = {status for status, _ in results.values()}
    return 1 if FAIL in statuses else 3 if HUMAN in statuses else 0


def http(method, url, body=None, timeout=60):
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(
        url, data=data, method=method, headers={"Content-Type": "application/json"}
    )
    return urllib.request.urlopen(request, timeout=timeout)


def hermes_state(stack: Stack) -> tuple[str, str]:
    """ok, signed-out, wrong-provider or error, for the model Hermes is configured to use."""
    wanted = setup.hermes_model()["provider"]
    shown = stack.hermes("config", "get", "model", "--json")
    if shown.returncode:
        return "error", "could not read Hermes's model configuration"
    try:
        model = json.loads(shown.stdout)
    except json.JSONDecodeError:
        return "error", "Hermes's model configuration is not readable"
    if model.get("provider") != wanted or model.get("base_url"):
        return "wrong-provider", (
            f"Hermes is set to use {model.get('provider')!r}"
            f"{' at ' + model['base_url'] if model.get('base_url') else ''}, not {wanted!r}; "
            "credentials alone do not make a turn use the subscription"
        )
    status = stack.hermes("auth", "status", wanted)
    if status.returncode:
        return "error", "Hermes could not report its sign-in status"
    text = status.stdout + status.stderr
    if setup.hermes_signed_in(text, wanted):
        return "ok", ""
    if re.search(rf"(?im)^{re.escape(wanted)}:\s*logged out", text):
        return "signed-out", ""
    return "error", "Hermes reported a sign-in status that was not recognised"


def check_chat(directory: Path, web: str, state, sign_in: str = "") -> tuple[str, str]:
    """Check 2: a chat works end to end through Hermes on the Codex subscription."""
    status, why = state()
    if status == "signed-out":
        return (
            HUMAN,
            sign_in
            or "Hermes is signed out; sign it in, then run make acceptance-stack.",
        )
    if status != "ok":
        return FAIL, why

    def turn(conversation: str, text: str) -> list[dict]:
        body = {"id": conversation, "session_id": str(uuid.uuid4()),
                "messages": [{"role": "user", "parts": [{"type": "text", "text": text}]}]}  # fmt: skip
        with http("POST", f"{web}/api/chat", body, timeout=300) as response:
            return sse_parts(response)

    def incomplete(parts: list[dict]) -> str | None:
        errors = [part["errorText"] for part in parts if part["type"] == "error"]
        if errors:
            return f"the turn ended with an error: {errors[0]}"
        if not any(part["type"] == "finish" for part in parts):
            return "the turn's stream never completed"
        return None

    try:
        with http("POST", f"{web}/api/conversations", {}) as response:
            conversation = json.load(response)["id"]
        parts = turn(conversation, "Reply with the single word PONG.")
        if problem := incomplete(parts):
            return FAIL, problem
        if "pong" not in answer_text(parts).lower():
            return FAIL, f"the answer was {answer_text(parts)!r}, not PONG"
        with http("GET", f"{web}/api/conversations/{conversation}") as response:
            before = {m.get("id") for m in json.load(response)["messages"]}
        parts = turn(conversation, RENDER_PROMPT)
        if problem := incomplete(parts):
            return FAIL, problem
        found, why = render_result(parts)
        if not found:
            return FAIL, why
        with http("GET", f"{web}/api/conversations/{conversation}") as response:
            messages = json.load(response)["messages"]
    except (OSError, ValueError, KeyError, TypeError) as error:
        return FAIL, f"the chat API failed: {type(error).__name__}: {error}"
    # The answer to this turn is a message that was not there before it.
    mine = [m for m in messages if m.get("id") not in before]
    last = mine[-1] if mine else {}
    if last.get("role") != "assistant" or last.get("message_spec_id") != found:
        return FAIL, (
            f"Render returned spec {found}, but the stored assistant message of this turn "
            f"carries {last.get('message_spec_id')!r}"
        )
    return (
        PASS,
        f"a turn answered through Hermes, and Render's spec {found} is on the stored answer",
    )


def browser(directory: Path, spec: str, env: dict[str, str]) -> tuple[str, str]:
    result = subprocess.run(
        ["npx", "--yes", "pnpm@12.23.0", "--filter", "@implicity/web", "exec", "playwright", "test",
         "-c", "playwright.acceptance.config.ts", spec],
        cwd=directory, env={**os.environ, **env}, check=False, capture_output=True, text=True,
    )  # fmt: skip
    tail = "\n".join((result.stdout + result.stderr).strip().splitlines()[-25:])
    return (PASS if result.returncode == 0 else FAIL), tail


def check_events(stack: Stack, values: dict[str, str], web: str):
    """Check 4: a real chat's events reach the stack's event store, and hold no content.

    The run reads the events back with a query-only key made for it and deleted before
    it ends, on success and on failure; the stack ends with the keys it started with.
    """
    compose = lambda *args, **kw: stack.compose(*args, capture_output=True, **kw).stdout  # noqa: E731
    run_file = Path(tempfile.mkdtemp(prefix="implicity-run-")) / "run.json"
    try:
        with events.scoped_query_client(compose, values) as (client, project):
            status, tail = browser(
                stack.directory, "events",
                {"ACCEPTANCE_WEB_URL": web, "ACCEPTANCE_RUN_FILE": str(run_file), "ACCEPTANCE_TYPED": TYPED[0]},
            )  # fmt: skip
            if status != PASS or not run_file.exists():
                return FAIL, tail
            run = json.loads(run_file.read_text())
            stored, found = events.wait_for_events(
                client, project, run["sessionId"], conversation_id=run["conversationId"],
                completed_reply=run["completedReply"],
                **events.expectations(values, stack.directory),
                typed=TYPED + run.get("shown", []),
            )  # fmt: skip
    except (
        Exception
    ) as error:  # the event store, its API, the network or the key's removal
        return (
            FAIL,
            f"could not read the stored events: {type(error).__name__}: {error}",
        )
    if found:
        return FAIL, "\n".join(found[:10])
    names = ", ".join(sorted({item["event"] for item in stored}))
    reply = (
        "with a completed reply"
        if run["completedReply"]
        else "with no completed reply (Hermes signed out)"
    )
    return (
        PASS,
        f"{len(stored)} stored events for this run's own session {reply}, all within the contract: {names}; query key removed",
    )


def stack_checks(stack: Stack, values: dict[str, str]) -> dict[str, tuple[str, str]]:
    web = f"http://127.0.0.1:{values.get('WEB_PORT', '5173')}"
    browser_env = {"ACCEPTANCE_WEB_URL": web}
    return {
        "2 chat through Hermes": check_chat(
            stack.directory, web, lambda: hermes_state(stack), stack.sign_in_message()
        ),
        "3 gallery, 39 skeletons": browser(stack.directory, "gallery", browser_env),
        "4 events with no message content": check_events(stack, values, web),
        "5 engine demo": browser(stack.directory, "engine-demo", browser_env),
    }


SETUP_STATUS = re.compile(r"(?m)^setup-status: (\S+)\s*$")


def setup_outcome(output: str) -> str | None:
    found = SETUP_STATUS.findall(output)
    return found[-1] if found else None


def check_setup(stack, bootstrap) -> tuple[str, str]:
    """Check 1 passes when a repeat `make setup` leaves every service healthy and changes nothing.

    Setup is the one command; its first run stops for the two things only a person can do.

    `stack` provides make_setup(), healthy() and snapshot(); `bootstrap()` does what a person does
    between the first two runs. A stop counts only when setup names it, so a failing recipe that
    also exits 2 is a failure, and every step must leave every service healthy.
    """

    def run(step: str, allowed: dict[str, int]):
        code, output = stack.make_setup()
        outcome = setup_outcome(output)
        if outcome not in allowed or code != allowed[outcome]:
            return (
                None,
                f"{step}: setup exited {code} with status {outcome!r}; expected one of {sorted(allowed)}",
            )
        ok, health = stack.healthy()
        if not ok:
            return None, f"{step}: {health}"
        return outcome, health

    first, detail = run("first run", {"event-store-key-needed": 2})
    if not first:
        return FAIL, detail
    bootstrap()
    second, detail = run("run after the key", {"sign-in-needed": 2, "complete": 0})
    if not second:
        return FAIL, detail
    try:
        before = stack.snapshot()
    except (RuntimeError, OSError, ValueError, subprocess.CalledProcessError) as error:
        return FAIL, f"could not observe the stack after the second run: {error}"
    third, detail = run("repeat run", {second: 2 if second == "sign-in-needed" else 0})
    if not third:
        return FAIL, detail
    try:
        after = stack.snapshot()
    except (RuntimeError, OSError, ValueError, subprocess.CalledProcessError) as error:
        return FAIL, f"could not observe the stack after the repeat run: {error}"
    if before != after:
        changed = sorted(key for key in before if before[key] != after[key])
        return FAIL, f"a repeat run changed {changed}"
    return PASS, (
        f"stopped first at the event store's key, then at {second!r}; {detail}; "
        "a repeat run changed nothing (containers, .env, Hermes, migrations)"
    )


def fresh(keep: bool) -> dict[str, tuple[str, str]]:
    dirty = subprocess.run(
        ["git", "status", "--porcelain"], cwd=ROOT, capture_output=True, text=True
    )
    if dirty.stdout.strip():
        print(
            "Note: the clone holds the last commit, not your uncommitted changes.",
            file=sys.stderr,
        )
    clone = Path(tempfile.mkdtemp(prefix="run-", dir=clone_parent(os.environ)))
    subprocess.run(
        ["git", "clone", "--no-hardlinks", "--quiet", str(ROOT), str(clone)], check=True
    )
    web, hermes, store = free_ports(3)
    project = f"implicity-acceptance-{secrets.token_hex(4)}"
    ports = {
        "WEB_PORT": str(web),
        "HERMES_PORT": str(hermes),
        **events.port_setting(store),
    }
    (clone / ".env").write_text(
        "".join(
            f"{k}={v}\n" for k, v in {"COMPOSE_PROJECT_NAME": project, **ports}.items()
        )
    )
    stack = Stack(clone, project)
    stack.env.update(ports)  # an explicit value beats anything the caller had exported
    stack.claim()
    stack.record_owner()
    results: dict[str, tuple[str, str]] = {}

    def bootstrap():
        entries = events.new_account_with_key(
            lambda *args, **kw: stack.compose(*args, capture_output=True, **kw).stdout,
            events.SETUP_SCOPES,
        )
        with (clone / ".env").open("a") as stream:
            stream.writelines(f"{k}={v}\n" for k, v in entries.items())

    try:
        results["1 one command brings it up"] = check_setup(stack, bootstrap)
        if results["1 one command brings it up"][0] == PASS:
            try:
                routed = resolve_endpoints(stack, read_env(clone / ".env"))
            except RuntimeError as error:
                results["endpoints"] = (FAIL, str(error))
            else:
                results.update(stack_checks(stack, routed))
        return results
    finally:
        print(
            f"\nClone: {clone}\nCompose project: {project}  web http://127.0.0.1:{web}"
        )
        close_out(stack, clone, results, keep)


def report(results: dict[str, tuple[str, str]]) -> int:
    print("\nStage 1 acceptance")
    for name, (status, detail) in results.items():
        print(f"  [{status}] {name}\n      " + detail.replace("\n", "\n      "))
    return exit_code(results)


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("mode", choices=["fresh", "stack", "teardown"])
    parser.add_argument(
        "--keep", action="store_true", help="leave the fresh stack running"
    )
    arguments = parser.parse_args()
    if arguments.mode == "teardown":
        code, text = teardown_here(ROOT, os.environ)
        print(text)
        return code
    if arguments.mode == "stack":
        values = read_env(ROOT / ".env")
        stack = Stack(ROOT, resolve_project(ROOT, os.environ))
        ok, why = stack.owned()
        if not ok:
            print(
                f"Refusing to act on another directory's stack: {why}", file=sys.stderr
            )
            return 1
        try:
            values = resolve_endpoints(stack, values)
        except RuntimeError as error:
            print(f"Cannot route to the running stack: {error}", file=sys.stderr)
            return 1
        return report(stack_checks(stack, values))
    return report(fresh(arguments.keep))


if __name__ == "__main__":
    raise SystemExit(main())
