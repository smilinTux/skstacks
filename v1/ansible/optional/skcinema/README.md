# skcinema

[Jellyfin](https://jellyfin.org/) on the swarm: a fully open source media
server for films, series, music and home videos, with native apps for TVs,
phones and desktops. It reads the media libraries an instance already has
(skfetch's dataset, skstream's Real-Debrid mount, any directory) read-only
and serves them to Jellyfin accounts. Opt-in: nothing renders or changes for
an instance that never runs `deploy_skcinema-<env>.yml`.

skcinema is added **beside** [skstream](../skstream/README.md) (Plex plus
Real-Debrid), not instead of it. Plex is closed source and every server and
viewer is tied to a plex.tv account (remote playback is a paid feature since
2025); Jellyfin needs no outside account, has no paywall and can run with no
internet access at all. An estate can run both on the same libraries. Why
Jellyfin and not Emby or Kodi: the [decision record](../../../../docs/decisions/skcinema.md).

![Jellyfin library view on a local test instance](../../../../docs/decisions/img/skcinema/library.webp)

*Our local test instance, `jellyfin/jellyfin:12.4`, sample library of Blender
Foundation open movies (CC BY).*

## Quickstart

```yaml
# instance vault: optional/group_vars/<env>/skcinema-<env>_vault.yml
skcinema:
  CLUSTERNAME: "<cluster>"
  DOMAIN: "example.com"
  MEDIA_LIBRARIES:
    - name: movies
      source: /var/data/skfetch-prod/media/movies
    - name: tv
      source: /var/data/skfetch-prod/media/tv
```

```bash
ansible-playbook -i envs/<env>/inventory.ini \
  framework/v1/ansible/optional/skcinema/deploy_skcinema-<env>.yml \
  -e target_manager_group=swarm_managers \
  --vault-password-file <vault pass file>
```

1. First deploy: the whole host is behind Authentik (`SSO_MIDDLEWARE`) until
   the first-run wizard is done. Open `https://skcinema.<cluster>.<domain>/`,
   sign in to Authentik, finish the wizard (it creates the Jellyfin admin) and
   add libraries from `/media/<name>`.
2. Rerun the same deploy with no vault change. It sees the finished wizard
   and opens the host to native apps (Jellyfin accounts, no forward auth).
3. Create a Jellyfin account per person (Dashboard, Users), or wire LDAP (see
   "Sign-in, SSO and native apps").

## Start here

| You want to | Read |
|---|---|
| Know what it does and why Jellyfin | this README, [decision record](../../../../docs/decisions/skcinema.md) |
| Deploy, upgrade, back up, restore, troubleshoot | [SOP.md](./SOP.md) |
| Point it at skstream's or skfetch's libraries | "Media libraries" below |
| Let TV and phone apps in, and still use SSO | "Sign-in, SSO and native apps" below |
| Hardware transcoding | "Transcoding" below (not in this role yet) |

## Design

| Service | Image | Replicas | What |
|---|---|---|---|
| `jellyfin` | `jellyfin/jellyfin:12.4@sha256:fea863d0...` | **1, always** | Web UI, API and streaming on `:8096`. Its SQLite database is in `/config`, so two replicas would corrupt it; updates are `stop-first`. Runs as `RUN_AS` (default `1000:1000`, never root). |
| `backup` | same image | 1 | `skcinema-backup loop`: one verified tar.gz of `/config` per `BACKUP_FREQUENCY`, kept `BACKUP_KEEP_DAYS` days. |

- **Image.** The official `jellyfin/jellyfin` image, release `12.4`
  (2026-10-26), multi-arch (amd64, arm64), pinned by tag and digest; the
  play refuses an image without `@sha256:`. Jellyfin is GPL-2.0; the role
  vendors nothing and runs the unmodified upstream image.
- **State.** `CONFIG_PATH` (default `/var/data/skcinema-<env>/config`) holds
  settings, the SQLite database, users, plugins and downloaded metadata.
  `CACHE_PATH` (default `/var/data/skcinema-<env>/cache`) holds image
  caches and transcode segments and can be thrown away. Both are created by
  the deploy, owned by `RUN_AS`, mode 0750.
- **Local disk.** SQLite on NFS is slow and can lock (skstream's Plex hit
  "Waited over 10 seconds for a busy database"), and transcode segments on
  NFS waste the network. A busy server should set `CONFIG_PATH` and
  `CACHE_PATH` to local disk and `DATA_NODE` to that node. The play refuses a
  path outside `/var/data` without `DATA_NODE`, so swarm can never move
  Jellyfin onto an empty directory (which would reopen the first-run wizard).
  Keep `BACKUP_PATH` on `/var/data` so the archives leave the node.
- **Networks.** `skcinema-<env>` (172.16.75.0/24 prod, .76 staging, .77 dev)
  and the shared `cloud-public-<env>` for Traefik.

### Media libraries

`MEDIA_LIBRARIES` is required: a list of `{name, source}`. Each `source` is a
host directory mounted **read-only** at `/media/<name>`; Jellyfin never writes
to media (it keeps metadata and images in `/config`). In the Jellyfin wizard
or Dashboard, Libraries, add `/media/<name>` paths.

- `name`: letters, digits, `.`, `_`, `-`; unique (it is the mount point).
- `source`: an absolute path without spaces or colons. It must already exist
  where Jellyfin runs: the deploy checks it (on `DATA_NODE`, or on the
  manager for shared storage) and fails instead of creating an empty folder
  that would hide a typo.
- `propagation` (optional): `rslave` for a FUSE mount that can come and go,
  such as skstream's rclone mount. `rprivate`, `private` and `slave` are also
  accepted; `shared` and `rshared` are refused.

Examples (placeholders, adjust to your instance):

```yaml
skcinema:
  MEDIA_LIBRARIES:
    # skfetch's dataset (MEDIA_PATH/media/{tv,movies,music})
    - name: movies
      source: /var/data/skfetch-prod/media/movies
    - name: music
      source: /var/data/skfetch-prod/media/music
    # skstream's Real-Debrid mount: only on the media node, so pin DATA_NODE
    # to skstream.MEDIA_NODE as well
    - name: debrid
      source: /var/data/skstream-prod/zurg/mnt
      propagation: rslave
  DATA_NODE: "<skstream MEDIA_NODE>"
```

Files must be readable by `RUN_AS`. skfetch writes as `1000:1000` by
default, which is the default here too.

### Sign-in, SSO and native apps

Jellyfin's apps (Android TV, Fire TV, Roku, Apple TV via Swiftfin or Infuse,
iOS, Android, Jellyfin Media Player, Kodi with the Jellyfin add-on) sign in
to the **Jellyfin API** with a Jellyfin username and password (or Quick
Connect) and keep a token. They cannot follow an Authentik login redirect.
So, once the wizard is done:

- The main router `skcinema[-env]` (the whole host) **never** carries forward
  auth. The play refuses an Authentik middleware in `TRAEFIK_MIDDLEWARES`,
  and `test_skcinema_render.py` asserts the router has no SSO middleware.
- `WEB_SSO: true` (off by default) adds a second router,
  `skcinema[-env]-web`, for `PathPrefix(/web)` only, with `SSO_MIDDLEWARE`:
  a browser must pass Authentik before it even sees the Jellyfin login page,
  while every API path stays reachable for the apps. This is defence in
  depth for the browser UI, not single sign-on: people still sign in to
  Jellyfin afterwards.
- `TRAEFIK_MIDDLEWARES` defaults to `default-no-error-pages@file`: the shared
  `error-pages` middleware would replace Jellyfin's JSON errors, which the
  apps read.

**Single sign-on with the same Authentik accounts** is an instance step, not
automated here:

- **LDAP (recommended).** The official
  [LDAP Authentication plugin](https://github.com/jellyfin/jellyfin-plugin-ldapauth)
  (MIT, v24 targets Jellyfin 12) checks Jellyfin logins against Authentik's
  LDAP provider (an LDAP outpost). People use their Authentik username and
  password in every app, accounts are created on first login, and an
  Authentik group can map to Jellyfin admins. It works with native apps
  because it is still a username and password, not a redirect. Steps in
  SOP.md, RB-SKCINEMA-04.
- **OIDC.** The community SSO plugin (`9p4/jellyfin-plugin-sso`) was archived
  by its author in 2026; only forks carry Jellyfin 12 builds. An OIDC login
  only works in the browser anyway (apps then use Quick Connect). Not
  recommended; if an instance installs a fork anyway, that is its own
  decision and its own patching.

### First run

A fresh Jellyfin serves its wizard to whoever reaches it first, and that
person creates the admin account. The deploy therefore reads
`<CONFIG_PATH>/config/system.xml` before it renders the router:

- no file, an unreadable file, or `IsStartupWizardCompleted` not `true`: the
  whole host renders behind `SSO_MIDDLEWARE` (default `authentik@file`), and
  the deploy log says so;
- `true`: the normal routers above.

So the first deploy needs Authentik's forward auth on the host. An instance
without it sets `FIRST_RUN_ACCESS: open` and finishes the wizard at once (or
over an SSH tunnel); the play refuses a first run with `SSO_MIDDLEWARE:
none` unless `FIRST_RUN_ACCESS` is `open`.

### Transcoding

Software transcoding only (Jellyfin's bundled `jellyfin-ffmpeg` on the CPU).
Most clients direct-play common files; a transcode of 1080p H.264 takes one
to two cores. `CPUS` and `MEMORY_LIMIT` (default 4 cores, 4G) bound it.

GPU passthrough does not fit swarm cleanly: a swarm service has no `devices`,
`--device` or `--privileged`, so `/dev/dri` (Intel Quick Sync, AMD VAAPI)
cannot be handed in. Bind-mounting `/dev/dri` is not enough because the
device cgroup still denies access, and NVIDIA through swarm generic
resources needs the NVIDIA runtime as the node's default runtime plus daemon
config on that node. skstream solved the same problem for Plex by moving it
out of the stack into a host-level systemd unit (`PLEX_MODE: host`). A
`JELLYFIN_MODE: host` doing the same is **future work**; until then, a host
that needs hardware transcoding runs Jellyfin there by hand or transcodes on
the CPU.

### Health checks

The container probes `http://localhost:8096/health` (the image's own
endpoint) and Traefik's load balancer checks `/health` too. Jellyfin answers
200 with `Degraded` while it starts or scans, which is still healthy.

### Backups

The `backup` sidecar mounts `/config` read-only and writes
`skcinema-<UTC stamp>.tar.gz` into `BACKUP_PATH` (root only, 0700/0600):

- settings, users, plugins, the SQLite database and, unless
  `BACKUP_METADATA: false`, downloaded metadata and images;
- never the media, `/cache`, `log/`, `data/transcodes/` or Jellyfin's own
  `data/backups/`;
- the database files (`data/*.db`, `-wal`, `-shm`) are copied first and kept
  only if none of them changed during the copy (retried up to 5 times), so
  the archive holds a consistent database without stopping Jellyfin;
- each archive is written to a temp name, checked with `gzip -t` and for
  `./config/system.xml`, then renamed; older archives are pruned only after a
  good one was written.

skbackup picks the archives up from `/var/data/skcinema-<env>/backup`.
Restore: SOP.md, RB-SKCINEMA-02. A restore of a real archive into a fresh
container was tested locally with 12.4 (same users, same library).

### Upgrades

Change the digest (or set `IMAGE`) and redeploy. Jellyfin migrates its
database on the first start of a new release and cannot roll back without a
restore (the 12.0 notes say so outright), so take `skcinema-backup once`
first (RB-SKCINEMA-03). Third-party plugins may need updating after a major
release.

## Configuration (vault)

Namespace `skcinema`. Required: `MEDIA_LIBRARIES`. No secret is needed: the
admin is created in the wizard.

| Key | Default | What |
|---|---|---|
| `MEDIA_LIBRARIES` | (required) | list of `{name, source, propagation?}`, see "Media libraries" |
| `CLUSTERNAME`, `DOMAIN` | inventory `cluster_name`, `domain` | host `skcinema[-env].<CLUSTERNAME>.<DOMAIN>` |
| `CLOUDFLARED` | `false` | `true`: host is `skcinema[-env].<DOMAIN>` |
| `HOSTNAME` | derived | full public host name |
| `IMAGE` | `jellyfin/jellyfin:12.4@sha256:fea863d0...` | must carry `@sha256:` |
| `CONFIG_PATH` | `/var/data/skcinema-<env>/config` | Jellyfin `/config` (database, settings, metadata) |
| `CACHE_PATH` | `/var/data/skcinema-<env>/cache` | Jellyfin `/cache` (image cache, transcodes); local disk recommended |
| `BACKUP_PATH` | `/var/data/skcinema-<env>/backup` | archives |
| `DATA_NODE` | (floating) | node hostname; required when any path is outside `/var/data` |
| `PLACEMENT_CONSTRAINTS` | `["node.role == worker"]` | base constraints (DATA_NODE is added) |
| `RUN_AS` | `1000:1000` | numeric `uid:gid`, root refused; owns config and cache |
| `TRAEFIK_MIDDLEWARES` | `default-no-error-pages@file` | main router chain; forward auth refused |
| `SSO_MIDDLEWARE` | `authentik@file` | forward auth for the first-run gate and `WEB_SSO`; `none` = no forward auth |
| `WEB_SSO` | `false` | `true`: `/web` also needs an SSO session (`-web` router) |
| `FIRST_RUN_ACCESS` | `sso` | `sso`: host behind `SSO_MIDDLEWARE` until the wizard is done; `open`: no gate |
| `TLS_OPTIONS` | `none` | Traefik TLS options name, `none` omits the label |
| `PUBLISHED_SERVER_URL` | `https://<host>` | `JELLYFIN_PublishedServerUrl` |
| `TZ` | `UTC` | |
| `CPUS`, `MEMORY_LIMIT`, `MEMORY_RESERVATION` | `4.00`, `4G`, `512M` | Jellyfin limits (transcoding is CPU-bound) |
| `HEALTH_CHECK_INTERVAL`, `HEALTH_CHECK_TIMEOUT`, `HEALTH_CHECK_RETRIES`, `HEALTH_CHECK_START_PERIOD` | `30s`, `10s`, `3`, `60s` | container health check |
| `BACKUP_ENABLED` | `true` | `false` removes the sidecar |
| `BACKUP_FREQUENCY` | `86400` | seconds between archives |
| `BACKUP_KEEP_DAYS` | `7` | |
| `BACKUP_START_DELAY` | `300` | seconds before the first archive |
| `BACKUP_METADATA` | `true` | `false` leaves `metadata/` out (rebuilt by a library scan) |
| `AUTHENTIK_TILE` | `true` | portal tile (a bookmark; it does not guard Jellyfin) |
| `AUTHENTIK_TILE_SLUG`, `AUTHENTIK_TILE_NAME`, `AUTHENTIK_TILE_ICON`, `AUTHENTIK_TILE_DESCRIPTION`, `AUTHENTIK_TILE_OPEN_IN_NEW_TAB` | `skcinema`, `SKCinema`, `fa://fa-film`, `Jellyfin`, `true` | tile settings |
| `AUTHENTIK_TILE_GROUP` | (unset) | deprecated extra tile group, kept as an additive binding |
| `SSO_ACCESS` | `admin-only` | who sees the tile; a household sets `app-groups` (shared SSO access resolver) |
| `extra_env` | `{}` | extra Jellyfin environment variables |
| `skcinema_<env>_networks` | see "Design" | top-level override of the overlay networks |

## Files on the manager

| Path | What |
|---|---|
| `/var/data/config/skcinema-<env>/skcinema.yml` | rendered stack (and `docker-compose.yml` link) |
| `/var/data/config/skcinema-<env>/skcinema.env` | Jellyfin environment (no secrets) |
| `/var/data/skcinema-<env>/deploy`, `/var/data/deploy_skcinema-<env>` | deploy script |
| `/var/data/skcinema-<env>/bin/skcinema-backup` | backup script (mounted into the sidecar) |

## Verification

```bash
curl -s https://skcinema.<cluster>.<domain>/health                 # Healthy (or Degraded while scanning)
curl -s https://skcinema.<cluster>.<domain>/System/Info/Public     # StartupWizardCompleted: true
docker service ls --filter name=skcinema-<env>
ls -l /var/data/skcinema-<env>/backup/
```

Then sign in from a phone app with a Jellyfin account: it must reach the
server without an Authentik page.

## Related projects / See also

- [SOP.md](./SOP.md): operating procedure and runbooks.
- [Decision record](../../../../docs/decisions/skcinema.md): Jellyfin vs Plex, Emby, Kodi.
- [skstream](../skstream/README.md): Plex plus Real-Debrid (the other media server).
- [skfetch](../skfetch/README.md): Sonarr, Radarr and Lidarr filling the media dataset.
- [Service catalog](../../../../docs/v1-service-catalog.md#skcinema).
- Upstream: [jellyfin/jellyfin](https://github.com/jellyfin/jellyfin),
  [container docs](https://jellyfin.org/docs/general/installation/container/),
  [reverse proxy docs](https://jellyfin.org/docs/general/post-install/networking/reverse-proxy/).
