# skbackup: host backups with snapshots, copies and offsite

| | |
|---|---|
| **Status** | `built` |
| **Pick** | sanoid (GPL-3.0) for ZFS snapshots, rsync (GPL-3.0) for per-app copies, restic (BSD-2-Clause) for offsite; distro packages, driven by the role's own engine |
| **Runner-up** | BorgBackup with borgmatic |
| **Role** | [`v1/ansible/optional/skbackup`](../../v1/ansible/optional/skbackup/README.md) |
| **Last reviewed** | 2026-12-03 |

## What this slot is for

Backups of the storage host that serves the cluster's data, in tiers:
hourly to monthly ZFS snapshots, daily per-app copies to a second disk,
database dump hooks before both, encrypted offsite copies to S3 or B2, and a
monthly restore test from the offsite copy. Operators rely on it; an MSP
can white-label it. It replaces ad-hoc cron rsyncs and the Duplicati
container this role shipped from v2.19.0 to v2.22.0.

## What we required

- **Survive the right failures**: deletes and bad deploys (snapshots), a
  dead data disk (copies on another disk), a dead box or site (offsite).
- **Consistent sources**: back up from a frozen snapshot after dump hooks,
  never from live files.
- **Client-side encryption and dedup** offsite, to any S3-compatible target.
- **Runs on the storage host**, not on the cluster it protects.
- **License**: OSI open source; plain packages; no server to run.
- **Restore tests** that prove a backup restores, not just that it exists.

## Contenders

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| sanoid + rsync + restic | GPL-3.0, GPL-3.0, BSD-2-Clause | packages and systemd timers on one host | n/a | Each tool does one job well; restic encrypts, dedups and writes to S3, B2, SFTP and rclone targets; snapshots cannot be deleted by NFS clients | Three tools and our engine to glue them; ZFS assumed for tier 1; sanoid releases are slow (v2.3.0, 2025-06-11) | **Pick** |
| BorgBackup + borgmatic | BSD-3-Clause, GPL-3.0 | packages; SSH target with borg installed | n/a | Fast, mature dedup and compression; borgmatic adds hooks, DB dumps and checks out of the box | No native S3 target in stable 1.4 (needs an SSH repo host or rclone mounts); Borg 2.0 still beta after years | Runner-up |
| Kopia | Apache-2.0 | 1 binary, optional server and GUI | none | Restic-like model with a GUI, compression, policies | No release since v0.23.1 (2026-06-16) although commits continue; less proven at scale | Considered |
| Proxmox Backup Server | AGPL-3.0 (support subscription optional) | a dedicated server or VM | PAM, LDAP, OIDC realms | Superb for Proxmox VMs and containers: dedup, verify, sync, tape, S3 | Built around Proxmox guests; another server to run; file-level host backup is a side use | Considered: complements for hypervisors |
| Duplicati | MIT plus a `proprietary/` directory (relicensed from LGPL in 2024) | 1 container with a web UI | none | Friendly UI, many targets | It ran on the cluster it protected and read live files over NFS; we retired it | Rejected: retired here |

## Why the pick

1. **Each tier is the right tool.** ZFS snapshots are instant and immune to a
   compromised NFS client; rsync from a frozen snapshot gives plain-file copies
   anyone can read; restic gives encrypted, deduplicated offsite copies to any
   object store.
2. **No backup server to run.** Everything is packages and timers on the
   storage host; restic writes straight to S3 or B2.
3. **Restore tests built in.** The monthly test restores from the offsite
   copy and compares sha256 against the exact snapshot it came from.
4. **License.** All three are open source and in distro repositories.

Weaknesses we accept: tiers 1 and 2 assume ZFS on the storage host; the
glue engine is ours to maintain; and the restic repository password is the
one secret whose loss makes the offsite copy useless.

## When we would switch

To **borgmatic** for an estate whose offsite target is an SSH host rather
than object storage, or if restic stalls. Add **Proxmox Backup Server**
beside this role on hypervisor hosts for whole-VM backups. Revisit tier 1 if
an estate's storage host is not on ZFS (btrfs snapshots would be the
equivalent).

## Sources

- restic releases (v0.20.0, 2026-11-19): https://github.com/restic/restic/releases
- sanoid releases (v2.3.0, 2025-06-11): https://github.com/jimsalterjrs/sanoid/releases
- BorgBackup releases (1.4.5 stable, 2.0.0b25 beta): https://github.com/borgbackup/borg/releases
- borgmatic: https://github.com/borgmatic-collective/borgmatic
- Kopia releases and features: https://github.com/kopia/kopia/releases and https://kopia.io/docs/features/
- Proxmox Backup Server introduction (AGPL-3.0) and roadmap (4.2, 2026-04-29): https://pbs.proxmox.com/docs/introduction.html and https://pbs.proxmox.com/wiki/Roadmap
- Duplicati license and the 2024 relicensing: https://github.com/duplicati/duplicati and https://forum.duplicati.com/t/introducing-duplicati-inc/17491
