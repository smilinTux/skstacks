# sksync: continuous peer-to-peer file sync

| | |
|---|---|
| **Status** | `built` |
| **Pick** | Syncthing `2.1.7` (MPL-2.0) |
| **Runner-up** | Nextcloud desktop sync (through [skhub](./skhub.md)) |
| **Role** | [`v1/ansible/optional/sksync`](../../v1/ansible/optional/sksync/README.md) |
| **Last reviewed** | 2026-12-03 |

## What this slot is for

Keep folders identical across laptops, servers and phones without a
central file server in the data path: an always-on cluster peer that holds a
copy, so devices sync even when they are never online at the same time.
Operators and agents use it for working trees, notes and data sets that
change often. It replaces Dropbox-style sync and Resilio. Shared, browsable
files with links and permissions are [skhub](./skhub.md)'s job instead.

## What we required

- **License**: OSI open source, no account with a vendor.
- **End-to-end trust**: device-to-device TLS, no server that can read data
  unless we want it to; encrypted (untrusted) peers a plus.
- **Clients**: Linux, Windows, macOS, Android, headless servers.
- **Swarm fit**: one container, host-mode ports for sync (22000 TCP and UDP).
- **Footprint**: small; it runs beside everything else on a node.
- **Upstream health**: long record, active releases.

## Contenders

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| Syncthing | MPL-2.0 | 1 process or container | none (GUI password; forward auth on the GUI) | Peer to peer, no central server, block-level delta sync, untrusted encrypted peers, every desktop OS plus headless | No iOS app from the project (third party only); the official Android app was archived in 2024 and Android now relies on a community fork that has changed hands; conflicts are `.sync-conflict` files; no sharing links or permissions | **Pick** |
| Nextcloud desktop client | GPL-2.0 | Needs a Nextcloud server (skhub) | via Nextcloud (OIDC apps) | Sharing, web access, versions, mobile apps including iOS | Hub-and-spoke: everything goes through the server; heavy for pure folder sync of large trees | Runner-up |
| Seafile | AGPL-3.0 server, GPL-2.0 core, Apache-2.0 desktop client; Pro is proprietary | Server plus DB plus clients | OIDC and LDAP (some in Pro) | Fast block sync, libraries, client-side encryption | Central server again; Pro needed for several features, free for 3 users | Considered |
| Resilio Sync | Proprietary | 1 process | none | Peer to peer, fast for large files | Closed source; Pro features free only for registered non-commercial use; acquired by Nasuni in March 2026 | Rejected: proprietary |
| Unison | GPL-3.0 | CLI on both ends | none | Two-way sync with careful conflict handling | Run on demand or with a watcher; two hosts per profile; no mobile | Rejected: not continuous across many devices |

## Why the pick

1. **No central point in the data path.** Any device can sync with any
   other; the cluster peer is just an always-on peer.
2. **License and trust.** MPL-2.0, mutual TLS by device ID, and untrusted
   (encrypted) peers when a node should hold data it cannot read.
3. **Footprint.** One container, a few hundred MB at most (the role caps it
   at 512 MB).
4. **Clients.** Every desktop OS and headless Linux; Android through the
   community Syncthing-Fork (the project's own app was archived 2024-12-03).

Weaknesses we accept: no iOS client from the project, no sharing UI, and
conflict files that need a human. Syncthing 2.x moved its index to SQLite
and dropped some legacy settings, which is a migration to plan when an
instance upgrades from 1.x.

## When we would switch

To **Nextcloud sync** for any folder that needs sharing, links or iOS access
(it is already in the estate as skhub, so this is a per-folder choice, not a
role swap). Revisit the slot if Syncthing's maintainers stop releasing, or
if a consumer needs file-level permissions.

## Screenshots

![Syncthing web GUI with three folders up to date with one remote device](./img/sksync/main.webp)

Our local test pair of instances, `syncthing/syncthing:2.1.7`, throwaway
sample folders, captured 2026-12-03. The remote address was replaced with a
documentation IP.

## Sources

- Syncthing repo and license: https://github.com/syncthing/syncthing
- Syncthing releases (v2.1.7, 2026-10-21; 2.0.0, 2025-08-12): https://github.com/syncthing/syncthing/releases
- Untrusted (encrypted) devices: https://docs.syncthing.net/users/untrusted.html
- Official Android app, archived: https://github.com/syncthing/syncthing-android
- Syncthing-Fork maintainer change: https://forum.syncthing.net/t/does-anyone-know-why-syncthing-fork-is-no-longer-available-on-github/25661
- Resilio joins Nasuni (2026-03-04): https://www.resilio.com/news/nasuni-acquires-resilio/
- Nextcloud desktop client (GPL-2.0, v35.0.5): https://github.com/nextcloud/desktop
- Seafile licenses and pricing: https://github.com/haiwen/seafile-server and https://seafile.com/en/pricing
- Resilio Sync: https://www.resilio.com/sync/
- Unison (GPL-3.0, v2.54.0): https://github.com/bcpierce00/unison
