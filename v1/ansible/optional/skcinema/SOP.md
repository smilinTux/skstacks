# skcinema: Standard Operating Procedures

Deploys and operates [Jellyfin](https://github.com/jellyfin/jellyfin) (GPL-2.0) on the swarm: an open source media server that reads an instance's existing media libraries read-only and streams them to Jellyfin accounts on TVs, phones, desktops and browsers. Called by: the operator (deploys), skbackup (picks up the archives). Companion: [README.md](./README.md) (what it is, the sign-in model, every knob). Why Jellyfin: [decision record](../../../../docs/decisions/skcinema.md).

Placeholders: `<host>`, `<env>`, `<cluster>`, `<domain>`, `<node>`; real names live in the instance repo.

## 1. Overview

**Purpose.** Give a household or small organisation an open media server with no outside account, no paywall and native apps, over the media the estate already holds.

**Scope, what it owns.** The `jellyfin` service and its `/config` (settings, users, SQLite database, plugins, metadata) and `/cache`; the `backup` sidecar and its archives; the Traefik routers for the host; a portal tile in Authentik.

**What it explicitly does NOT do.**

- It does not fetch media. skfetch (Sonarr, Radarr, Lidarr) and skstream (Real-Debrid) do; skcinema only reads their output, read-only.
- It does not replace skstream's Plex. Both can serve the same files.
- It does not back up media. Media lives on its own dataset with its own backup policy (skfetch's `MEDIA_PATH`).
- It does not transcode on a GPU (README "Transcoding").
- It does not provision Jellyfin accounts, LDAP or plugins. The wizard and the runbooks below do.

**Service management (ITIL operating model).** This SOP follows [`ITIL_AND_RUNBOOK_OPERATING_MODEL_STANDARD`](https://github.com/smilinTux/sk-standards/blob/main/standards/ITIL_AND_RUNBOOK_OPERATING_MODEL_STANDARD.md): the runbooks in Appendix A are definition, not state. A step that changes a running service names its change class and whether it can be undone. Incidents and follow-ups are recorded in the instance's ITIL and GTD stores, never in this repo.

## 2. Architecture

```mermaid
flowchart LR
  subgraph clients[Clients]
    app[TV, phone and desktop apps<br/>Jellyfin account + token]
    web[Browser]
  end
  subgraph edge[skfence / skfenceha Traefik]
    main["router skcinema[-env]<br/>Host, no forward auth<br/>(SSO only during first run)"]
    webr["router skcinema[-env]-web<br/>PathPrefix /web + SSO_MIDDLEWARE<br/>(only with WEB_SSO)"]
  end
  sso[sksso Authentik<br/>forward auth, optional LDAP outpost]
  subgraph stack["stack skcinema-&lt;env&gt;"]
    jf["jellyfin :8096<br/>1 replica, RUN_AS 1000:1000"]
    bk["backup sidecar<br/>skcinema-backup loop"]
  end
  cfg[("CONFIG_PATH /config<br/>SQLite, settings, metadata")]
  cache[("CACHE_PATH /cache<br/>images, transcodes")]
  media[("MEDIA_LIBRARIES<br/>read-only at /media/&lt;name&gt;")]
  arch[("BACKUP_PATH<br/>skcinema-*.tar.gz")]
  skb[skbackup]

  app --> main --> jf
  web --> webr --> jf
  web --> main
  webr -. forward auth .-> sso
  jf -. optional LDAP login .-> sso
  jf --- cfg
  jf --- cache
  jf --- media
  bk -- reads, ro --> cfg
  bk --> arch --> skb
```

Request path: a client resolves `skcinema[-env].<cluster>.<domain>`, Traefik terminates TLS and forwards to the `jellyfin` task on `cloud-public-<env>`. With `WEB_SSO`, `/web/...` matches the longer `-web` rule first and needs an Authentik session; every other path (the API the apps use, `/socket`, images, streams) takes the main router.

First-run gate: the deploy slurps `<CONFIG_PATH>/config/system.xml` before rendering. Until it says `IsStartupWizardCompleted` is `true`, the main router carries `SSO_MIDDLEWARE` too (unless `FIRST_RUN_ACCESS: open`).

Placement: one replica; `PLACEMENT_CONSTRAINTS` (default worker nodes) plus `node.hostname == DATA_NODE` when set. The backup sidecar follows the same constraints so it sees the same `/config`.

## 3. Build

Nothing to build. The role runs the official `jellyfin/jellyfin` image pinned by tag and digest. To move to a new release:

```bash
# latest stable tag and its manifest-list digest
gh api repos/jellyfin/jellyfin/releases/latest --jq .tag_name
curl -s https://hub.docker.com/v2/repositories/jellyfin/jellyfin/tags/<version> | jq -r .digest
```

Update `skc_default_image` in the three `deploy_skcinema-<env>.yml`, the two literals in `src/config/skcinema/skcinema.yml.j2`, and `IMAGE` in `v1/tests/test_skcinema_render.py`; read the release notes for database migrations and plugin breakage.

## 4. Test

```bash
# Role render tests: real Ansible with a fake vault; the steady-state router has no SSO,
# WEB_SSO adds a /web-only router, the first-run gate, read-only libraries, the guards
python -m pytest -q v1/tests/test_skcinema_render.py

# Render gate for this service (all envs, base and "set" passes)
python v1/tests/render/render_playbooks.py --service skcinema

# Repo-wide gates this role must keep passing
python -m pytest -q v1/tests
python v1/tests/render/render_playbooks.py
python v1/scripts/networks_registry.py --check
```

Local smoke run (plain docker, never a swarm, never production data):

```bash
docker run -d --name skcinema-local --user 1000:1000 -p 127.0.0.1:18102:8096 \
  -v "$PWD/config:/config" -v "$PWD/cache:/cache" -v "$PWD/media:/media/movies:ro" \
  jellyfin/jellyfin:12.4@sha256:fea863d0cd9ec445985d9c75fc6ed64e38a1d2766cf0c250a33d553f4fc1b771
# backup script against it
docker run --rm -v "$PWD/config:/config:ro" -v "$PWD/backup:/backup" \
  -v "$PWD/v1/ansible/optional/skcinema/src/skcinema/skcinema-backup:/usr/local/bin/skcinema-backup:ro" \
  --entrypoint /bin/sh <same image> /usr/local/bin/skcinema-backup once
docker rm -f skcinema-local
```

## 5. Release / Deploy

```bash
ansible-playbook -i envs/<env>/inventory.ini \
  framework/v1/ansible/optional/skcinema/deploy_skcinema-<env>.yml \
  -e target_manager_group=swarm_managers \
  --vault-password-file <vault pass file>
```

What the play does, in order: loads the vault, validates `MEDIA_LIBRARIES` and every knob, resolves the host, refuses forward auth in the main chain, creates config/cache (owned by `RUN_AS`) and backup (root only) directories, checks each library source exists, reads the wizard state, renders env, compose and deploy script, creates the overlay networks, pre-pulls the image, runs `docker stack deploy --prune`, restarts `jellyfin` only when its env file changed (never on a first install), and writes the portal tile.

**First deploy** (change class: standard, reversible by `docker stack rm skcinema-<env>`):

1. Deploy. The log says "FIRST RUN: the whole host is behind authentik@file".
2. Open `https://<host>/` in a browser, pass Authentik, finish the wizard: admin user with a long password, metadata language, libraries from `/media/<name>`, leave "Allow remote connections" on.
3. Dashboard, Networking: set **Known proxies** to the `cloud-public-<env>` subnet (prod `172.16.200.0/24`, staging `172.16.201.0/24`, dev `172.16.202.0/24`, or the instance's override). Without it Jellyfin ignores `X-Forwarded-For`, every client looks like the Traefik task, and remote bitrate limits do not apply.
4. Rerun the deploy with no change: the log now says "API and apps on Jellyfin accounts".
5. Sign in from a phone app to confirm no Authentik page appears.

**Redeploy** (standard): same command. The play never removes `/config`, `/cache` or archives; `--prune` only removes services this compose no longer defines.

**Rollback**: set `IMAGE` to the previous digest **and** restore the archive taken before the upgrade (RB-SKCINEMA-02); a newer database does not open in an older Jellyfin.

## 6. Configuration / Usage

Every knob is in README "Configuration (vault)". Usage notes:

- **Libraries.** Add, remove or rename an entry in `MEDIA_LIBRARIES` and redeploy; then add or remove the `/media/<name>` path in Dashboard, Libraries. Removing a mount without removing it from the library makes Jellyfin mark those items missing; it does not delete files (the mount is read-only anyway).
- **skstream's mount.** `source: /var/data/skstream-<env>/zurg/mnt` with `propagation: rslave` and `DATA_NODE` set to skstream's `MEDIA_NODE` (the FUSE mount exists only there).
- **Users.** One Jellyfin account per person (Dashboard, Users), with library access per user and, for children, parental ratings. Quick Connect (Dashboard, General) lets a TV sign in with a six-digit code from a phone that is already signed in.
- **Tile audience.** `SSO_ACCESS: app-groups` shows the portal tile to `app-skcinema-users`; it does not create Jellyfin accounts.
- **Discovery.** UDP client discovery (7359) and DLNA do not cross the swarm overlay; apps connect by URL.

## 7. API / Reference

| Endpoint | Auth | Use |
|---|---|---|
| `GET /health` | none | liveness (`Healthy`, or `Degraded` while busy) |
| `GET /System/Info/Public` | none | version, `StartupWizardCompleted` |
| `POST /Users/AuthenticateByName` | none | app sign-in, returns a token |
| `/QuickConnect/*` | none or token | device sign-in by code |
| `/socket` | token | websocket for remote control and live updates |
| everything else | token in `Authorization: MediaBrowser ... Token="..."` | the API ([OpenAPI](https://api.jellyfin.org/)) |

Since 12.0 the legacy `X-Emby-Authorization` header and the `/emby/` and `/mediabrowser/` route prefixes are gone; very old third-party clients stop working.

Ports and paths: container `8096/tcp` only. `/config/config/system.xml` (wizard flag, server settings), `/config/config/network.xml` (known proxies), `/config/data/jellyfin.db` (database), `/config/metadata/` (downloaded images and NFO data), `/config/plugins/`.

## 8. Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| Phone or TV app cannot connect, browser works | an Authentik middleware on the main router (instance edited labels by hand), or first-run gate still up | rerun the deploy; check the log line "skcinema access" |
| Deploy says FIRST RUN although the wizard was done | `system.xml` unreadable from the manager (local `CONFIG_PATH` without `DATA_NODE` is refused, but a wrong `DATA_NODE` reads the wrong node) | check `DATA_NODE`, `cat <CONFIG_PATH>/config/system.xml` there |
| Deploy fails "sources are not directories" | typo in `MEDIA_LIBRARIES`, dataset not mounted, FUSE mount down | mount or fix the path; the deploy never creates it |
| Service at 0/1, "bind source path does not exist" | a library source vanished after deploy (unmounted dataset) | mount it back; `docker service ps skcinema-<env>_jellyfin --no-trunc` |
| Library empty, files visible on the host | `RUN_AS` cannot read them | `ls -ln` the media; match `RUN_AS` to the owner or grant read |
| "database is locked", slow UI | `CONFIG_PATH` on NFS under load | move config and cache to local disk with `DATA_NODE` (RB-SKCINEMA-05) |
| All clients show the same IP, remote limits ignored | Known proxies not set | SOP §5 first deploy, step 3 |
| Playback stutters, CPU at the limit | software transcoding | raise `CPUS`, pick direct-play friendly formats, lower client quality |
| JSON error bodies replaced by an HTML page | `TRAEFIK_MIDDLEWARES` set to a chain with `error-pages` | use `default-no-error-pages@file` or a chain without error pages |
| Backup log "database never held still" | a scan writing the whole time | normal during a big scan; the next run retries; set `BACKUP_START_DELAY` and `BACKUP_FREQUENCY` to land outside scans |

Logs: `docker service logs skcinema-<env>_jellyfin`, `/config/log/` inside the config path, `docker service logs skcinema-<env>_backup`.

## 9. Maturity-tier + Version reference

| Item | Value |
|---|---|
| Maturity | new role, rendered and unit tested; image, wizard, library scan, backup and restore exercised on a local docker run; not yet deployed on a swarm |
| Jellyfin | `12.4` (released 2026-10-26), `jellyfin/jellyfin:12.4@sha256:fea863d0cd9ec445985d9c75fc6ed64e38a1d2766cf0c250a33d553f4fc1b771` |
| LDAP plugin (optional) | `v24` (2026-09-08, targets 12.0) |
| Subnets | `skcinema-prod` 172.16.75.0/24, `-staging` .76, `-dev` .77 |
| Tests | `v1/tests/test_skcinema_render.py`, render gate vars `v1/tests/render/vars/skcinema.*` |

## Appendix A: Runbooks (ITIL operating model)

### RB-SKCINEMA-01: Take a backup now

Class: standard, no service impact.

```bash
docker exec "$(docker ps -q -f name=skcinema-<env>_backup)" /bin/sh /usr/local/bin/skcinema-backup once
ls -l /var/data/skcinema-<env>/backup/
```

Run it on the node where the backup task runs (`docker service ps skcinema-<env>_backup`).

### RB-SKCINEMA-02: Restore from an archive

Class: normal change (service down for minutes; replaces the current config). Not reversible except by restoring another archive, so take RB-SKCINEMA-01 first if the current state matters.

```bash
docker service scale skcinema-<env>_jellyfin=0
cd <CONFIG_PATH> && mkdir ../config.before-restore && mv ./* ../config.before-restore/
tar -xzf /var/data/skcinema-<env>/backup/skcinema-<stamp>.tar.gz -C <CONFIG_PATH>
chown -R <RUN_AS uid>:<RUN_AS gid> <CONFIG_PATH>
docker service scale skcinema-<env>_jellyfin=1
curl -s https://<host>/System/Info/Public   # StartupWizardCompleted: true
```

Remove `config.before-restore` once the restored server is checked. The archive never holds media or `/cache`; Jellyfin refills the cache on demand.

### RB-SKCINEMA-03: Upgrade Jellyfin

Class: normal change; reversible only with the archive from step 1.

1. RB-SKCINEMA-01.
2. Read the release notes (database migrations, removed APIs, plugin compatibility).
3. Set `IMAGE` in the vault (or take a framework release with the new pin) and deploy.
4. Watch `docker service logs -f skcinema-<env>_jellyfin` until migrations finish; check `/System/Info/Public`.
5. Update third-party plugins from Dashboard, Plugins.

### RB-SKCINEMA-04: Sign in with Authentik accounts (LDAP plugin)

Class: normal change (changes who can sign in). Reversible: disable the plugin.

1. In Authentik: create an LDAP provider and application (for example `jellyfin-ldap`) with a dedicated bind account allowed to search, and an LDAP outpost reachable from the `jellyfin` task (an outpost on the `skcinema-<env>` network, or the address of an existing one).
2. In Jellyfin: Dashboard, Plugins, Catalog, install **LDAP Authentication**, restart.
3. Configure it: server and port of the outpost, base DN, bind user and password, search filter limited to the Authentik group that may watch (for example `(memberOf=cn=app-skcinema-users,...)`), admin filter for the admin group, "Enable user creation".
4. Sign in from a phone app with an Authentik username and password. Keep the local admin account as a break-glass login.

OIDC through a fork of the archived `9p4/jellyfin-plugin-sso` is possible but browser-only and unmaintained upstream; it is not this role's recommendation.

### RB-SKCINEMA-05: Move config and cache to local disk

Class: normal change; reversible by moving back.

1. Pick the node (`<node>`, SSD), RB-SKCINEMA-01.
2. `docker service scale skcinema-<env>_jellyfin=0`.
3. On `<node>`: `rsync -aHAX /var/data/skcinema-<env>/config/ /var/lib/skcinema-<env>/config/` (cache can start empty).
4. Vault: `CONFIG_PATH: /var/lib/skcinema-<env>/config`, `CACHE_PATH: /var/lib/skcinema-<env>/cache`, `DATA_NODE: <node>`; keep `BACKUP_PATH` on `/var/data`.
5. Deploy; check the server; remove the old config dir later.

### RB-SKCINEMA-06: Reset a forgotten admin password

Class: standard. Jellyfin's "Forgot Password" writes a PIN file into `/config` when used from the local network; through Traefik a request is not local. Instead sign in as another admin and reset it in Dashboard, Users, or restore the last archive taken before the loss (RB-SKCINEMA-02).
