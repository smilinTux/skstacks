# sktunes

**Deploys [Navidrome](https://www.navidrome.org/) (GPL-3.0) on the swarm: a self-hosted music server with a web player and the Subsonic and OpenSubsonic API, so the phone and desktop apps people already use (DSub, Symfonium, Substreamer, Tempus, Feishin, Amperfy and others) can stream an estate's own music library.** The library is a host path the instance chooses, for example the music dataset [skfetch](../skfetch/README.md)'s Lidarr fills, mounted read-only.

- **Status:** Active, opt-in. Nothing renders or changes for an instance that never runs `deploy_sktunes-<env>.yml`.
- **Maturity-tier:** T0, Classical (see "Honest claims").
- **Version:** framework `v1` tree (this repo's [Versions table](../../../../README.md#versions)). Release notes are in the repo [CHANGELOG.md](../../../../CHANGELOG.md). Pinned upstream: Navidrome `0.65.0`.
- **Canonical-home:** `v1/ansible/optional/sktunes/` in [smilinTux/skstacks](https://github.com/smilinTux/skstacks).
- **Docs-verified:** 2026-12-03 (the `docs-evidence` block at the end of [SOP.md](./SOP.md)).
- **Operating procedures:** [SOP.md](./SOP.md) (build, test, deploy, configuration reference, troubleshooting, runbooks RB-SKTUNES-01 to 08).
- **Why Navidrome:** the slot record [docs/decisions/sktunes.md](../../../../docs/decisions/sktunes.md) compares it with Jellyfin, gonic, Ampache, Funkwhale, Airsonic-Advanced and Lyrion.

![Navidrome album grid on a local test instance with generated sample music](../../../../docs/decisions/img/sktunes/album-grid.webp)

*Our local test instance, `deluan/navidrome:0.65.0`, generated sample music (sine, square and saw tones with generated covers).*

## Quickstart

```bash
# 1. Vault: two required keys (README "Configuration (vault)")
#    sktunes:
#      PASSWORD_ENCRYPTION_KEY: "<openssl rand -hex 32>"
#      MUSIC_PATH: /var/data/skfetch-prod/media/music
# 2. Deploy
ansible-playbook -i envs/prod/inventory.ini \
  framework/v1/ansible/optional/sktunes/deploy_sktunes-prod.yml \
  -e target_manager_group=swarm_managers \
  --vault-password-file ~/.vault_pass_env/.<instance>_prod_vault_pass
# 3. Open https://sktunes.<cluster>.<domain>/ at once and create the admin
#    (without SSO the first visitor creates it; see "First admin").
```

## Start here

| Open this | It is |
|---|---|
| [`deploy_sktunes-<env>.yml`](./) | The deploy. Its fail-closed guards: missing or weak `PASSWORD_ENCRYPTION_KEY`, missing `MUSIC_PATH`, unpinned image, forward auth in a chain, a trusted-source list that trusts everybody, local paths without `DATA_NODE`. |
| [`src/config/sktunes/sktunes.yml.j2`](./src/config/sktunes/sktunes.yml.j2) | The stack: one `navidrome` service, the two routers and the header-strip middleware. |
| [`src/config/sktunes/sktunes.env.j2`](./src/config/sktunes/sktunes.env.j2) | Navidrome's settings (`ND_*`), external auth when SSO is on, the backup schedule. |
| [`src/sktunes/deploy.j2`](./src/sktunes/deploy.j2) | The deploy script (stack deploy, restart on a changed env file or key file, convergence check). |
| [`probe.yml`](./probe.yml) | Post-deploy probe: `/ping` and an unauthenticated `/rest/ping.view` (proves `/rest/` is not behind SSO). |
| [`SOP.md`](./SOP.md) | Build, test, deploy, configuration reference, troubleshooting, runbooks. |

- **What it owns.** `navidrome.db` (SQLite, WAL) and the transcoding and image cache under `DATA_PATH`; the backups under `BACKUP_PATH`; `navidrome.toml` (the password encryption key).
- **Depends on.** Traefik (skfence or skfenceha). sksso (Authentik) only when `SSO_MIDDLEWARE` is set, and for the portal tile.
- **Does not do.** Fetch or tag music (that is skfetch's Lidarr, or whatever fills `MUSIC_PATH`), write to the music folder, or back up the music.

## Architecture

```mermaid
flowchart LR
    phone([Phone and desktop apps<br/>DSub, Symfonium, ...]) -->|"https /rest/<br/>Subsonic credentials"| api["router sktunes-api<br/>(never SSO)"]
    browser([Browser]) -->|"https /"| ui["router sktunes<br/>(SSO_MIDDLEWARE when set)"]
    api --> nd["navidrome<br/>(1 replica, RUN_AS 4533:4533)"]
    ui --> nd
    nd -->|"rw"| data[("DATA_PATH<br/>navidrome.db, cache,<br/>navidrome.toml")]
    nd -->|"ro"| music[("MUSIC_PATH<br/>e.g. skfetch's dataset")]
    nd -->|"scheduled SQLite backup"| backup[("BACKUP_PATH<br/>navidrome_backup_*.db")]
```

The detailed diagrams (SSO request flow, backup and restore) are in [SOP.md §2](./SOP.md#2-architecture).

## Honest claims (read this)

- This role stores no key material of its own design. Navidrome encrypts the user passwords it keeps (it must keep them reversible for Subsonic token auth) with `PASSWORD_ENCRYPTION_KEY`; without one it uses a key compiled into every copy of Navidrome, which is obfuscation only. The role therefore **requires** the key and fails closed without it. It makes no post-quantum claim: TLS ends at Traefik, everything here is classical.
- **The Subsonic API cannot sit behind SSO.** Subsonic apps authenticate with a username and a password (or a salted token, or since 0.65.0 an OpenSubsonic API key) on every request; none of them can follow an Authentik login page. `/rest/` is therefore always reachable with Navidrome's own credentials. SSO protects the web UI only.
- **External auth is a trust relationship.** With SSO on, Navidrome signs in whoever the user header names, as long as the request comes from a trusted source. The role trusts only the Traefik network and strips a client-sent copy of the header on every router, but any other container attached to `cloud-public-<env>` could still send the header straight to Navidrome. See "Residual risk".

## Sign-in, SSO and phone apps

Two routers on one host, both to `navidrome:4533`:

| Router | Rule | Middlewares |
|---|---|---|
| `sktunes[-env]-api` | `Host && PathPrefix(/rest/)` (plus `/share/` with `ENABLE_SHARING`) | `[strip],API_MIDDLEWARES`, **never** the SSO middleware |
| `sktunes[-env]` | `Host` (everything else: web UI, Navidrome's own `/api/`, `/auth/`) | `[strip],TRAEFIK_MIDDLEWARES[,SSO_MIDDLEWARE]` |

`[strip]` is the `sktunes[-env]-strip-user` headers middleware, present only when external auth is on (below).

**`SSO_MIDDLEWARE` unset (the default): no SSO.** Navidrome's own accounts, on the web UI and in the apps. Navidrome rate-limits logins (`AuthRequestLimit`, 5 per window by default); on an instance running sksec put `crowdsec-bouncer@file` in front (`TRAEFIK_MIDDLEWARES: "crowdsec-bouncer@file,default-no-error-pages@file"`; the `/rest/` chain derives from it).

**First admin.** Navidrome has no first-admin setting that does not print the password to its log (its `DevAutoCreateAdminPassword` does), so this role does not create one. On a fresh install without SSO the **first visitor** of `https://<host>/` creates the admin account: deploy, then open the page at once. The play says so on every deploy where it applies. Navidrome refuses `/auth/createAdmin` once any user exists.

**`SSO_MIDDLEWARE: authentik@file`: the web UI behind Authentik.** The `sktunes` router gets the forward-auth middleware last. With `EXTAUTH: true` (the default) the role also turns on Navidrome's external authentication (ExtAuth; in 0.65.0 the older `ReverseProxyWhitelist` and `ReverseProxyUserHeader` names are deprecated aliases):

- `ND_EXTAUTH_USERHEADER` = `EXTAUTH_USER_HEADER`, default `X-authentik-username`, the header skfenceha's `authentik@file` copies from the outpost's answer (`authResponseHeaders`).
- `ND_EXTAUTH_TRUSTEDSOURCES` = `EXTAUTH_TRUSTED_SOURCES`, default the `cloud-public-<env>` subnet (Traefik reaches the task from that overlay). The play refuses an empty list, anything that is not `address/prefix`, and any `/0`.
- The `sktunes[-env]-strip-user` middleware sets that header to an empty value, which makes Traefik **remove** it, first on both routers. On the UI router forward auth then sets the real one; on `/rest/` nothing sets it, so a forged header never reaches Navidrome.
- A user Navidrome has not seen is created on first sign-in with a random password; the **first user ever** becomes the Navidrome admin, so let the operator sign in first. To use a phone app, a person sets a Navidrome password (or creates an API key) in the web UI, then uses it in the app.
- Navidrome 0.65.0 ignores the header on cross-site requests (GHSA-3hm7-69hm-4hf2), so another website cannot ride a signed-in session.
- `EXTAUTH_LOGOUT_URL` (optional) sends "Log out" to Authentik's sign-out (`https://<authentik host>/outpost.goauthentik.io/sign_out` for a forward-auth provider).

`EXTAUTH: false` keeps the SSO gate in front of the web UI but trusts no header: people sign in twice (Authentik, then Navidrome).

Authentik needs a proxy provider in forward-auth mode covering the sktunes host (a domain-level provider already does) bound to the embedded outpost. Who may reach it is decided there and by `SSO_ACCESS` (below); a family instance typically wants `SSO_ACCESS: app-groups` with its own provider.

Guards (the deploy refuses, naming the keys): forward auth inside `TRAEFIK_MIDDLEWARES` (the `/rest/` chain derives from it) or inside `API_MIDDLEWARES`; a trusted-source list that is empty, malformed or contains a `/0`; a user header name that is not a plain header name.

**Verified locally (2026-12-03, Traefik v3.7.19 and Navidrome 0.65.0, same labels):** a request to `/rest/getUsers.view` carrying `X-authentik-username: admin` through the `-api` router was answered "missing parameter u" (the header was stripped); the same request sent straight to Navidrome from the trusted Traefik address was answered with the user list (what the strip prevents); a forged `mallory` header on the UI router reached Navidrome as the forward-auth user `alice`.

**Residual risk.** Any container on `cloud-public-<env>` can reach Navidrome directly from a trusted address and set the header. Narrow `EXTAUTH_TRUSTED_SOURCES` if the instance pins Traefik's addresses, or leave `EXTAUTH: false`.

## Music folder

`MUSIC_PATH` (required) is a host path bind-mounted read-only at `/music`. For skfetch's Lidarr dataset it is `<skfetch MEDIA_PATH>/media/music`, by default `/var/data/skfetch-<env>/media/music`. The play never creates it (the library belongs to whatever fills it) and warns when it does not exist; swarm will not start the task until it does.

- The folder must be readable by `RUN_AS` (default uid 4533): directories `r-x` and files `r--` for "other", or a group that includes the gid. Lidarr and most tools write `755`/`644`.
- A path outside `/var/data` is local disk: set `DATA_NODE` to the node that holds it.
- The file watcher does not see writes made on another NFS client, so Navidrome also rescans on `SCAN_SCHEDULE` (default `@every 1h`).

## Data, placement and backups

- `DATA_PATH` (default `/var/data/sktunes-<env>/data`) holds `navidrome.db` (SQLite in WAL mode), the cache and `navidrome.toml`. SQLite over NFS works for one writer on one node at a time (one replica, `stop-first`), but Navidrome's docs recommend local disk; for a large library put `DATA_PATH` on local disk with `DATA_NODE`.
- **Backups:** Navidrome's own scheduler (`ND_BACKUP_*`) runs the SQLite online backup inside the process that owns the database, so every file is a consistent copy, writes `BACKUP_PATH/navidrome_backup_<timestamp>.db` on `BACKUP_SCHEDULE` (default `0 3 * * *`) and keeps the newest `BACKUP_COUNT` (default 7). A sidecar like skgym's is deliberately not used: SQLite's WAL mode does not work across hosts, and a sidecar on another node reading the same file over NFS could copy a torn database. Restore is RB-SKTUNES-04.
- Only the database is backed up, not the music. `navidrome.toml` is rewritten from the vault on every deploy; a restore needs the same `PASSWORD_ENCRYPTION_KEY`.

With skbackup on the storage host:

```yaml
skbackup:
  copy:
    apps:
      - name: sktunes-prod
        newest: [{dir: backup, keep: 2}]
        dump: backup              # warn when no backup is fresher than dumps.max_age_hours
```

## Configuration (vault)

`sktunes:` in `optional/group_vars/<env>/sktunes-<env>-<domain dashed>-<cluster>_vault.yml`.

```yaml
sktunes:
  PASSWORD_ENCRYPTION_KEY: "<openssl rand -hex 32>"  # required, secret, 32+ chars of A-Z a-z 0-9 . _ ~ + / = -; never change it
  MUSIC_PATH: /var/data/skfetch-prod/media/music     # required, absolute host path, mounted read-only
  CLUSTERNAME: cluster1                     # default: inventory cluster_name
  DOMAIN: example.com                       # default: inventory domain
  CLOUDFLARED: false                        # true: default host is under DOMAIN, not CLUSTERNAME.DOMAIN
  HOSTNAME: ""                              # public host; default sktunes[-dev|-staging].<base domain>
  IMAGE: ""                                 # default below; must carry @sha256:
  RUN_AS: "4533:4533"                       # numeric uid:gid; owns DATA_PATH and BACKUP_PATH
  DATA_PATH: ""                             # default /var/data/sktunes-<env>/data
  BACKUP_PATH: ""                           # default /var/data/sktunes-<env>/backup
  DATA_NODE: ""                             # pin to this node (required with any path outside /var/data)
  PLACEMENT_CONSTRAINTS: []                 # default ["node.role == worker"]
  TRAEFIK_MIDDLEWARES: ""                   # web UI chain, default default-no-error-pages@file
  API_MIDDLEWARES: ""                       # /rest/ chain, default TRAEFIK_MIDDLEWARES without error pages
  SSO_MIDDLEWARE: ""                        # e.g. authentik@file: forward auth on the web UI only. Default none
  EXTAUTH: true                             # with SSO_MIDDLEWARE: Navidrome trusts the forward-auth user header
  EXTAUTH_USER_HEADER: ""                   # default X-authentik-username
  EXTAUTH_TRUSTED_SOURCES: ""               # default the cloud-public-<env> subnet; never a /0
  EXTAUTH_LOGOUT_URL: ""                    # e.g. https://sso.example.com/outpost.goauthentik.io/sign_out
  TLS_OPTIONS: ""                           # default "none" = no tls.options label
  ENABLE_SHARING: false                     # Navidrome public share links; true also routes /share/ outside SSO
  SCAN_SCHEDULE: ""                         # default "@every 1h"
  INSIGHTS: false                           # Navidrome's anonymous usage statistics
  LOG_LEVEL: ""                             # default info
  TZ: UTC
  extra_env: {}                             # any other ND_* variable, verbatim into sktunes.env
  HEALTH_CHECK_INTERVAL: 30s
  HEALTH_CHECK_TIMEOUT: 10s
  HEALTH_CHECK_RETRIES: 3
  HEALTH_CHECK_START_PERIOD: 60s
  CPUS: "1.00"
  MEMORY_LIMIT: 512M
  MEMORY_RESERVATION: 96M
  BACKUP_ENABLED: true
  BACKUP_SCHEDULE: ""                       # cron, default "0 3 * * *"
  BACKUP_COUNT: 7                           # backups kept
  AUTHENTIK_TILE: true                      # portal tile (bookmark)
  AUTHENTIK_TILE_SLUG: sktunes
  AUTHENTIK_TILE_NAME: SKTunes
  AUTHENTIK_TILE_GROUP: ""                  # deprecated single group, kept as an extra binding
  AUTHENTIK_TILE_ICON: "fa://fa-music"
  AUTHENTIK_TILE_OPEN_IN_NEW_TAB: true
  AUTHENTIK_TILE_DESCRIPTION: ""
  SSO_ACCESS: admin-only                    # who sees the tile: admin-only | app-groups | any-account | public
```

Default image: `deluan/navidrome:0.65.0@sha256:9e53a54a...` (full digest in the playbooks; Navidrome now also publishes the same digest as `navidrome/navidrome`). Networks: override with the flat per-env `sktunes_<env>_networks` list.

Deliberately not exposed: `ND_MUSICFOLDER`, `ND_DATAFOLDER`, `ND_PORT` (fixed by the stack), `ND_BASEURL` (served at the host root), Navidrome's Jellyfin-compatible API (off upstream by default; enabling it through `extra_env` would put its paths behind the UI router's SSO, which its clients cannot pass).

## Files on the manager

| Path | Mode |
|---|---|
| `/var/data/config/sktunes-<env>/sktunes.env` | `0600` root |
| `/var/data/config/sktunes-<env>/sktunes.sh.env` | `0640` root |
| `/var/data/config/sktunes-<env>/sktunes.yml` (+ `docker-compose.yml` link) | `0644` |
| `/var/data/sktunes-<env>/deploy` (+ `/var/data/deploy_sktunes-<env>` link) | `0755` |
| `<DATA_PATH>/` and `<BACKUP_PATH>/` | `0700` `RUN_AS` |
| `<DATA_PATH>/navidrome.toml` | `0600` `RUN_AS` |

## Networks

| Network | Subnet |
|---|---|
| `sktunes-prod` / `-staging` / `-dev` | `172.16.84.0/24` / `172.16.85.0/24` / `172.16.86.0/24` |
| `cloud-public-<env>` | framework-shared Traefik network (also the default ExtAuth trusted source) |

## Screenshots

![Album page with the player bar, local test instance](../../../../docs/decisions/img/sktunes/player.webp)

*Our local test instance, `deluan/navidrome:0.65.0`, generated sample music: an album page with a track playing.*

## Related projects / See also

- ⬆️ **Depends on:** [skfence / skfenceha](../../../../docs/v1-service-catalog.md#skfence), the Traefik ingress; [sksso](../../../../docs/v1-service-catalog.md#sksso), Authentik, for `SSO_MIDDLEWARE` and the portal tile.
- ⬅️ **Fed by:** [skfetch](../skfetch/README.md), whose Lidarr fills the music dataset `MUSIC_PATH` usually points at (read-only here).
- ↔️ **Sibling:** [skstream](../skstream/README.md) (Plex) and the planned skcinema (Jellyfin) serve film and TV; sktunes is music only, for Subsonic apps.
- ↔️ **Sibling:** [skgym](../skgym/README.md), the same split (app API outside forward auth, web shell behind it) for a different app.
- 📐 **Standards:** [sk-standards](https://github.com/smilinTux/sk-standards): [SK_REPO_DOC_STANDARD](https://github.com/smilinTux/sk-standards/blob/main/standards/SK_REPO_DOC_STANDARD.md), [APPLICATION_ACCESS_SSO_STANDARD](https://github.com/smilinTux/sk-standards/blob/main/standards/APPLICATION_ACCESS_SSO_STANDARD.md).

*License: this role is part of the framework and carries the framework license (AGPL-3.0). Navidrome is GPL-3.0 and is referenced by image only: nothing from it is vendored.*
