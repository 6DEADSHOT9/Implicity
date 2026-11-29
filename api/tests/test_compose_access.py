from pathlib import Path

import yaml

ROOT = Path(__file__).parents[2]
SERVICES = yaml.safe_load((ROOT / "compose.yaml").read_text())["services"]


def published(service):
    return [str(port) for port in SERVICES[service].get("ports", [])]


def test_only_the_host_gate_is_published_and_only_on_this_machine():
    gates = [name for name in SERVICES if "web-host-gate" == name]
    assert gates == ["web-host-gate"]
    assert published("web-development") == []
    assert published("api-development") == []
    assert all(port.startswith("127.0.0.1:") for port in published("web-host-gate"))
    assert published("web-host-gate")


def test_other_containers_cannot_reach_the_host_gate():
    # The gate shares a network with the dev server and nothing else on it.
    gate = SERVICES["web-host-gate"]["networks"]
    assert gate == ["host-edge"]
    sharing = [
        name
        for name, service in SERVICES.items()
        if "host-edge" in (service.get("networks") or [])
    ]
    assert sorted(sharing) == ["web-development", "web-host-gate"]


def test_the_dev_server_does_not_declare_its_callers_local():
    environment = SERVICES["web-development"]["environment"]
    assert not any("HOST_ONLY" in name for name in environment)
    # It tells the gate's traffic from everyone else's by a secret the gate adds.
    assert "IMPLICITY_HOST_GATE_SECRET" in environment
    assert "IMPLICITY_HOST_GATE_SECRET" in SERVICES["web-host-gate"]["environment"]


def test_the_gate_adds_its_secret_to_everything_it_forwards():
    caddyfile = (ROOT / "deploy" / "host-gate" / "Caddyfile").read_text()
    assert "reverse_proxy web-development:5173" in caddyfile
    assert "header_up X-Implicity-Host-Gate {$IMPLICITY_HOST_GATE_SECRET}" in caddyfile


def test_the_readme_requires_an_engine_without_the_loopback_exposure_bugs():
    readme = (ROOT / "README.md").read_text()
    # Engine 28.2.x and 28.3.0 to 28.3.2 can expose loopback-published ports to the LAN
    # after a firewalld reload (GHSA-x4rx-4gw3-53p4); 28.3.3 fixes it.
    assert "Docker Engine 28.3.3 or newer" in readme
    assert "Docker Engine 28 or newer" not in readme
