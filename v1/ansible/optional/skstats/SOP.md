# skstats: Standard Operating Procedures

Deploys and operates [Umami](https://github.com/umami-software/umami) (MIT) on the swarm:
cookieless web analytics for the sites an estate runs, with its own Postgres and a nightly
dump. Called by: the operator (deploys), and every tracked site's visitors (the tracker
script and the collect API). Companion: [README.md](./README.md) (what it is, public paths,
the consent reasoning, every vault key). Slot record:
[docs/decisions/skstats.md](../../../../docs/decisions/skstats.md).

Placeholders: `<env>`, `<cluster>`, `<domain>`, `<instance>`; real names live in the
instance repo.

## 1. Overview

**Purpose.** Give an estate one place to see how its public sites are used (pageviews,
referrers, devices, countries, custom events) without cookies, without a third-party
analytics vendor, and without a cookie banner for the analytics itself.

**Scope, what it owns.** The `umami` service (dashboard, tracker script, collect API,
share pages), its `postgres` (the only state), the `postgres-db-backup` dump sidecar, the
two Traefik routers (public paths, dashboard) and the first-install admin bootstrap.

**What it explicitly does NOT do.**

- It does not provide single sign-on into Umami. Umami has no OIDC; `SSO_MIDDLEWARE` only
  puts Authentik in front of the dashboard pages as a second gate.
- It does not back itself up offsite. It writes dumps; skbackup copies them.
- It does not import Google Analytics history (Umami has no GA importer).
- It does not decide whether a site needs a consent banner. README "Cookies and consent"
  explains the mechanism, not the law.
- It never puts SSO, error pages or an IP allowlist on the tracker and collect paths.

## 2. Architecture

```mermaid
flowchart TD
    visitor([Visitor of a tracked site]) -->|"GET /script.js, POST /api/send<br/>(CORS, no SSO)"| traefik["Traefik<br/>(skfence / skfenceha)"]
    admin([Operator browser]) -->|"https, Umami login<br/>(+ SSO_MIDDLEWARE if set)"| traefik
    traefik -->|"skstats[-env]-api, priority 50<br/>public paths, no error pages"| umami["umami<br/>(REPLICAS, start-first)"]
    traefik -->|"skstats[-env], priority 5<br/>dashboard"| umami
    umami -->|"DATABASE_URL"| pg[("postgres 18.7<br/>runtime/skstats-env/postgres")]
    dump["postgres-db-backup<br/>pg_dump -Fc, daily"] --> pg
    dump --> dumps[("skstats-env/database-dump<br/>dump_*.psql, BACKUP_KEEP_DAYS")]
    dumps -->|"copied offsite"| skbackup["skbackup"]
    play["deploy play<br/>tasks/admin_bootstrap.yml"] -->|"overlay skstats-env, stdin only:<br/>admin/umami to ADMIN_PASSWORD"| umami
    play -->|"marker, then traefik.enable=true"| traefik
```

First install, in order: networks, Postgres major guard, image pre-pull, stack deploy with
`traefik.enable=false`, admin bootstrap (seeded password replaced and verified), marker
`<POSTGRES_PATH>/.skstats-admin-bootstrapped`, second deploy with the routers enabled,
portal tile.

## 3. Build

Nothing is built; the role deploys the official images by digest. "Build" means rendering
the compose and env files from the vault:

```bash
ansible-playbook -i envs/<env>/inventory.ini \
  framework/v1/ansible/optional/skstats/deploy_skstats-<env>.yml \
  -e target_manager_group=swarm_managers \
  --vault-password-file ~/.vault_pass_env/.<instance>_<env>_vault_pass \
  --check --diff
```

## 4. Test

```bash
# Role render tests: every env, digests equal to the playbook pins, bind mounts only,
# the public router never carries SSO, the first-install gate, fail-closed secrets,
# and the dump sidecar run for real under bash with fake pg_dump
python -m pytest -q v1/tests/test_skstats_render.py

# Real-Ansible render gate for this service (both passes, every env)
python v1/tests/render/render_playbooks.py --service skstats

# Repo-wide gates this role must keep passing
python -m pytest -q v1/tests
python v1/scripts/networks_registry.py --check
```

## 5. Release / Deploy

```bash
ansible-playbook -i envs/<env>/inventory.ini \
  framework/v1/ansible/optional/skstats/deploy_skstats-<env>.yml \
  -e target_manager_group=swarm_managers \
  --vault-password-file ~/.vault_pass_env/.<instance>_<env>_vault_pass
```

The play fails closed before touching anything when `APP_SECRET` (32+ characters),
`DB_PASSWORD` (16+) or `ADMIN_PASSWORD` (12+, not `umami`) is missing, an image is not
pinned by digest, a tracker path is not a plain path, or a local data path has no
`DATA_NODE`. On the first install the routers stay unpublished until the admin bootstrap
has replaced the seeded login; expect two `docker stack deploy` runs in the output.

**Upgrades.** Bump the digests in the three playbooks and the compose literals together
(the render test fails otherwise). Umami migrates its schema on start; take a dump first
(RB-SKSTATS-02 step 1). A Postgres major bump needs a dump and restore: the major guard
refuses the new image on the old data directory, by design.

**Backups.** Point skbackup at `/var/data/skstats-<env>/database-dump`. The live
`runtime/skstats-<env>/postgres` directory is not a consistent backup on its own.

## 6. Configuration / Usage

Every vault key, with defaults: README "Configuration (vault)". The ones that change
behaviour most:

| Key | Default | Effect |
|---|---|---|
| `SSO_MIDDLEWARE` | none | Authentik forward auth on the dashboard router only |
| `TRACKER_SCRIPT_NAME` | none | extra public names for the tracker script |
| `COLLECT_API_ENDPOINT` | `/api/send` | replaces the collect path, also inside the served tracker |
| `API_MIDDLEWARES` | derived | the public router's chain |
| `SALT_ROTATION` | Umami: month | how long a visitor hash can link visits |
| `IGNORE_IP` | none | addresses and CIDRs not counted |
| `REPLICAS` | 1 | Umami is stateless; more replicas are safe |
| `DATA_NODE` | floating | pins Postgres and the dump sidecar |

Adding a tracked site: README "Adding a site".

## 7. API / Reference

| Path | Auth | Use |
|---|---|---|
| `/script.js`, `TRACKER_SCRIPT_NAME` | none, CORS `*` | the tracker |
| `/api/send` or `COLLECT_API_ENDPOINT` | none, CORS `*` | pageviews and events |
| `/api/batch`, `/api/record`, `/recorder.js` | none | batched events, session replay (off unless enabled per website) |
| `/api/heartbeat` | none | health (`{"ok":true}`) |
| `/api/auth/login` | none | returns a bearer token |
| `/api/websites/...`, `/api/me/...` | bearer or share token | the dashboard's own API ([upstream API docs](https://docs.umami.is/docs/api)) |
| `/share/<slug>` | none | a public read-only dashboard, if one was created |

## 8. Troubleshooting

| Symptom | Check | Runbook |
|---|---|---|
| Play stops at "the seeded admin/umami login could not be replaced" | `docker service logs skstats-<env>_umami`: migrations, `APP_SECRET`, database reachability | RB-SKSTATS-01 |
| Dashboard 404 after a deploy | `traefik.enable` label is `false`: the bootstrap did not finish | RB-SKSTATS-01 |
| Tracker loads, nothing counted | browser console: CORS error (edge CORS config, see README) or blocked by an ad blocker (rename the tracker); `IGNORE_IP` covering the visitor | README "Public paths and SSO" |
| All visitors from one country or one IP | `CLIENT_IP_HEADER` does not match what the edge sets | README "Visitor IP and country" |
| No new dumps | `docker service logs skstats-<env>_postgres-db-backup` for `[backup] FAIL` | RB-SKSTATS-02 |
| Everyone signed out | `APP_SECRET` changed | none (by design) |

## 9. Maturity-tier + Version reference

- **Maturity tier:** `T0, Classical`. TLS at the edge, Umami's own password hashing and
  signed tokens; no cryptographic protocol implemented here.
- **Crypto component status:** not a crypto component.
- **Version phase:** framework `v1` tree; the role ships with the framework release
  (`skstacks-vMAJOR.MINOR.PATCH`, see [CHANGELOG.md](../../../../CHANGELOG.md)). Pinned
  upstream: Umami 3.5.1, Postgres 18.7-alpine (digests in README).

## Appendix A: Runbooks (ITIL operating model)

Runbooks are definition: they live in git and change by PR. Incidents and follow-ups are
recorded in the ITIL and GTD stores, never in this repo.

### RB-SKSTATS-01: First install stuck unpublished

| | |
|---|---|
| Class | `incident response` |
| Reversible | Yes: nothing is published until it succeeds. |
| Blast radius | This stack only. |
| Known errors | KE-SKSTATS-1 |

1. `docker service ps skstats-<env>_umami --no-trunc` and `docker service logs --tail 50 skstats-<env>_umami`. A crash loop on start is almost always `APP_SECRET` or the database.
2. Fix the cause, rerun the deploy. The bootstrap is idempotent: it changes the seeded password only while it still works.
3. Never publish by hand (`docker service update --label-add traefik.enable=true`) while `admin` / `umami` might still log in.

### RB-SKSTATS-02: Back up and restore the database

| | |
|---|---|
| Class | `standard change` (backup); `normal change` (restore over a live database). |
| Reversible | Keep the replaced data directory until the restore is verified. |
| Blast radius | Every website, user and pageview of this instance. |
| Known errors | none |

1. Dump now: `docker exec $(docker ps -qf name=skstats-<env>_postgres-db-backup) bash -c 'pg_dump -h postgres -U umami -d umami -Fc -f /dump/manual.psql'`.
2. Restore: scale Umami to zero (`docker service scale skstats-<env>_umami=0`), then in the Postgres container `pg_restore --clean --if-exists -U umami -d umami /path/to/dump_<date>.psql` (copy the dump in with `docker cp`).
3. Scale Umami back up, sign in, open a website's overview for a date before the dump.
4. A restore onto a fresh data directory loses the marker: the next deploy runs the bootstrap check again, finds the seeded login gone (`changed-elsewhere` or `already-set`) and publishes.

### RB-SKSTATS-03: Reset a lost admin password

| | |
|---|---|
| Class | `standard change` |
| Reversible | No (the old password is gone), harmless. |
| Blast radius | The admin account. |
| Known errors | none |

1. Another admin can set it under Settings, Users. Otherwise, from the Postgres container, set a bcrypt hash: `psql -U umami -d umami -c "UPDATE \"user\" SET password = '<bcrypt hash>' WHERE username = 'admin'"` (make the hash with any bcrypt tool, cost 10).
2. Never reset it to `umami`.

## Appendix B: Known errors (KEDB seed text)

| Id | Symptom | Root cause | Workaround | Runbook | State |
|---|---|---|---|---|---|
| KE-SKSTATS-1 | First deploy ends with the routers unpublished | Umami did not answer its heartbeat within `BOOTSTRAP_WAIT_SECONDS` (slow first migration on NFS) or did not start | Raise `BOOTSTRAP_WAIT_SECONDS`, fix the start error, rerun | RB-SKSTATS-01 | By design (fail closed). |
| KE-SKSTATS-2 | Tracking blocked by browser extensions | `/script.js` and `/api/send` are on common block lists | `TRACKER_SCRIPT_NAME`, `COLLECT_API_ENDPOINT` | README "Adding a site" | Mitigation documented. |
