# skhealth: dependency-free host health checks

| | |
|---|---|
| **Status** | `built` |
| **Pick** | In-house: one standard-library Python script per node, run by a systemd timer (ships with the framework) |
| **Runner-up** | Monit |
| **Role** | [`v1/ansible/optional/skhealth`](../../v1/ansible/optional/skhealth/README.md) |
| **Last reviewed** | 2026-12-03 |

## What this slot is for

"Is something broken right now, and tell me": failed Swarm services and
nodes, full filesystems and hung NFS mounts, memory pressure and OOM kills,
failed systemd units, disk SMART and NVMe wear, ZFS and md RAID state, TLS
expiry, and read-only checks of a NAS or hypervisor over SSH. It alerts to
Telegram or a webhook on state changes only. It is the safety net that has
to work when everything else, including [skmon](./skmon.md), is down. It
replaces nothing; without it, those failures are found by a user.

## What we required

- **No shared failure mode with the thing it watches**: no container, no
  Swarm service, no database, no shared storage, no network service of its
  own.
- **Footprint near zero**, on every node, every few minutes.
- **Estate-specific checks** (Swarm desired versus running, NFS mount
  hangs, ZFS, D-state processes) without plugins to write.
- **Alert on change**, with confirm runs and re-alerts, so it is trusted.
- **Auditable**: small enough to read in one sitting.

## Contenders

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| skhealth (in-house) | AGPL-3.0 (the framework) | none between runs; about 0.4 s and 22 MiB per run | n/a (no UI) | Nothing resident, nothing to keep up, checks written for Swarm, NFS, ZFS and SMART, alert dedupe built in | Ours to maintain; no UI or history; only the checks we wrote | **Pick** |
| Monit | AGPL-3.0 | 1 small C daemon per host | n/a (local web UI with basic auth) | Mature, tiny, restarts services, file and process checks, 6.1.0 released 2026-11-18 | No Swarm awareness; custom checks are shell scripts anyway; a resident daemon per host; fleet view needs the paid M/Monit | Runner-up |
| Netdata alerts | GPL-3.0 agent; dashboard under the closed NCUL1 | agent per host, resident, more RAM | SSO on paid Cloud tiers | Hundreds of ready alerts, per-second data, auto-detection | A resident agent and a UI to secure; notifications lean on Netdata Cloud; overlaps skmon | Rejected: overlap and license |
| Beszel | MIT | hub plus agent per host | OAuth/OIDC | Light, simple alerts on CPU, memory, disk and containers | A hub that must be up for alerts to fire; no SMART, ZFS, NFS or Swarm checks | Rejected: wrong failure mode |

## Why we built it

1. **It must survive what it reports.** A safety net that runs as a
   container, needs a hub or writes to shared storage fails with the cluster.
   A oneshot systemd unit on each host, with its state in a local file, does
   not.
2. **Footprint.** Under 1% of one CPU at a 5-minute interval, capped by
   systemd (`CPUQuota=25%`, `MemoryMax=128M`), no process between runs.
3. **The checks we need do not exist off the shelf.** Swarm desired versus
   running, NFS hangs, D-state pile-ups and ZFS or md RAID state all need
   custom scripts in Monit or Netdata too; writing them once in one place is
   less code than plugins for a general tool.
4. **Readable.** One script, standard library only, every command called by
   absolute path.

Weaknesses we accept: no dashboard or history (that is skmon's job), and
every new check is code we own and test.

## When we would switch

To **Monit** if the check list grows into general process supervision
(restart on failure, resource triggers) and Swarm awareness stops
mattering. Revisit if skmon gains an out-of-band alert path robust enough to
cover the same failures, in which case skhealth could shrink to the checks
skmon cannot see.

## Sources

- Monit home and changes (6.1.0, 2026-11-18): https://mmonit.com/monit/ and https://mmonit.com/monit/changes/
- Netdata UI license and v2.0 change: https://app.netdata.cloud/LICENSE.txt and https://github.com/netdata/netdata/releases/tag/v2.0.0
- Netdata pricing (SSO tiers): https://www.netdata.cloud/pricing/
- Beszel: https://beszel.dev/guide/what-is-beszel
- skhealth cost figures: [role README, "Resource cost"](../../v1/ansible/optional/skhealth/README.md)
