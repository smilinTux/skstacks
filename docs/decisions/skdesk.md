# skdesk: remote desktop relay

| | |
|---|---|
| **Status** | `built` |
| **Pick** | RustDesk Server OSS (hbbs and hbbr), `rustdesk/rustdesk-server` digest-pinned to the `1.1.16` build (AGPL-3.0) |
| **Runner-up** | MeshCentral remote desktop (already in [skrac](./skrac.md)) |
| **Role** | [`v1/ansible/optional/skdesk`](../../v1/ansible/optional/skdesk/) (documented in the [service catalog](../v1-service-catalog.md#skdesk)) |
| **Last reviewed** | 2026-12-03 |

## What this slot is for

A self-hosted rendezvous and relay server for the RustDesk desktop and mobile
apps, so "can you look at my screen" works between any two machines without a
TeamViewer or AnyDesk account and without the session crossing a vendor's
relay. Family and staff run the app; the helper types an ID and a one-time
password. It replaces TeamViewer, AnyDesk and the public RustDesk servers.

## What we required

- **Attended support in seconds**: the person being helped installs or runs a
  normal app, no enrolment step.
- **Our relay, our key**: sessions use our rendezvous and relay server, and
  clients without our public key are refused (`ENCRYPTED_ONLY`).
- **Clients** for Windows, macOS, Linux, Android and iOS.
- **License**: OSI open source for server and client.
- **Footprint**: tiny; it is a relay, not an app.
- **Swarm fit**: accepted exception, because the protocol needs raw TCP and
  UDP ports (21115 to 21119), so it runs on the host network on one pinned
  node.

## Contenders

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| RustDesk Server OSS | AGPL-3.0 (server and client) | Two small Rust processes, a key file, no DB | None in OSS; OIDC and LDAP are Server Pro features | Native client feels like TeamViewer; direct peer connection with relay fallback; works on phones; no account needed | No web console, address book, user management or audit log in OSS; host networking only; last server release 1.1.16 (2026-07-20); the role's default pins by digest but under the `latest` tag name | **Pick** |
| MeshCentral remote desktop | Apache-2.0 | Already running as skrac | Native OIDC | Browser-only for the helper; inventory, terminal and files too | Needs an installed agent per device and a device group first; browser desktop is slower than a native client | Runner-up |
| Apache Guacamole | Apache-2.0 | guacd, a Java web app and a DB | OIDC, SAML, LDAP extensions | Agentless RDP, VNC and SSH in a browser | Target must already run an RDP or VNC server reachable from ours; not for helping someone at home behind NAT | Considered: jump host job (planned as skjump) |
| TeamViewer / AnyDesk | Commercial | SaaS | Vendor accounts, SSO on paid plans | Polished, ubiquitous | Per-seat licensing, commercial-use detection on free tiers, sessions brokered by the vendor | Rejected: the thing this slot replaces |

## Why the pick

1. **Same experience as the commercial tools.** An ID and a password, a fast
   native client, mobile apps; nobody being helped needs an account.
2. **Sessions never touch a vendor.** Rendezvous and relay are ours, and
   `ENCRYPTED_ONLY` refuses clients that do not carry our key.
3. **Tiny and stateless apart from a key pair.** Back up one directory.

Honest weaknesses: the open source server has no management at all (that is
the Server Pro business model), the server release cadence is slow compared
with the client, and host networking pins it to one node with no failover.
The default image reference should name `1.1.16` instead of `latest` so the
pin is readable.

## When we would switch

MeshCentral for everything, if RustDesk stops publishing the OSS server or
moves the relay itself behind Server Pro. If an estate needs per-user access
control or an audit trail for remote sessions, the choice is Server Pro
(commercial) or MeshCentral; we would pick MeshCentral to stay open source.

## Sources

- RustDesk server: <https://github.com/rustdesk/rustdesk-server> (1.1.16, 2026-07-20), image tags <https://hub.docker.com/r/rustdesk/rustdesk-server/tags>, OSS self-hosting <https://rustdesk.com/docs/en/self-host/rustdesk-server-oss/>
- RustDesk client: <https://github.com/rustdesk/rustdesk> (1.5.3, 2026-11-09)
- Server Pro features and pricing: <https://rustdesk.com/docs/en/self-host/rustdesk-server-pro/>, <https://rustdesk.com/pricing>
- MeshCentral: <https://github.com/Ylianst/MeshCentral> (1.3.2, 2026-11-25)
- Apache Guacamole: <https://guacamole.apache.org/releases/> (1.6.0, 2025-06-22)
