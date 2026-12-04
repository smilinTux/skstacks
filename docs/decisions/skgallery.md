# skgallery: photo and video library with phone backup

| | |
|---|---|
| **Status** | `built` |
| **Pick** | Immich `v3.4.2` (AGPL-3.0) |
| **Runner-up** | PhotoPrism |
| **Role** | [`v1/ansible/optional/skgallery`](../../v1/ansible/optional/skgallery/) (no README yet; see the [catalog entry](../v1-service-catalog.md#skgallery)) |
| **Last reviewed** | 2026-12-03 |

## What this slot is for

A private Google Photos or iCloud Photos: every phone in the household backs up
its camera roll automatically, and people browse, search ("dog on a beach"),
group by face and place, and share albums by link. Users are family members
and small teams; the data is the most irreplaceable thing most estates hold.

## What we required

- **Phone backup that people actually keep on**: native iOS and Android apps
  with background upload. This decides the slot more than anything else.
- **License**: OSI open source, no paywalled core features.
- **SSO**: native OIDC against Authentik; the mobile apps and the `/api/`
  path must keep working without a forward-auth cookie.
- **Swarm fit**: plain containers, state in Postgres plus a file tree on
  shared storage, no privileged mode.
- **Search**: on-box machine learning (faces, CLIP search) with no cloud call.
- **Upstream health** and **backup**: frequent releases, a DB dump we can
  schedule, originals stored as ordinary files.

## Contenders

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| Immich | AGPL-3.0 | 4 containers (server, ML, Postgres with VectorChord, Redis); 6 GB RAM minimum, 8 GB recommended | Native OIDC, free | Best mobile apps and background backup, fast timeline, faces, CLIP search, map, shared albums, very active | Heaviest RAM of the group; fast-moving, so breaking changes between majors (v3 shipped 2026-07); Postgres needs its custom image | **Pick** |
| PhotoPrism | AGPL-3.0 (Community); Essentials and Plus are paid | 1 app + MariaDB; 3 GB RAM, 2 cores | OIDC in the free Community edition | Mature, strong metadata and RAW handling, light | No first-party mobile backup app (relies on WebDAV or third-party sync); multi-user roles are in the paid editions | Runner-up |
| Ente (self-hosted) | AGPL-3.0 | Server (museum) + Postgres + S3 bucket; about 1 GB RAM | Not documented | End-to-end encrypted, good apps | The server cannot index encrypted photos, so search and faces run on each device; needs S3 (skstor) | Considered: right answer only when the host itself is untrusted |
| LibrePhotos | MIT | Backend, frontend, proxy, Postgres | Not documented | Faces and scene search, back to active releases (1.7.0, 2026-11-29) | Small team, weaker mobile story, years of slow maintenance before the recent revival | Rejected: maintenance history |
| Nextcloud Memories | AGPL-3.0 | An app inside skhub (Nextcloud) | Whatever Nextcloud uses | No new stack if skhub already runs; timeline view over Nextcloud files | Backup goes through the Nextcloud client; ML needs the Recognize app and is slow on CPU | Considered: a good fit for an estate that runs only skhub |

## Why the pick

1. **Mobile backup is the job**, and Immich's iOS and Android apps with
   background upload are the strongest of the group. PhotoPrism's lack of a
   first-party backup app is the reason it is not the pick.
2. **SSO**: free native OIDC (`OAUTH_ENABLED`) with Authentik, while
   `skgallery[-env]-api` (`/api/`, `/.well-known/`) stays reachable for the apps.
3. **On-box ML**: faces and CLIP search run in the `immich-machine-learning`
   container; nothing leaves the estate.
4. **Upstream health**: weekly to monthly releases, a large contributor base and
   a funded core team (FUTO), AGPL with no paid edition.
5. **Backup**: originals are plain files under `upload/`; the role adds a
   `postgres-db-backup` sidecar that writes a verified daily dump next to
   Immich's own automatic dumps.

Weaknesses we accept: the RAM bill (ML alone wants 2 GB or more), a custom
Postgres image (`ghcr.io/immich-app/postgres`, VectorChord) that a generic
Postgres cannot replace, and upgrades that need the release notes read first.

## When we would switch

- To **PhotoPrism** if Immich's resource needs outgrow a small node, or if a
  consumer cares more about RAW and metadata curation than phone backup.
- To **Ente** if an estate must store photos on infrastructure it does not
  trust (end-to-end encryption is the only fix for that).
- To **Nextcloud Memories** for an estate that wants one less stack and
  already runs skhub.
- Any license change away from AGPL, or a paid tier that pulls in a core
  feature, reopens this record.

## Screenshots

![Immich timeline with sample photos](img/skgallery/immich-demo-timeline.webp)

*Immich photo timeline. Public demo at https://demo.immich.app (demo account),
captured 2026-12-03.*

![Immich map view](img/skgallery/immich-demo-map.webp)

*Immich map of geotagged photos. Public demo at https://demo.immich.app/map,
captured 2026-12-03.*

## Sources

- Immich: https://github.com/immich-app/immich, releases
  https://github.com/immich-app/immich/releases (v3.4.2, 2026-11-18),
  requirements https://docs.immich.app/install/requirements, OAuth
  https://docs.immich.app/administration/oauth, FUTO update
  https://immich.app/blog/futo-two-years-later
- PhotoPrism: https://github.com/photoprism/photoprism (build 261029, 2026-10-29),
  https://docs.photoprism.app/getting-started/, editions
  https://www.photoprism.app/editions
- Ente: https://github.com/ente/ente, https://ente.com/help/self-hosting/
- LibrePhotos: https://github.com/LibrePhotos/librephotos/releases (1.7.0, 2026-11-29)
- Nextcloud Memories: https://github.com/pulsejet/memories (v11.1.4, 2026-11-13)
