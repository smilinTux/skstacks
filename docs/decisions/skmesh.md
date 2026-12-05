# skmesh: WireGuard mesh VPN

| | |
|---|---|
| **Status** | `built` |
| **Pick** | NetBird `0.83.2` (management, signal, relay) and dashboard `v2.98.0` (BSD-3-Clause clients; AGPL-3.0 for management, signal and relay since 2025-08) |
| **Runner-up** | Headscale with the Tailscale clients |
| **Role** | [`v1/ansible/optional/skmesh`](../../v1/ansible/optional/skmesh/README.md) |
| **Last reviewed** | 2026-12-03 |

## What this slot is for

A private network that every laptop, phone, server and remote site joins with
one login, so admin ports, databases and internal apps never face the
internet. Peers connect directly over WireGuard when they can and through a
relay when NAT gets in the way. Operators, staff and family use it; access
policies decide who reaches what. It replaces a hub-and-spoke OpenVPN server,
port forwards, and a hosted mesh such as Tailscale's SaaS.

## What we required

- **Self-hosted control plane**: coordination, signalling and relay all on
  our hardware, no vendor account needed.
- **SSO**: users log in through sksso (OIDC), or a built-in IdP when there is
  no sksso.
- **Clients** for Linux, Windows, macOS, iOS and Android, maintained by the
  same upstream.
- **NAT traversal** with a relay fallback we run ourselves.
- **Access control** by group, plus routes to whole subnets.
- **License**: OSI open source for server and clients.
- **Swarm fit**: plain containers behind Traefik, Postgres for state.

## Contenders

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| NetBird | BSD-3-Clause clients; AGPL-3.0 server parts | Management, signal, relay, dashboard and Postgres; light | Any OIDC IdP (authentik here) or its embedded IdP | Whole stack self-hostable, including the web dashboard; own clients on every platform; group policies, posture checks, routes, DNS | Company-led (NetBird GmbH) with a paid cloud; server moved from BSD to AGPL in 2025; we trail upstream (0.84.1 shipped 2026-12-01) | **Pick** |
| Headscale + Tailscale clients | BSD-3-Clause (both) | One Go binary plus SQLite or Postgres; very light | OIDC | Uses Tailscale's polished, widely used clients; tiny server | Single tailnet only; no official web UI (third-party only); feature parity with Tailscale always lags; clients are built for Tailscale's own service first | Runner-up |
| Tailscale (SaaS) | Clients BSD-3-Clause; coordination server proprietary | Nothing to host | Many IdPs | Best UX and docs; DERP relays worldwide | Control plane is a vendor SaaS; free tier limits | Rejected: not self-hosted |
| Netmaker | Apache-2.0 core; `pro/` under its own license | Server, UI, broker; heavier | OAuth/OIDC login | Kernel WireGuard, site-to-site focus, egress and ingress gateways | Open core: the `pro/` directory holds paid features; smaller community and client ecosystem | Considered |
| ZeroTier | MPL-2.0 core; network controller under a source-available license (`nonfree/`) since 1.12 | Small | SSO in paid tiers | Mature, layer 2 virtual networks | Not WireGuard; self-hosted controller is not open source; repo activity slowed (1.16.2, 2026-05-28) | Rejected: controller license |
| Plain WireGuard | GPL-2.0 (kernel) | None beyond the kernel | n/a | Fastest, simplest, nothing to run | No coordination, NAT traversal, SSO or key distribution: every peer is a hand-edited config | Rejected: does not scale past a few peers |

## Why the pick

1. **Everything self-hosted, including the UI.** Management, signal, relay and
   dashboard all run in the stack; Headscale has no first-party UI.
2. **SSO both ways.** `AUTH_MODE: authentik` uses sksso; `standalone` uses
   NetBird's embedded IdP so the role works on a fresh cluster.
3. **One vendor for server and clients**, so a server release and its clients
   move together, unlike Headscale chasing Tailscale's protocol.
4. **Policies, routes and DNS** cover site-to-site and per-group access.

Honest weaknesses: the 2025 AGPL change shows the license can move, the
company sells a cloud edition that sets priorities, and our pin needs regular
bumps (management and dashboard versions must match).

## When we would switch

Headscale, if NetBird moves a feature we use behind a paid license, changes
the client license, or stops publishing self-hosted server images. Headscale
also wins for an estate where users already run Tailscale and one tailnet is
enough.

## Sources

- NetBird: <https://github.com/netbirdio/netbird>, license <https://github.com/netbirdio/netbird/blob/main/LICENSE>, license change commit (2025-08-05) <https://github.com/netbirdio/netbird/commits/main/LICENSE>, releases <https://github.com/netbirdio/netbird/releases> (v0.84.1, 2026-12-01), self-hosting <https://docs.netbird.io/selfhosted/selfhosted-guide>
- Headscale: <https://github.com/juanfont/headscale> (v0.29.8, 2026-11-26)
- Tailscale: <https://github.com/tailscale/tailscale> (v1.106.3, 2026-12-02)
- Netmaker: <https://github.com/gravitl/netmaker> (v1.8.0, 2026-11-17), license <https://github.com/gravitl/netmaker/blob/master/LICENSE.md>
- ZeroTier: <https://github.com/zerotier/ZeroTierOne> (1.16.2, 2026-05-28), license <https://github.com/zerotier/ZeroTierOne/blob/dev/LICENSE.txt>
- WireGuard: <https://www.wireguard.com/>
