import tomllib
from pathlib import Path, PurePosixPath
from shlex import split

import yaml


def test_api_image_copies_every_uv_workspace_member():
    root = Path(__file__).resolve().parents[2]
    with (root / "pyproject.toml").open("rb") as project:
        workspace = tomllib.load(project)["tool"]["uv"]["workspace"]
    members = {path for pattern in workspace["members"] for path in root.glob(pattern)}
    for pattern in workspace.get("exclude", []):
        members.difference_update(root.glob(pattern))
    manifests = {member.relative_to(root) / "pyproject.toml" for member in members}

    compose = yaml.safe_load((root / "compose.yaml").read_text())
    dockerfile = compose["x-api-build"]["dockerfile_inline"]
    workdir = PurePosixPath("/")
    copied = set()
    for line in dockerfile.splitlines():
        instruction, _, arguments = line.partition(" ")
        if instruction == "WORKDIR":
            workdir /= arguments
        if instruction == "RUN" and arguments == "uv sync --all-packages --locked":
            break
        if instruction != "COPY" or arguments.startswith("--from="):
            continue
        *sources, destination = split(arguments)
        target = workdir / destination
        for source in map(PurePosixPath, sources):
            if (root / source).is_dir():
                if target == workdir / source:
                    copied.update(
                        path for path in manifests if path.is_relative_to(source)
                    )
            elif source in manifests:
                file_target = (
                    target / source.name if destination.endswith("/") else target
                )
                if file_target == workdir / source:
                    copied.add(source)
    else:
        raise AssertionError("API image must run uv sync --all-packages --locked")

    missing = ", ".join(str(path) for path in sorted(manifests - copied))
    assert not missing, f"API image is missing workspace manifests: {missing}"
