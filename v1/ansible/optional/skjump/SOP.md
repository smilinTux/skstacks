# skjump: Standard Operating Procedures

Deploys and operates [Apache Guacamole](https://guacamole.apache.org/) (Apache-2.0) on the swarm: an agentless browser jump host for SSH, RDP and VNC. Called by: the operator (deploys, connections, restores). Companion: [README.md](./README.md) (what it is, the sign-in model, every vault key).

Placeholders: `<host>`, `<env>`, `<instance>`, `<cluster>`; real names live in the instance repo.

## 1. Overview

**Purpose.** One browser entry point to the SSH, RDP and VNC consoles of hosts the swarm can reach, behind the estate's sign-in, with an audit trail of who connected where and (opt-in) a recording of what they saw.

**Scope, what it owns.** The `guacamole`, `guacd`, `postgres`, `postgres-db-backup` and (with recording) `recordings-prune` services; the Guacamole schema and the break-glass `guacadmin` row; in oidc mode, skjump's own Authentik OAuth2 provider and application and its portal tile bindings; the Guacamole groups that mirror the SSO admin and user groups.

**What it explicitly does NOT do.**

- It installs nothing on targets and enrolls no devices. That is [skrac](../skrac/README.md) (MeshCentral, agent-based).
- It does not manage target credentials. Connections and their credentials are created in the web UI by an admin and live in Postgres (and therefore in the dumps).
- It does not open network paths. guacd reaches a target only if the node it runs on can route to it.
- It does not back up recordings. They are files under `RECORDING_PATH`; the instance's file backup covers them or nothing does.

**Why it gets scrutiny.** Whoever controls this app can open a console on every target it has a connection for. The design keeps the blast radius small: no default password ever commits, admins come only from the vault or the SSO admin groups, the API router never sits behind a forward-auth layer that could be confused with the app's own auth, and secrets stay in root-only files.

## 2. Architecture

```mermaid
flowchart LR
  user([Browser]) -->|HTTPS + websocket| traefik[Traefik<br/>skfence / skfenceha]
  traefik -->|"skjump[-env] router<br/>(+ SSO_MIDDLEWARE)"| web[guacamole<br/>web app :8080]
  traefik -->|"skjump[-env]-api router<br/>/api/, never SSO"| web
  user -.->|OIDC implicit flow| sso[sksso<br/>Authentik]
  web -.->|JWKS| sso
  web -->|Guacamole protocol :4822| guacd[guacd]
  web --> pg[(postgres 18)]
  guacd -->|SSH / RDP / VNC| targets[[Targets the node can route to]]
  guacd -->|recordings rw| rec[(RECORDING_PATH)]
  web -->|playback ro| rec
  backup[postgres-db-backup] -->|pg_dumpall nightly| dump[(DUMP_PATH)]
  backup --> pg
```

- Networks: `skjump-<env>` (every service) and `cloud-public-<env>` (the web app only).
- Sign-in: the web app checks the id_token itself against Authentik's JWKS. There is no client secret, no forward-auth dependency, no userinfo call.
- Deploy-time only: `initdb.sh` (from the pinned web app image) and `psql` (from the pinned Postgres backup image) run as throwaway containers on `skjump-<env>`; the Authentik provisioner runs as a throwaway Python container on `sksso-<env>`.

## 3. Build

Nothing is built; every image is upstream, pinned by digest. "Build" means rendering:

```bash
ansible-playbook -i envs/<env>/inventory.ini \
  framework/v1/ansible/optional/skjump/deploy_skjump-<env>.yml \
  -e target_manager_group=swarm_managers \
  --vault-password-file ~/.vault_pass_env/.<instance>_<env>_vault_pass \
  --check --diff --tags config
```

## 4. Test

```bash
# The deploy through real Ansible: defaults, every knob, AUTH_MODE default with
# and without sksso, the router split, the bootstrap hash, recording on/off and
# every fail-closed guard
python -m pytest -q v1/tests/test_skjump_render.py
# The Authentik provisioner against a fake API (public client, implicit grant,
# idempotent rerun, older API versions, no token in any output)
python -m pytest -q v1/tests/test_skjump_authentik_provision.py
# The dump sidecar for real (bash loop, retention, failed dumps)
python -m pytest -q v1/tests/test_db_dump_sidecars.py -k skjump
# Render gate (also checks every vault key the deploy reads is in the README)
python v1/tests/render/render_playbooks.py --service skjump
```

## 5. Release / Deploy

### First deploy

1. Vault: add the `skjump:` block with `DB_PASSWORD` and `ADMIN_PASSWORD` (`openssl rand -hex 24` each). For SSO, sksso must be deployed with its `api_token` bootstrapped.
2. Deploy: `deploy_skjump-<env>.yml`, standard invocation. The log line "skjump at https://<host>/: sign-in ..." states the mode, the client id and the admin groups.
3. The play waits for Postgres, creates the schema and sets `guacadmin`'s password in one transaction, then creates the SSO groups.
4. Sign in (SSO link, or `guacadmin` with `ADMIN_PASSWORD`), create connections under Settings, Connections, and grant them to groups.

### Redeploy

Idempotent. The bootstrap SQL changes nothing unless the vault changed (admin password, `LOCAL_ADMIN_DISABLED`, SSO groups). A password changed in the web UI for `guacadmin` is reset to the vault's: change it in the vault.

### Backups and restore

Dumps: `DUMP_PATH/skjump-<timestamp>.sql.gz`, every `BACKUP_FREQUENCY` seconds, `BACKUP_KEEP_DAYS` kept. Restore into an empty cluster:

```bash
docker service scale skjump-<env>_guacamole=0
docker exec -i $(docker ps -q -f name=skjump-<env>_postgres) \
  psql -U guacamole -d postgres -c 'DROP DATABASE guacamole' -c 'CREATE DATABASE guacamole OWNER guacamole'
gunzip -c <DUMP_PATH>/skjump-<timestamp>.sql.gz | \
  docker exec -i $(docker ps -q -f name=skjump-<env>_postgres) psql -U guacamole -d guacamole
docker service scale skjump-<env>_guacamole=1
```

(`pg_dumpall` also emits role statements; errors that the `guacamole` role already exists are expected.) Then redeploy once so the bootstrap reapplies the vault's admin password.

### Upgrades

Bump `skj_default_guacamole_image` and `skj_default_guacd_image` together (same release; the guacd protocol is versioned) in all three playbooks and the compose template; the tests keep them equal. A Guacamole release with schema changes ships `upgrade-pre-<version>.sql` in the image: apply it by hand from a dump-backed maintenance window before deploying the new image (the play only initialises an empty database). A Postgres major bump goes through `postgres_major_guard`, which refuses an old data dir.

## 6. Configuration / Usage

Every key is in [README.md, "Configuration (vault)"](./README.md#configuration-vault). Common tasks:

- **Make someone an admin (SSO):** add them to `app-skjump-admins` (or `skadmin`) in Authentik. Removing them takes effect at their next sign-in.
- **Give users access (SSO):** set `SSO_ACCESS: app-groups`, redeploy, add people to `app-skjump-users`, and grant connections to the Guacamole group `app-skjump-users`.
- **SSO only:** `LOCAL_ADMIN_DISABLED: true`. Break-glass: set it back to `false` and redeploy.
- **Recording:** `RECORDING_ENABLED: true`, redeploy, then per connection set Recording path `${HISTORY_PATH}/${HISTORY_UUID}` with "Automatically create recording path". Play back from Settings, History.
- **Restrict where guacd runs:** `PLACEMENT_CONSTRAINTS` (applies to every service; with `DATA_NODE` the node pin is added).

## 7. API / Reference

- Web UI and REST API: `https://<host>/`, `https://<host>/api/` (token auth: `POST /api/tokens`).
- Tunnel: `/websocket-tunnel` (websocket), `/tunnel` (HTTP fallback).
- Files on the manager: README, "Files on the manager".
- Upstream manual: <https://guacamole.apache.org/doc/gug/>.

## 8. Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| SSO link returns `invalid_scope` or `unsupported_response_type` | Provider lacks the openid scope mapping or the implicit grant (Authentik 2026.2+) | Redeploy with `AUTHENTIK_PROVISION` on; the provisioner repairs both |
| SSO returns to the login page with "invalid" | Clock skew, or the issuer/JWKS URL does not match the provider | Check `OPENID_ISSUER` in `skjump.env` against the provider's OpenID configuration URL |
| Signed in through SSO but sees nothing | No connection granted to any of the user's groups | Grant connections to the group, not to the user |
| Session opens, then "connection closed" at once | guacd cannot route to the target, or wrong credentials | `docker service logs skjump-<env>_guacd` |
| Login error messages show an HTML "Error NNN" page | An error-pages middleware on a router | Keep `default-no-error-pages@file` in both chains |
| Deploy stops at "Wait for Postgres to accept connections" | Postgres not healthy (data dir, major guard) | `docker service ps skjump-<env>_postgres --no-trunc` |
| `guacadmin` locked out after failed attempts | Brute-force ban (`BAN_*`) | Wait `BAN_ADDRESS_DURATION`, or restart the web app |

## 9. Maturity-tier + Version reference

- **Maturity tier:** `T0, Classical`. TLS at the edge (Traefik), SSH/RDP/VNC encryption as negotiated by guacd with each target, Guacamole's salted SHA-256 password hashes, and RS256 id_tokens from Authentik. No hybrid-KEM, no post-quantum claim.
- **Crypto component status:** not a crypto component; it operates standard protocols and implements none.
- **Version phase:** framework `v1` tree. The role ships with the framework release (`skstacks-vMAJOR.MINOR.PATCH`, see [CHANGELOG.md](../../../../CHANGELOG.md)). Pinned upstream: Guacamole 1.6.0 (web app and guacd), Postgres 18.7 (digests in the README).
- **Decision record:** [docs/decisions/skjump.md](../../../../docs/decisions/skjump.md).
