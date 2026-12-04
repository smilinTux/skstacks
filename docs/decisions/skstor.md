# skstor: S3-compatible object storage

| | |
|---|---|
| **Status** | `built` |
| **Pick** | Garage `v2.5.0` (AGPL-3.0-only) |
| **Runner-up** | SeaweedFS |
| **Role** | [`v1/ansible/optional/skstor`](../../v1/ansible/optional/skstor/README.md) |
| **Last reviewed** | 2026-12-03 |

## What this slot is for

An S3 API inside the estate for the services that want buckets instead of
a filesystem: Nextcloud's object store (skhub), OpenTofu remote state
(skform), JuiceFS backing for the v2 block and file layers, and backups.
Consumers are other services, not people. It replaces a public cloud
bucket for data that should stay on the estate's own disks.

The full evaluation that moved this role off MinIO is in
[skstor-backend.md](./skstor-backend.md) (2026-09-25). This record
summarises it and refreshes the facts.

## What we required

- **License and upstream**: open source with no commercial upsell pulling
  the free edition away (the failure that ended MinIO here).
- **Pinning that lasts**: tags and digests that stay pullable.
- **S3 coverage** for what our consumers use: buckets, multipart, presigned
  URLs. Object Lock and bucket versioning are not needed today.
- **Swarm fit and footprint**: one node with replication factor 1 today, the
  same binary for a three-node layout later.
- **Backup and portability**: standard S3 so `rclone` or `restic` can copy
  buckets out.

## Contenders

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| Garage | AGPL-3.0 | 1 binary; 1 GB RAM stated minimum | none (S3 keys; admin API token) | Built for small geo-distributed self-hosting, one binary is server and CLI, non-profit maintainers, already the ratified v2 answer | No bucket versioning or Object Lock; a layout must be applied before first use; per-consumer keys to manage | **Pick** |
| SeaweedFS | Apache-2.0 (Enterprise edition separate) | master, volume and filer services | none | Wider S3 coverage including Object Lock, also a filer and FUSE mount, weekly releases | More moving parts for one node; open-core split | Runner-up |
| RustFS | Apache-2.0 | 1 binary | console login | MinIO-style API and console, fast-growing, 1.0 in 2026 | Young (1.0.x since late 2026); vendor-led, so the MinIO risk pattern is possible | Considered |
| Ceph RGW | LGPL-2.1/3.0 | MON, MGR, OSD and RGW daemons | Keystone, LDAP, STS | The most complete S3 implementation, scales far | Far too heavy for one node or a small estate | Rejected: footprint |
| MinIO CE | AGPL-3.0 | 1 binary | OIDC | The API every consumer used before | Repo archived 2026-04-25, images deleted from Docker Hub 2026-09-11 | Rejected: dead upstream (see the backend record) |

## Why the pick

1. **Upstream that will not paywall the free edition.** Garage is run by
   Deuxfleurs, a non-profit self-hosting collective.
2. **One answer across the framework.** v2's `skobject` already ratified
   Garage; v1 uses the same binary.
3. **Footprint.** One binary, replication factor 1 on a single node, and the
   same binary scales to three nodes.
4. **Covers today's consumers.** No consumer needs Object Lock or bucket
   versioning.

Weaknesses we accept: skform's state bucket cannot use S3 versioning, so
state protection comes from a bucket backup instead; Garage refuses traffic
until an operator applies a layout; and every consumer needs its own key and
bucket grant (Garage has no MinIO-style root credentials).

## When we would switch

To **SeaweedFS** when a consumer needs Object Lock (WORM backups),
bucket versioning, or a POSIX filer next to S3. Revisit if Deuxfleurs'
release cadence stops, or if Garage 3.x (in beta since 2026-11-25) changes the
upgrade path badly. Watch **RustFS** for a year before treating it as a
candidate.

Our pin is `v2.5.0` (2026-10-24); upstream `v2.6.0` (2026-11-24) adds a
built-in web admin UI on the admin port. The service catalog still lists
`v2.4.1` and should be corrected.

## Sources

- Backend decision record (MinIO to Garage): [skstor-backend.md](./skstor-backend.md)
- Garage home and quick start (hardware minimums): https://garagehq.deuxfleurs.fr/ and https://garagehq.deuxfleurs.fr/documentation/quick-start/
- Garage releases (API, since the web page is bot-protected): https://git.deuxfleurs.fr/api/v1/repos/Deuxfleurs/garage/releases
- Garage images: https://hub.docker.com/r/dxflrs/garage/tags
- SeaweedFS (license, enterprise section, releases): https://github.com/seaweedfs/seaweedfs
- RustFS (Apache-2.0, 1.0.7 on 2026-11-26): https://github.com/rustfs/rustfs
- Ceph releases (Umbrella 21.2.0, Tentacle 20.2.5): https://docs.ceph.com/en/latest/releases/
- MinIO repo, archived: https://github.com/minio/minio
