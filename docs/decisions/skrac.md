# skrac: remote device management

| | |
|---|---|
| **Status** | `built` |
| **Pick** | MeshCentral `1.3.2` (Apache-2.0) |
| **Runner-up** | RustDesk with Server Pro (remote control only; see [skdesk](./skdesk.md) for the open source relay) |
| **Role** | [`v1/ansible/optional/skrac`](../../v1/ansible/optional/skrac/README.md) |
| **Last reviewed** | 2026-12-03 |

## What this slot is for

Reach any enrolled machine (a family laptop, an office PC, a headless server)
from a browser: remote desktop, a terminal, file transfer and a device
inventory, through an agent that dials out to our server so the device needs
no open port. Operators and helpdesk staff use it; the people at the other end
just run the agent once. It replaces TeamViewer or AnyDesk accounts and a SaaS
RMM.

## What we required

- **Agent dials out** over HTTPS/WebSocket, so it works behind any NAT.
- **Browser console**: no client install for the operator.
- **More than screen sharing**: terminal, files, inventory, power actions,
  device groups and per-group permissions.
- **SSO**: native OIDC against sksso for operators.
- **License**: OSI open source, no per-seat fees.
- **Swarm fit**: one container behind Traefik, no host networking.
- **Platforms**: Windows, Linux and macOS agents.

## Contenders

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| MeshCentral | Apache-2.0 | One Node.js container; NeDB by default (MongoDB, Postgres or MariaDB optional) | Native OIDC, SAML, LDAP | Full browser RMM: desktop, terminal, files, inventory, Intel AMT; agents for every desktop OS; multi-arch image; no paid tier | UI looks dated; one server process holds the database and the agent root certificate, so no horizontal scaling; the original author has stepped back and most commits now come from one co-maintainer (si458) plus the community | **Pick** |
| RustDesk (Server Pro for management) | AGPL-3.0 client and OSS server; Server Pro is commercial | hbbs/hbbr; Pro adds a web console | OIDC and LDAP only in Server Pro | Fast native client, good image quality, unattended access | Device management, address books, OIDC and the web console are all Pro features; no terminal or inventory in the OSS server | Runner-up |
| Tactical RMM | Tactical RMM License (source-available, not OSI) | Django, Postgres, NATS, plus MeshCentral | Built-in SSO | Real RMM: scripts, patching, alerts, checks; Windows-first | Not open source (license restricts offering it as a service); Linux and macOS agents limited; uses MeshCentral underneath for remote control | Considered: a superset that still depends on our pick |
| Apache Guacamole | Apache-2.0 | guacd plus a Java web app plus a DB | OIDC, SAML, LDAP extensions | Agentless RDP, VNC and SSH in a browser | Targets must be reachable from the server (inside the network or over the mesh); no inventory; 1.6.0 (2025-06-22) is the latest release | Considered: a jump host, not device management (planned as skjump) |

## Why the pick

1. **Agent dials out, operator needs only a browser.** That is the whole job,
   and MeshCentral does it with no paid tier.
2. **Breadth for free.** Terminal, files, inventory, device groups and Intel
   AMT, all in the Apache-2.0 release; RustDesk keeps management in Pro.
3. **Native OIDC**, so operators sign in through sksso and the role needs no
   forward auth for the web UI (agents use their own router without SSO).
4. **Simple to run.** One container, one data directory, a tarball backup
   sidecar.

Honest weaknesses: single replica by design (two would corrupt NeDB and the
agent sessions), a bus factor that has shrunk since the original author
stepped back, and a UI that newer tools outclass. One more to know: on its
first start our local test of 1.3.2 downloaded 28 default agent files
(106 MiB) from GitHub releases, so a server with no outbound internet starts
without them; plan for that on an air-gapped estate.

## When we would switch

If MeshCentral releases stop (no stable release for six months, or the
official image stops publishing), or a security issue goes unpatched, move
remote control to RustDesk and inventory to another tool. Tactical RMM only
if its license became OSI open source.

## Screenshots

![MeshCentral: adding an agent to a device group](img/skrac/meshcentral-add-agent.webp)

Our local test instance, `ghcr.io/ylianst/meshcentral:1.3.2`, sample data (one empty device group, no enrolled agents). The agent installer carries the server address and group, which is why the agent can dial out with no port open on the device.

## Sources

- MeshCentral: <https://github.com/Ylianst/MeshCentral>, license <https://github.com/Ylianst/MeshCentral/blob/master/LICENSE>, releases <https://github.com/Ylianst/MeshCentral/releases> (1.3.2, 2026-11-25), contributors <https://github.com/Ylianst/MeshCentral/graphs/contributors>
- RustDesk Server Pro features: <https://rustdesk.com/docs/en/self-host/rustdesk-server-pro/>, pricing <https://rustdesk.com/pricing>
- Tactical RMM: <https://github.com/amidaware/tacticalrmm> (v1.6.1, 2026-10-27), license <https://github.com/amidaware/tacticalrmm/blob/develop/LICENSE.md>, docs <https://docs.tacticalrmm.com/>
- Apache Guacamole: <https://guacamole.apache.org/releases/> (1.6.0, 2025-06-22)
