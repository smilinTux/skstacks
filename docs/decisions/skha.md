# skha: floating virtual IP for the Swarm managers

| | |
|---|---|
| **Status** | `built` |
| **Pick** | keepalived (distribution package via `apt`, unpinned; upstream 2.4.3) (GPL-2.0-or-later) |
| **Runner-up** | Pacemaker with Corosync |
| **Role** | [`v1/ansible/core/skha`](../../v1/ansible/core/skha/README.md) |
| **Last reviewed** | 2026-12-03 |

## What this slot is for

An estate with several Swarm managers needs one address that DNS and port
forwards point at, and that address has to follow a healthy manager when a node
dies or Traefik on it hangs. skha owns that address (the VIP) with VRRP, on
the hosts themselves, not in a container. Nobody uses it directly: skfenceha,
Git SSH and TURN sit behind it. It replaces "point DNS at manager 1 and hope".

## What we required

- **Works on plain LAN and VPS networks**: unicast peers, because many
  providers drop multicast.
- **Health-gated failover**: the VIP must leave a node whose Traefik is down,
  not only a node that is powered off.
- **Small and boring**: a host package with one config file per node, no
  cluster manager to learn and operate.
- **No flapping**: a recovered node must not grab the VIP back.
- **License**: OSI open source.
- **Upstream health**: maintained, packaged by the distributions we run.

## Contenders

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| keepalived | GPL-2.0-or-later | One small daemon per host | n/a | VRRP with unicast peers, `track_script` health checks, `nopreempt`; in every distribution; 2.4 adds HMAC-SHA256 VRRP authentication | VRRP needs layer 2 adjacency (or a provider that allows gratuitous ARP for a shared IP); split brain is possible on a partitioned network; the distribution package lags upstream | **Pick** |
| Pacemaker with Corosync | GPL-2.0 / LGPL-2.1 (Pacemaker), BSD (Corosync) | Cluster stack on every host | n/a | Quorum, fencing (STONITH) and resource ordering; the standard for HA databases and storage | Far more to learn and operate than one VIP needs; fencing needs out-of-band power control most small estates lack | Runner-up |
| kube-vip | Apache-2.0 | One container | n/a | ARP or BGP VIP with leader election; active (v1.3.2, 2026-11-20) | Built for Kubernetes control planes and Service load balancers; no Swarm integration | Rejected: wrong orchestrator |
| UCARP | ISC-style | Tiny | n/a | CARP in one binary | Upstream repository archived; no health-check model | Rejected: unmaintained |
| Provider floating IP or load balancer | Commercial | None on the hosts | n/a | No layer 2 needed; provider handles failover | Ties the estate to one provider's API and bill; not available on home or colo LANs | Considered: right answer on a cloud that offers it |

## Why the pick

1. **Does exactly one job.** A VIP with health checks is what keepalived is
   for; the role is a template and a handful of check scripts.
2. **Health-gated, not just liveness.** `vip_gate_checks` (default Traefik)
   start failed and must pass before a node may hold the VIP, so a node with a
   hung dockerd loses it in about 13 seconds at the defaults.
3. **Unicast and nopreempt.** Peers are computed from the inventory, every node
   is `BACKUP` with `nopreempt`, so the VIP does not move back and forth.
4. **Packaged everywhere.** No image to pin, no extra runtime.

Honest weaknesses: the version is whatever the distribution ships, so a
fleet can run mixed keepalived versions (2.4.1 and 2.4.2 changed the HMAC
trailer, so `auth_hmac` would need every node upgraded together; the role uses
the classic `auth_pass` today). VRRP also cannot help when the managers are on
different layer 2 segments, and there is no fencing: a network partition can
put the VIP on two nodes at once.

## When we would switch

Pacemaker, if the estate starts running stateful HA services (a replicated
database, shared block storage) that need quorum and fencing anyway, so one
cluster stack would own both. A provider floating IP, on a cloud where the
managers are not layer 2 neighbours. Nothing points away from keepalived for
the plain VIP job today.

## Sources

- keepalived: <https://www.keepalived.org/>, news and releases <https://www.keepalived.org/news/> (2.4.3, 2026-07-20), 2.4.0 notes <https://keepalived.org/release-notes/Release-2.4.0/>, repo and license <https://github.com/acassen/keepalived>, Debian package <https://tracker.debian.org/pkg/keepalived>
- Pacemaker: <https://github.com/ClusterLabs/pacemaker> (Pacemaker-3.0.3, 2026-07-28), <https://clusterlabs.org/>
- kube-vip: <https://github.com/kube-vip/kube-vip> (v1.3.2, 2026-11-20)
- UCARP: <https://github.com/jedisct1/UCarp> (archived)
