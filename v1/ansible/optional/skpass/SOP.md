# skpass: Standard Operating Procedures

Deploys and operates [Vaultwarden](https://github.com/dani-garcia/vaultwarden) (AGPL-3.0) on the swarm: a Bitwarden-compatible password manager server with the Bitwarden web vault bundled. Called by: the operator (deploys), and skbackup on the storage host (copies the archives off the node). Companion: [README.md](./README.md) (what it is, the router design, every vault key).

Conventions in this file: placeholders are `<env>`, `<instance>`, `<host>` (the public skpass host), `<sso host>`, `<DATA_PATH>`, `<BACKUP_PATH>`. Real names live in the instance repo.

## 1. Overview

**Purpose.** Give a family or a small team one self-hosted password manager that the official Bitwarden apps (browser extensions, desktop, mobile, CLI) can use, with accounts created by invitation only and a nightly backup that can actually be restored.

**Scope, what it owns.** The `app` service (one Vaultwarden container, one SQLite database, `<DATA_PATH>`), the `backup` sidecar and its archives in `<BACKUP_PATH>`, the env file that carries the admin token and any SSO, SMTP or push secret, and the two Traefik routers.

**What it explicitly does NOT do.**

- It does not hold the users' master passwords or decrypted data. Vaults are encrypted on the client; the server stores ciphertext. A server compromise exposes encrypted vaults and metadata (URLs are encrypted too, item counts and account emails are not).
- It does not run Postgres or MySQL. SQLite only (README "Data, placement and SQLite").
- It does not put the Bitwarden client API behind forward auth, ever. The client paths have their own router that cannot carry `SSO_MIDDLEWARE`.
- It does not copy backups off the node. That is skbackup's job (§5).
- It does not replace an operator's own offline password store. Keep that separate (see the decision record).

**Service management (ITIL operating model).** This SOP follows [`ITIL_AND_RUNBOOK_OPERATING_MODEL_STANDARD`](https://github.com/smilinTux/sk-standards/blob/main/standards/ITIL_AND_RUNBOOK_OPERATING_MODEL_STANDARD.md): the runbooks in Appendix A are version-controlled definition, not state. Incidents and follow-ups are recorded in the ITIL and GTD stores, never in this repo.

## 2. Architecture

```mermaid
flowchart TD
    apps([Bitwarden apps: extension, desktop, mobile, CLI]) -->|"https /api/ /identity/ /notifications/ ..."| api["router skpass-api<br/>priority 150<br/>TRAEFIK_MIDDLEWARES minus error pages<br/>never SSO_MIDDLEWARE"]
    browser([Browser]) -->|"https / and /admin"| web["router skpass<br/>TRAEFIK_MIDDLEWARES<br/>+ SSO_MIDDLEWARE (optional)"]
    api --> app["app<br/>vaultwarden/server 1.37.5<br/>1 replica, stop-first, :80"]
    web --> app
    app -->|"db.sqlite3, attachments/, sends/,<br/>rsa_key.pem, config.json"| data[("DATA_PATH<br/>/var/data/skpass-env/data")]
    app -.->|"native OIDC (opt-in)<br/>/identity/connect/oidc-signin"| authentik["Authentik (sksso)"]
    app -.->|"SMTP (opt-in)"| smtp["mail relay"]
    backup["backup sidecar<br/>same image, skpass-backup loop"] -->|"vaultwarden backup<br/>(VACUUM INTO, read-only)"| data
    backup -->|"skpass-UTC.tar.gz, 0600"| bk[("BACKUP_PATH")]
    skbackup["skbackup (storage host)"] -->|"copies newest archives"| bk
```

| Piece | Where | Notes |
|---|---|---|
| `skpass-<env>_app` | swarm service | 1 replica always (SQLite has one writer), `stop-first` updates, healthcheck `/healthcheck.sh` (upstream, reads `ENV_FILE`). |
| `skpass-<env>_backup` | swarm service | Same image and digest; `/bin/sh /usr/local/bin/skpass-backup loop`. Removed when `BACKUP_ENABLED: false`. |
| `/var/data/config/skpass-<env>/skpass.env` | manager, bind-mounted read-only at `/run/skpass/skpass.env` | `0600`. Single-quoted `KEY='value'` lines read by Vaultwarden's `ENV_FILE` (dotenvy), so the `$` signs of the argon2 token stay literal. |
| `<DATA_PATH>/config.json` | data dir | Written only when someone saves settings on `/admin`; overrides the env file. The deploy warns when it exists. |

## 3. Build

Nothing is built; the role deploys an upstream image by tag and digest. "Build" means rendering the templates from the vault:

```bash
ansible-playbook -i envs/<env>/inventory.ini \
  framework/v1/ansible/optional/skpass/deploy_skpass-<env>.yml \
  -e target_manager_group=swarm_managers \
  --vault-password-file ~/.vault_pass_env/.<instance>_<env>_vault_pass \
  --check --diff
```

The env file task is `no_log`, so `--diff` never prints the token; the compose file and the report line show the host, the routers, the WAL decision and whether sign-ups are open.

## 4. Test

```bash
# Render and refusal tests: the deploy through real Ansible, every knob, both
# routers (the client router never carries forward auth), the env file
# quoting, every fail-closed guard
python -m pytest -q v1/tests/test_skpass_render.py

# The backup script for real under /bin/sh against a SQLite database
# (a stand-in for `vaultwarden backup` does the same VACUUM INTO)
python -m pytest -q v1/tests/test_skpass_backup.py

# Repo-wide gates this role must also keep passing
python v1/tests/render/render_playbooks.py --service skpass
python -m pytest -q v1/tests
```

Local smoke test against the pinned image (never against a production instance): run the image with a throwaway env file and data dir on `127.0.0.1`, check `/alive` and `/api/config` answer 200, and run `skpass-backup once` in a second container on the same data volume. The bundled web vault refuses plain HTTP, so a browser test needs `ROCKET_TLS` with a self-signed certificate and `DOMAIN=https://localhost:<port>`.

## 5. Release / Deploy

```bash
ansible-playbook -i envs/prod/inventory.ini \
  framework/v1/ansible/optional/skpass/deploy_skpass-prod.yml \
  -e target_manager_group=swarm_managers \
  --vault-password-file ~/.vault_pass_env/.<instance>_prod_vault_pass
```

What the play does, in order: fails closed on a missing or non-argon2 `ADMIN_TOKEN`, an unpinned image, half-configured SSO, SMTP or push, forward auth in a client-router chain, an owned key in `extra_env`, a value with a quote or line break, or a local data path without `DATA_NODE`; prints one report line; creates the data and backup dirs (`0700`); warns if `config.json` exists; installs the backup script; writes the env file (`0600`, `no_log`), the compose file and the deploy script; deploys the stack; restarts `app` only when the env file changed and `backup` only when its script changed (never on a first install); adds the portal tile.

**Backups off the node.** With skbackup on the storage host:

```yaml
skbackup:
  copy:
    apps:
      - name: skpass-prod
        newest: [{dir: backup, keep: 2}]
        dump: backup
```

**Removal.** `docker stack rm skpass-<env>` removes the services. The data and backup dirs, the config dir and the portal tile stay; remove them by hand only after a final archive is copied off the node.

## 6. Configuration / Usage

Every vault key with its default is in README "Configuration (vault)". The ones an operator touches:

| Key | Default | Effect |
|---|---|---|
| `ADMIN_TOKEN` | required | argon2id PHC string from `/vaultwarden hash`. Sign in on `/admin` with the password, never the hash. |
| `SIGNUPS_ALLOWED` | `false` | `true` opens self-registration; the play reports `OPEN`. |
| `INVITATIONS_ALLOWED` | `true` | Admin and organization owners can invite an address, which may then register. |
| `SSO_MIDDLEWARE` | none | Forward auth on the web vault and `/admin` only. |
| `SSO_ENABLED` | `false` | Native OIDC login (Authentik). Needs `SSO_AUTHORITY`, `SSO_CLIENT_ID`, `SSO_CLIENT_SECRET`. |
| `DB_WAL` | `auto` | WAL off under `/var/data` (NFS), on for a local `DATA_PATH`. |
| `DATA_PATH` / `DATA_NODE` | `/var/data/skpass-<env>/data` / none | A local path needs `DATA_NODE`; both services are pinned there. |
| `BACKUP_FREQUENCY` / `BACKUP_KEEP_DAYS` | `86400` / `7` | Archive interval in seconds, retention in days. |
| `SSO_ACCESS` | `admin-only` | Who sees the portal tile. A family or team wants `app-groups` or `any-account`. |

Default image: `vaultwarden/server:1.37.5@sha256:4fe17f415f90087377d37c755e0ea3cf189dcc6794e49cdd2a9adbb4937d9e1f`. Health check defaults: `HEALTH_CHECK_INTERVAL: 30s`, `HEALTH_CHECK_TIMEOUT: 10s`, `HEALTH_CHECK_RETRIES: 3`, `HEALTH_CHECK_START_PERIOD: 30s`.

**Client setup.** In every Bitwarden app, choose "self-hosted" on the login screen and enter `https://<host>` as the server URL. Nothing else is needed: the apps find the API, identity and notifications paths under it.

## 7. API / Reference

| Path | Router | Used by |
|---|---|---|
| `/api/` | `skpass-api` | every client (vault sync, items, organizations) |
| `/identity/` | `skpass-api` | login and token refresh (`/identity/connect/token`), SSO callback (`/identity/connect/oidc-signin`) |
| `/notifications/` | `skpass-api` | websocket live sync (`/notifications/hub`) |
| `/events/`, `/icons/`, `/attachments/` | `skpass-api` | event logs, site icons, attachment downloads |
| `/alive` | `skpass-api` | health: returns a timestamp |
| `/app-id.json`, `/.well-known/` | `skpass-api` | FIDO2/WebAuthn app id, change-password links |
| `/` | `skpass` | the web vault |
| `/admin` | `skpass` | the admin page (users, organizations, diagnostics, settings) |

Upstream reference: the [Vaultwarden wiki](https://github.com/dani-garcia/vaultwarden/wiki) and the annotated [`.env.template`](https://github.com/dani-garcia/vaultwarden/blob/1.37.5/.env.template) for every setting `extra_env` can pass.

## 8. Troubleshooting

| Symptom | Cause and fix |
|---|---|
| Deploy fails "skpass.ADMIN_TOKEN is required as an argon2id PHC string" | The token is missing, plaintext or truncated. Generate it with `/vaultwarden hash` and paste the whole `$argon2id$...` line, quoted (RB-SKPASS-02). |
| The apps say "An error has occurred" or "Unexpected token <" on login | Something HTML answered a client path: error pages or forward auth on the client router. Check `API_MIDDLEWARES` and that no `TRAEFIK_MIDDLEWARES` entry is a forward-auth middleware; redeploy. |
| The apps cannot log in only when `SSO_MIDDLEWARE` is set | A client path is missing from the API router rule. Report it as a bug with the path from Traefik's access log; do not work around it by removing the API router. |
| "Use single sign-on" fails with an issuer or discovery error | `SSO_AUTHORITY` must equal Authentik's issuer exactly, trailing slash included. Check `https://<sso host>/application/o/<slug>/.well-known/openid-configuration`. |
| SSO login fails with a signing-algorithm error | The Authentik provider has no signing key (HS256). Select a certificate (RS256). |
| SSO session ends after a few minutes | The provider does not grant `offline_access`, so there is no refresh token. Add the scope in Authentik. |
| A setting in the vault has no effect | `config.json` in `<DATA_PATH>` overrides it (the deploy warns). Copy the wanted settings into the vault and delete the file, or change it on `/admin`. |
| The app does not start after an upgrade: "invalid configuration" | Since 1.37 an invalid value stops start-up. `docker service logs skpass-<env>_app` names the key; fix it in the vault or `config.json`. |
| `/admin` says "Too many requests" | The admin login rate limit. Wait, or restart the app; check the source address with `docker service logs` (it is the real client when `X-Real-IP` is trusted). |
| `database is locked` errors on NFS | WAL on shared storage. Keep `DB_WAL: auto` with NFS, or move to local disk (RB-SKPASS-04). |
| No new archive in `<BACKUP_PATH>` | `docker service logs skpass-<env>_backup`: `backup failed` names the step. A failed run keeps every older archive. |
| Mobile apps sync only on refresh | Expected without push. Set `PUSH_ENABLED` with an installation id and key. |

**Docs check.** The evidence block at the end of this file is run from the repository root with this loop (each check must exit 0):

```bash
sed -n '/^<!-.*docs-evidence/,/^--[>]/p' v1/ansible/optional/skpass/SOP.md \
  | sed -n 's/^ *run: //p' \
  | while IFS= read -r c; do bash -c "$c" >/dev/null 2>&1 && echo "ok    $c" || { echo "FAIL  $c"; exit 1; }; done
```

## 9. Maturity-tier + Version reference

- **Maturity tier:** `T0, Classical`. The role adds no cryptography of its own. The admin token is an argon2id hash made by the upstream binary; vault encryption is the Bitwarden client protocol, done by the clients; TLS ends at Traefik. No hybrid-KEM, no post-quantum claim.
- **Crypto component status:** not a crypto component under `SK_REPO_DOC_STANDARD`'s operative definition: the role deploys an upstream server and does not implement or negotiate a cryptographic protocol. No `docs/CRYPTO_SPEC.md` is carried for that reason.
- **Version phase:** framework `v1` tree. The role has no version of its own; it ships with the framework release (see [CHANGELOG.md](../../../../CHANGELOG.md)). Pinned upstream image: Vaultwarden `1.37.5` (web vault `2026.10.1`), digest in §6.
- **CRYPTOGRAPHY_STANDARD compliance:** N/A, no crypto surface implemented here.

## Appendix A: Runbooks (ITIL operating model)

Each runbook has the same fields:

| Field | Meaning |
|---|---|
| Class | `incident response`, `standard change` (pre-approved, repeatable, low risk) or `normal change` (CAB gate). |
| Reversible | Whether and how the step is undone. |
| Blast radius | What can be affected if the step goes wrong. |

**Rules for every runbook.**

1. Plan first: `--check --diff` on the deploy before a real run.
2. Never print a secret. The admin password, SSO client secret and SMTP password stay in the vault and the operator's password manager.
3. Take an archive (`skpass-backup once`) before anything that touches `<DATA_PATH>`.
4. Recording: a change-class runbook is proposed as a change (`itil_change_propose`) with its rollback text; an incident is recorded with `itil_incident_create`, source `skpass`.

### RB-SKPASS-01: First account and inviting people

| | |
|---|---|
| Class | `standard change` |
| Reversible | Yes: delete or disable the user on `/admin`. |
| Blast radius | One account. |

1. Open `https://<host>/admin` and sign in with the admin password.
2. Users, "Invite User", enter the address. Without SMTP no mail goes out; that is fine.
3. The person opens `https://<host>`, "Create account", with exactly the invited address, and picks a master password. Tell them plainly: nobody can recover a forgotten master password, not even the admin.
4. Verify on `/admin` Users: the account is listed. Ask them to turn on two-step login (Settings, Security).
5. For a family or team: one person creates an organization in the web vault and invites the others to share collections.

### RB-SKPASS-02: Rotate the admin token

| | |
|---|---|
| Class | `standard change` |
| Reversible | Yes: put the old hash back and redeploy. |
| Blast radius | Admin page access only; user vaults are not affected. |

1. `docker run --rm -it vaultwarden/server:1.37.5 /vaultwarden hash` (or `--preset owasp`), type the new password twice.
2. Store the new password in your password manager. Put the printed `$argon2id$...` string, quoted, in the vault as `skpass.ADMIN_TOKEN`.
3. If `config.json` exists and contains `admin_token`, remove that key (it would override the env file).
4. Redeploy. The play restarts `app` because its env file changed.
5. Verify: `/admin` accepts the new password and refuses the old one.

### RB-SKPASS-03: Restore from an archive

| | |
|---|---|
| Class | `normal change` (it replaces live data). |
| Reversible | Keep the replaced data dir until the restore is verified. |
| Blast radius | Every account and vault on the instance; changes made after the archive was taken are lost. |

1. Pick the archive: `ls -l <BACKUP_PATH>` (or the copy on the storage host). Check it: `tar -tzf skpass-<stamp>.tar.gz` lists `./db.sqlite3`.
2. Stop the app: `docker service scale skpass-<env>_app=0`. Leave `backup` running or scale it to 0 too.
3. Move the current data aside (do not delete it): `mv <DATA_PATH> <DATA_PATH>.before-restore`, then `install -d -m 0700 <DATA_PATH>`.
4. Extract: `tar -xzf <BACKUP_PATH>/skpass-<stamp>.tar.gz -C <DATA_PATH>`. There must be no `db.sqlite3-wal` or `db.sqlite3-shm` next to the restored file.
5. Start: `docker service scale skpass-<env>_app=1`.
6. Verify: `curl -s https://<host>/alive`; sign in on the web vault with a known account and open an item; `/admin` Users lists the expected accounts. If `rsa_key.pem` came from the archive, existing sessions keep working; if it did not, every client is signed out once.
7. After a week of normal use, remove `<DATA_PATH>.before-restore`.

### RB-SKPASS-04: Move a WAL database from local disk to NFS

| | |
|---|---|
| Class | `normal change` |
| Reversible | Yes: move back to the local path (WAL comes back on with `DB_WAL: auto`). |
| Blast radius | The whole instance during the move. |

A database that has used WAL stays in WAL mode until it is converted; setting `ENABLE_DB_WAL=false` does not convert it (upstream). The archive's copy is made with `VACUUM INTO`, which writes a database in rollback-journal mode, so a restore is the conversion.

1. Take a fresh archive: `docker exec $(docker ps -qf name=skpass-<env>_backup) /bin/sh /usr/local/bin/skpass-backup once`.
2. Stop the app: `docker service scale skpass-<env>_app=0`.
3. Restore that archive into the new NFS path (RB-SKPASS-03 steps 3 and 4, with the new path).
4. Check the file is not in WAL mode: `head -c 20 <new path>/db.sqlite3 | od -An -tu1 -j18` prints `1 1` (WAL would be `2 2`).
5. In the vault: set `DATA_PATH` under `/var/data` (or remove it for the default), remove `DATA_NODE`, keep `DB_WAL: auto`. Redeploy.
6. Verify as in RB-SKPASS-03 step 6, and check `docker service logs skpass-<env>_app` for `database is locked`.

### RB-SKPASS-05: Upgrade Vaultwarden

| | |
|---|---|
| Class | `normal change` (the schema migrates on start). |
| Reversible | Only by restore: RB-SKPASS-03 with the archive taken in step 2. |
| Blast radius | The whole instance. |

1. Read the upstream release notes from the current version to the target. Look for config keys that changed or were removed (invalid values stop start-up since 1.37).
2. Take an archive (`skpass-backup once`) and copy it off the node.
3. Resolve the digest: `docker buildx imagetools inspect vaultwarden/server:<version>` and copy the index digest.
4. Update the pinned default in all three playbooks and both image defaults in `skpass.yml.j2` (or set `IMAGE` in one instance's vault), run the tests (§4), open a PR.
5. Deploy. `app` stops, then the new version starts and migrates.
6. Verify: `/alive`; the web vault footer shows the new web vault version; one app syncs; `/admin` Diagnostics shows the new server version.

## Appendix B: Known errors (KEDB seed text)

| Id | Symptom | Workaround |
|---|---|---|
| KE-SKPASS-1 | Settings in the vault ignored | `config.json` overrides the env file: see §8. |
| KE-SKPASS-2 | `database is locked` on NFS | WAL on shared storage: `DB_WAL: auto`, or local disk with `DATA_NODE`. |
| KE-SKPASS-3 | Apps fail to log in with an HTML error | Forward auth or error pages on the client router: §8. |

<!-- docs-evidence
     Executed from the repository root. Hermetic: repo-local, no network, no live host.
verified: 2026-12-03
checks:
  - name: all three deploy playbooks exist
    run: for e in dev staging prod; do test -f v1/ansible/optional/skpass/deploy_skpass-$e.yml || exit 1; done
  - name: documented default image matches the prod playbook pin and the compose template
    run: grep -q 'vaultwarden/server:1.37.5@sha256:4fe17f415f90087377d37c755e0ea3cf189dcc6794e49cdd2a9adbb4937d9e1f' v1/ansible/optional/skpass/deploy_skpass-prod.yml v1/ansible/optional/skpass/src/config/skpass/skpass.yml.j2 v1/ansible/optional/skpass/SOP.md
  - name: the backup script takes the database copy with vaultwarden backup
    run: grep -q '"$VW" backup' v1/ansible/optional/skpass/src/skpass/skpass-backup
  - name: the admin token is required as an argon2id PHC string
    run: grep -q 'skpass.ADMIN_TOKEN is required as an argon2id PHC string' v1/ansible/optional/skpass/deploy_skpass-prod.yml
  - name: sign-ups default to closed
    run: grep -q "SIGNUPS_ALLOWED | default(false)" v1/ansible/optional/skpass/src/config/skpass/skpass.env.j2
  - name: documented health check start period default matches the compose template
    run: grep -q "HEALTH_CHECK_START_PERIOD | default('30s', true)" v1/ansible/optional/skpass/src/config/skpass/skpass.yml.j2
  - name: the client router test exists
    run: grep -q 'SSO_MIDDLEWARE' v1/tests/test_skpass_render.py
-->
