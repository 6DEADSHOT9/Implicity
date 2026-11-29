# Access is loopback-only, and local containers count as the machine

The access rule says the app opens from the machine itself and any other device needs the passcode. Under Docker Desktop, a container on the same machine reaches a loopback-published port through `host.docker.internal`, and reaches the published port from the same source address as the person's browser. Probes during T23's review confirmed this. Moving the web server onto the host does not fix it either. No gate can tell a local container from the person's browser. So we treat containers on the same machine as the machine itself, as any local process already is. Stage 1 publishes the app on loopback only, with no network ingress, so nothing on the LAN is trusted. Implicity's MCP server is reachable only on the stack's internal network, so Hermes can call it without the passcode while no published port exposes it.

## Considered options

- **Require the passcode on the Compose route.** Rejected: the person would be asked for a passcode on their own machine, contradicting "open from the machine itself".
- **Serve the web app from the host.** Rejected: a container still reached a server bound to macOS loopback through `host.docker.internal`.
- **Ship a LAN ingress in Stage 1.** Deferred: sending a passcode over plain HTTP on the LAN is unsafe, and TLS ingress is later work.

## Consequences

- Anything able to run a container on the machine is trusted. It could already reach loopback.
- Docker Engine must be 28.3.3 or newer. Earlier releases can expose loopback-published ports to the LAN (Moby advisory GHSA-x4rx-4gw3-53p4).
- Adding network access later needs its own authenticated ingress. Republishing the existing port is not enough.
