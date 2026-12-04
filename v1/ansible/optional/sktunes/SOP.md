# sktunes: Standard Operating Procedures

Deploys and operates [Navidrome](https://www.navidrome.org/) (GPL-3.0) on the swarm: a music server with a web player and the Subsonic and OpenSubsonic API for phone and desktop apps. Called by: the operator (deploys, restores) and the people of the estate (listening). Companion: [README.md](./README.md) (what it is, the router split, the vault keys).

Placeholders: `<host>`, `<env>`, `<instance>`, `<cluster>`, `<domain>`; real names live in the instance repo.

## 1. Overview

**Purpose.** Stream an estate's own music library to browsers and to the Subsonic apps people already have on their phones, from a single small container, with the library mounted read-only.

**Scope, what it owns.** One `navidrome` service (one replica), its SQLite database and cache under `DATA_PATH`, the scheduled database backups under `BACKUP_PATH`, `navidrome.toml` (the password encryption key), two Traefik routers and, with SSO, one header-strip middleware.

**What it explicitly does NOT do.**

- It does not fetch, tag or write music. `MUSIC_PATH` is read-only; skfetch's Lidarr (or any other tool) fills it.
- It does not back up the music, only Navidrome's database.
- It does not put the Subsonic API behind SSO, ever (README "Sign-in, SSO and phone apps").
- It does not create the first admin (Navidrome's only switch for that prints the password to the log). RB-SKTUNES-01.

**Service management (ITIL operating model).** This SOP follows [`ITIL_AND_RUNBOOK_OPERATING_MODEL_STANDARD`](https://github.com/smilinTux/sk-standards/blob/main/standards/ITIL_AND_RUNBOOK_OPERATING_MODEL_STANDARD.md): runbooks are definition in git; incidents and changes are recorded in the ITIL and GTD stores, never here.

## 2. Architecture

System view:

```mermaid
flowchart TD
    phone([Subsonic apps]) -->|"https Host + /rest/"| api["router sktunes[-env]-api<br/>strip-user, API_MIDDLEWARES<br/>(never SSO)"]
    browser([Browser]) -->|"https Host"| ui["router sktunes[-env]<br/>strip-user, TRAEFIK_MIDDLEWARES,<br/>SSO_MIDDLEWARE"]
    ui -->|"forward auth"| ak["Authentik outpost<br/>(sksso)"]
    ak -->|"200 + X-authentik-username"| ui
    api --> nd["navidrome :4533<br/>1 replica, stop-first, RUN_AS"]
    ui --> nd
    nd --> data[("DATA_PATH: navidrome.db (WAL),<br/>cache, navidrome.toml")]
    nd -->|"read-only"| music[("MUSIC_PATH")]
    nd -->|"ND_BACKUP_SCHEDULE"| bk[("BACKUP_PATH: navidrome_backup_*.db,<br/>newest BACKUP_COUNT kept")]
```

`strip-user` exists only when external auth is on (SSO_MIDDLEWARE set and `EXTAUTH: true`). It removes any client-sent `X-authentik-username` (an empty `customrequestheaders` value deletes the header). On the UI router forward auth then sets the real header; Navidrome trusts it only from `EXTAUTH_TRUSTED_SOURCES` (default the `cloud-public-<env>` subnet).

SSO request flow:

```mermaid
sequenceDiagram
    autonumber
    participant B as Browser
    participant T as Traefik
    participant A as Authentik outpost
    participant N as Navidrome
    B->>T: GET / (maybe with a forged X-authentik-username)
    T->>T: strip-user removes the header
    T->>A: forward auth
    A-->>T: 200, X-authentik-username: alice
    T->>N: GET / with X-authentik-username: alice (from the Traefik network)
    N->>N: ExtAuth: trusted source, user alice (created on first sign-in)
    N-->>B: the web app, signed in as alice
    Note over B,N: /rest/ skips forward auth: strip-user removes the header, Navidrome checks the app's own credentials
```

Backup and restore:

```mermaid
flowchart LR
    sched["ND_BACKUP_SCHEDULE<br/>(in the navidrome process)"] -->|"SQLite online backup"| file["BACKUP_PATH/navidrome_backup_<ts>.db"]
    file -->|"prune to BACKUP_COUNT"| file
    file -->|"skbackup copy (tier 2)"| store[("storage host")]
    file -->|"RB-SKTUNES-04: scale 0,<br/>navidrome backup restore,<br/>scale 1"| db[("navidrome.db")]
```

**Start here:**

- [`deploy_sktunes-<env>.yml`](./): the deploy and its fail-closed guards.
- [`src/config/sktunes/sktunes.yml.j2`](./src/config/sktunes/sktunes.yml.j2): the stack and the routers.
- [`src/config/sktunes/sktunes.env.j2`](./src/config/sktunes/sktunes.env.j2): the `ND_*` settings.
- [`src/sktunes/deploy.j2`](./src/sktunes/deploy.j2): the deploy script.
- [`probe.yml`](./probe.yml): the post-deploy probe.

## 3. Build

Nothing is built: this role deploys the upstream image by tag and digest. "Build" means rendering the templates from the vault:

```bash
ansible-playbook -i envs/<env>/inventory.ini \
  framework/v1/ansible/optional/sktunes/deploy_sktunes-<env>.yml \
  -e target_manager_group=swarm_managers \
  --vault-password-file ~/.vault_pass_env/.<instance>_<env>_vault_pass \
  --check --diff
```

## 4. Test

```bash
# The deploy through real Ansible: defaults, SSO on and off, every knob set,
# knob-off paths, and every refusal (key, music path, image pin, forward auth
# in a chain, trusted sources, RUN_AS, local paths without DATA_NODE)
python -m pytest -q v1/tests/test_sktunes_render.py

# /rest/ is in the error-pages machine-path guard
python -m pytest -q v1/tests/test_error_pages_api_paths.py -k sktunes

# Repo-wide gates this role must also keep passing
python -m pytest -q v1/tests
python v1/tests/render/render_playbooks.py --service sktunes
python v1/scripts/networks_registry.py --check
```

The header strip and ExtAuth were also checked by hand against a real Traefik v3.7.19 and Navidrome 0.65.0 with the same labels (README "Verified locally"). The framework has no lab-cluster harness stage for sktunes yet.

## 5. Release / Deploy

```bash
ansible-playbook -i envs/prod/inventory.ini \
  framework/v1/ansible/optional/sktunes/deploy_sktunes-prod.yml \
  -e target_manager_group=swarm_managers \
  --vault-password-file ~/.vault_pass_env/.<instance>_prod_vault_pass
```

The play: checks the vault (key, music path, image pin, host, header name, RUN_AS, chains, local paths, trusted sources), creates the directories (data and backup owned by `RUN_AS`, `0700`), warns when `MUSIC_PATH` is missing, writes `navidrome.toml` (`no_log`), renders the env and compose files, ensures the networks, pre-pulls the image, deploys stack `sktunes-<env>` and restarts Navidrome when the env file or `navidrome.toml` changed (neither changes the service spec by itself), then reports the sign-in mode and creates the portal tile.

**Backups.** Navidrome writes them itself (README "Data, placement and backups"). Add the skbackup entry from the README so the storage host copies `BACKUP_PATH` and alerts when no backup is fresh.

**Rollback.** An image downgrade is a restore, not an image swap: Navidrome migrates its schema on start (`probe.yml` marks it `schema_changing`). RB-SKTUNES-05.

## 6. Configuration / Usage

The full key list with defaults is README "Configuration (vault)". The keys that change behavior most:

| Key | Default | Effect |
|---|---|---|
| `PASSWORD_ENCRYPTION_KEY` | required | Encrypts stored passwords. Never change it once users exist (RB-SKTUNES-06). |
| `MUSIC_PATH` | required | Host path mounted read-only at `/music`. Must be readable by `RUN_AS`. |
| `RUN_AS` | `4533:4533` | uid:gid Navidrome runs as; owns the data and backup dirs. `0:0` runs as root and turns `ND_ENFORCENONROOTUSER` off. |
| `SSO_MIDDLEWARE` | none | Forward auth on the web UI router only. |
| `EXTAUTH` | `true` | With SSO: Navidrome trusts the forward-auth user header (from the Traefik network only). |
| `EXTAUTH_TRUSTED_SOURCES` | `cloud-public-<env>` subnet | CIDR list; never `/0`. |
| `ENABLE_SHARING` | `false` | Navidrome share links; `true` routes `/share/` outside SSO too. |
| `SCAN_SCHEDULE` | `@every 1h` | Periodic rescan (the watcher misses writes from other NFS clients). |
| `BACKUP_SCHEDULE`, `BACKUP_COUNT` | `0 3 * * *`, `7` | Navidrome's own consistent SQLite backups. |
| `DATA_NODE` | none | Pins the task; required when any path is outside `/var/data`. |

**Connecting a phone app** (RB-SKTUNES-03): server `https://<host>`, the person's Navidrome username and password (or, with OpenSubsonic clients, an API key from the web UI). With SSO and ExtAuth the person first signs in to the web UI once (that creates the account), then sets a Navidrome password under their profile.

## 7. API / Reference

| Path | Router | Auth |
|---|---|---|
| `/rest/*` | `-api` | Subsonic: `u` + `p`, `u` + `t` + `s`, or an OpenSubsonic API key. Never SSO. |
| `/share/*` | `-api` (only with `ENABLE_SHARING`) | Public share links. |
| `/ping` | main | none (health; Traefik's service health check and the swarm healthcheck) |
| `/app/`, `/api/*`, `/auth/*` | main | Navidrome session, behind `SSO_MIDDLEWARE` when set |

Upstream references: [configuration options](https://www.navidrome.org/docs/usage/configuration-options/), [external authentication](https://www.navidrome.org/docs/usage/integration/authentication/), [backup](https://www.navidrome.org/docs/usage/admin/backup/), [security considerations](https://www.navidrome.org/docs/usage/admin/security/), [OpenSubsonic](https://opensubsonic.github.io/).

## 8. Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| Deploy says `navidrome not converged`, task error `bind source path does not exist` | `MUSIC_PATH` (or a local `DATA_PATH`) missing on the node | Create or mount it, or fix `MUSIC_PATH`/`DATA_NODE`; RB-SKTUNES-08 |
| Log: `EnforceNonRootUser is enabled but Navidrome is running as root` | `user:` dropped by a hand edit | Redeploy; `RUN_AS` sets it |
| Log: `Password Encryption Key changed! Users won't be able to login!` | `PASSWORD_ENCRYPTION_KEY` differs from the one the database was encrypted with | Put the old key back; RB-SKTUNES-06 |
| Navidrome cannot open `navidrome.db` (permission denied) after a `RUN_AS` change | Files inside `DATA_PATH` still belong to the old uid | RB-SKTUNES-07 |
| Library empty, scan finds 0 files | `MUSIC_PATH` not readable by `RUN_AS`, or wrong path | RB-SKTUNES-08 |
| Phone app: "wrong username or password" with SSO on | The account was created by ExtAuth with a random password | Set a Navidrome password in the web UI (RB-SKTUNES-03) |
| Phone app gets an HTML login page | `/rest/` behind forward auth (a hand-edited label) | Redeploy; the play refuses forward auth in either chain |
| Web UI signs in as nobody with SSO on | `EXTAUTH_TRUSTED_SOURCES` does not cover Traefik's address, or the header name differs | Check the Navidrome log line `IP is not whitelisted for external authentication`; fix the key |

## 9. Maturity-tier + Version reference

- **Maturity tier:** `T0, Classical`. TLS at Traefik; Navidrome's own reversible password encryption keyed by `PASSWORD_ENCRYPTION_KEY`. No post-quantum claim.
- **Crypto component status:** not a crypto component under `SK_REPO_DOC_STANDARD`; it operates an upstream app's storage encryption and implements no protocol.
- **Version phase:** framework `v1` tree; ships with the framework release (see [CHANGELOG.md](../../../../CHANGELOG.md)). Pinned upstream image: Navidrome `0.65.0` (`deluan/navidrome:0.65.0@sha256:9e53a54af883627d7c4ca54a7a11c804e4b89844544eb715656fa93badce0ce4`).

## Appendix A: Runbooks (ITIL operating model)

Each runbook names its class, whether it can be undone and its blast radius.

### RB-SKTUNES-01: First install and the first admin

| | |
|---|---|
| Class | `standard change` |
| Reversible | Yes: remove the stack and the data dir. |
| Blast radius | The new instance only. |

1. Vault: `PASSWORD_ENCRYPTION_KEY` (`openssl rand -hex 32`) and `MUSIC_PATH`.
2. Deploy. Without SSO the play prints that the first visitor creates the admin: open `https://<host>/` immediately and create it. With SSO and ExtAuth, sign in through Authentik first: the first user ever becomes the Navidrome admin.
3. Verify: `curl -s 'https://<host>/rest/ping.view?f=json'` answers a Subsonic `failed` body with code 10 (proves `/rest/` reaches Navidrome without SSO), and the web UI lists the library after the first scan.

### RB-SKTUNES-02: Turn SSO on for the web UI

| | |
|---|---|
| Class | `normal change` (sign-in changes for every user) |
| Reversible | Yes: unset `SSO_MIDDLEWARE`, redeploy. |
| Blast radius | Web UI sign-in; `/rest/` is untouched. |

1. In Authentik, make sure a forward-auth proxy provider covers the sktunes host and is bound to the embedded outpost; decide who may reach it (`SSO_ACCESS`).
2. Vault: `SSO_MIDDLEWARE: authentik@file` (keep `EXTAUTH: true` unless people should sign in twice). Optional `EXTAUTH_LOGOUT_URL`.
3. Make sure the Authentik usernames equal the existing Navidrome usernames, or the people get new, empty accounts.
4. Deploy; the play reports `sktunes auth: sso (...)`. Verify: a private window reaches Authentik first; a request to `/rest/ping.view` with a forged `X-authentik-username` header and no credentials still answers code 10.

### RB-SKTUNES-03: Connect a phone or desktop app

| | |
|---|---|
| Class | `standard change` |
| Reversible | Yes: remove the server in the app, or revoke the API key. |
| Blast radius | One user. |

1. In the web UI, under the user's profile, set a Navidrome password (accounts created by ExtAuth have a random one), or create an OpenSubsonic API key for clients that support it.
2. In the app: server `https://<host>`, the username, the password or key.
3. Verify: the app lists albums and plays a track.

### RB-SKTUNES-04: Back up and restore the database

| | |
|---|---|
| Class | `standard change` (backup); `normal change` (restore over a live database) |
| Reversible | Backup: yes. Restore: keep the replaced file until verified. |
| Blast radius | Users, playlists, play counts, favourites, ratings; never the music. |

1. Manual backup (on the node running the task): `docker exec $(docker ps -qf name=sktunes-<env>_navidrome) /app/navidrome backup create`. It runs the same SQLite online backup as the schedule.
2. Restore: `docker service scale sktunes-<env>_navidrome=0`; copy `<DATA_PATH>/navidrome.db` aside; on the data node run the image once with the same mounts and user:
   `docker run --rm --user <RUN_AS> --env-file /var/data/config/sktunes-<env>/sktunes.env -v <DATA_PATH>:/data -v <MUSIC_PATH>:/music:ro -v <BACKUP_PATH>:/backup <image> backup restore -i -b <navidrome_backup_file>.db --force` (`-i` runs a full integrity check first)
   then `docker service scale sktunes-<env>_navidrome=1`.
3. Verify: sign in (the key in `navidrome.toml` must be the one the backup was made with), check users and playlists.

Checked on 2026-12-03 with 0.65.0 as a non-root user: a user deleted after a backup came back after the restore, and passwords still worked.

### RB-SKTUNES-05: Upgrade the image

| | |
|---|---|
| Class | `normal change` |
| Reversible | Only by restore (schema migrations). |
| Blast radius | The whole instance. |

1. Read the upstream release notes (breaking changes, configuration changes, security advisories).
2. Take a backup (RB-SKTUNES-04 step 1).
3. Set `IMAGE` to the new tag and digest (or take the framework default with a framework release), deploy, check `/ping` and an app.
4. Rollback: restore the backup made in step 2 with the OLD image.

### RB-SKTUNES-06: The password encryption key

| | |
|---|---|
| Class | `incident response` (a lost or changed key) |
| Reversible | Only with the old key. |
| Blast radius | Every user's sign-in. |

Navidrome records a hash of the key in its database and refuses a different one ("Password Encryption Key changed"). The key cannot be rotated in place. If it is lost: restore the old key from the vault history; if that is impossible, every user must have their password reset by an admin (who also cannot sign in, so: stop the service, delete `navidrome.db`, redeploy, recreate users; playlists and play counts are lost).

### RB-SKTUNES-07: Change RUN_AS

| | |
|---|---|
| Class | `normal change` |
| Reversible | Yes: set it back and chown again. |
| Blast radius | The instance's ability to open its database. |

The play creates `DATA_PATH` and `BACKUP_PATH` owned by `RUN_AS` but never chowns their contents. Scale to 0, `chown -R <uid>:<gid> <DATA_PATH> <BACKUP_PATH>` on the node holding them, set `RUN_AS`, deploy.

### RB-SKTUNES-08: Music missing from the library

| | |
|---|---|
| Class | `incident response` |
| Reversible | n/a |
| Blast radius | Listening only. |

1. Path: `docker service ps sktunes-<env>_navidrome --no-trunc` shows a bind-source error when `MUSIC_PATH` is missing on the node.
2. Permissions: `sudo -u '#4533' ls <MUSIC_PATH>` (or the `RUN_AS` uid) on the node must list the artists.
3. Scan: the web UI's activity icon starts a scan; a full rescan is under the same menu. New files written on another NFS client appear on the next `SCAN_SCHEDULE` run.

## Appendix B: Known errors (KEDB seed text)

| Id | Symptom | Root cause | Workaround | Runbook |
|---|---|---|---|---|
| KE-SKTUNES-1 | Users cannot sign in after a redeploy | `PASSWORD_ENCRYPTION_KEY` changed | Restore the old key | RB-SKTUNES-06 |
| KE-SKTUNES-2 | Task never starts | `MUSIC_PATH` missing on the node | Create or mount it | RB-SKTUNES-08 |
| KE-SKTUNES-3 | Phone app refused with SSO on | ExtAuth-created account has a random password | Set a Navidrome password | RB-SKTUNES-03 |

<!-- docs-evidence
     Executed by the docs-check gate (DOCS_FRESHNESS_STANDARD §1.3).
     Hermetic: repo-local, no network, no live host.
verified: 2026-12-03
checks:
  - name: all three deploy playbooks exist
    run: for e in dev staging prod; do test -f v1/ansible/optional/sktunes/deploy_sktunes-$e.yml || exit 1; done
  - name: documented default image matches the prod playbook pin
    run: grep -q 'deluan/navidrome:0.65.0@sha256:9e53a54af883627d7c4ca54a7a11c804e4b89844544eb715656fa93badce0ce4' v1/ansible/optional/sktunes/deploy_sktunes-prod.yml v1/ansible/optional/sktunes/SOP.md
  - name: the /rest/ router never takes the SSO middleware (template)
    run: grep -q 'skt_api_chain | join' v1/ansible/optional/sktunes/src/config/sktunes/sktunes.yml.j2 && ! grep -q 'skt_sso_middleware' v1/ansible/optional/sktunes/src/config/sktunes/sktunes.yml.j2
  - name: documented RUN_AS default matches the playbook
    run: grep -q "RUN_AS | default('4533:4533', true)" v1/ansible/optional/sktunes/deploy_sktunes-prod.yml
  - name: SOP has the nine required sections and a mermaid diagram
    run: f=v1/ansible/optional/sktunes/SOP.md; test "$(grep -c '^## [1-9]\. ' $f)" = 9 && grep -q 'mermaid' $f
  - name: no em or en dashes in these docs
    run: if grep -q $'\xe2\x80\x94\|\xe2\x80\x93' v1/ansible/optional/sktunes/README.md v1/ansible/optional/sktunes/SOP.md docs/decisions/sktunes.md; then exit 1; fi
-->
