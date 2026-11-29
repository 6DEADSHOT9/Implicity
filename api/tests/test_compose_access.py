from pathlib import Path

import yaml

ROOT = Path(__file__).parents[2]
COMPOSE = yaml.safe_load((ROOT / "compose.yaml").read_text())
SERVICES = COMPOSE["services"]


def published(service):
    return [str(port) for port in SERVICES[service].get("ports", [])]


def test_the_web_port_is_published_on_this_machines_loopback_only():
    web = published("web-development")
    assert web
    assert all(port.startswith("127.0.0.1:") for port in web)


def test_the_api_and_its_tool_server_are_published_nowhere():
    # The tool server shares the API's port (/mcp): unpublished, published nowhere.
    for service in ("api-development", "api-production"):
        assert published(service) == []


def test_no_published_port_can_reach_the_api_by_another_route():
    # Only a service published to the host could carry /mcp out; only the web server is.
    reaching = {
        name
        for name, service in SERVICES.items()
        if "api-development:8000" in str(service.get("environment", ""))
    } - {"api-development"}
    assert reaching == {"web-development"}
    # Its proxy forwards /api and /consent only: see vite-proxy.test.ts.


def test_the_web_server_calls_its_callers_local_because_it_is_loopback_published():
    environment = SERVICES["web-development"]["environment"]
    assert environment["IMPLICITY_PROXY_PUBLISHED_ON_HOST_ONLY"] == "true"
    assert all(port.startswith("127.0.0.1:") for port in published("web-development"))
    # No gate stands in front of it: local containers count as the machine (ADR 0030).
    assert not any("gate" in name for name in SERVICES)
    assert "host-edge" not in COMPOSE["networks"]
    assert not any("GATE" in name for name in environment)
    assert not (ROOT / "deploy" / "host-gate").exists()


def test_the_api_trusts_the_proxy_only_through_a_secret():
    for service in ("api-development", "api-production", "web-development"):
        assert "IMPLICITY_PROXY_SECRET" in SERVICES[service]["environment"]


def test_the_readme_requires_an_engine_without_the_loopback_exposure_bugs():
    readme = (ROOT / "README.md").read_text()
    # Engine 28.2.x and 28.3.0 to 28.3.2 can expose loopback-published ports to the LAN
    # after a firewalld reload (GHSA-x4rx-4gw3-53p4); 28.3.3 fixes it.
    assert "Docker Engine 28.3.3 or newer" in readme
    assert "Docker Engine 28 or newer" not in readme


def test_the_readme_says_local_containers_count_as_this_machine():
    readme = " ".join((ROOT / "README.md").read_text().split()).lower()
    assert "containers on this machine count as the machine itself" in readme


def test_the_postgres_check_runs_from_a_test_group_in_the_committed_lock():
    import tomllib

    root = tomllib.loads((ROOT / "pyproject.toml").read_text())
    assert root["dependency-groups"]["postgres-test"] == ["psycopg[binary]==3.2.13"]
    lock = tomllib.loads((ROOT / "uv.lock").read_text())
    locked = {package["name"]: package["version"] for package in lock["package"]}
    assert locked["psycopg"] == locked["psycopg-binary"] == "3.2.13"
    script = (ROOT / "scripts" / "postgres-storage-check.sh").read_text()
    # Nothing is resolved outside the lock.
    assert "--with" not in script
    assert "uv run --locked --group postgres-test" in script
