# sksso: upgrading Authentik to a supported release

The sksso role still defaults to Authentik `2024.4.2` (`sksso.authentik_version`).
Upstream supports only the two newest releases, **2026.8.x and 2026.11.x**
([security policy](https://docs.goauthentik.io/security/policy/), checked
2026-12-10). This runbook gives the upgrade path for an instance, the
intermediate versions it must pass through, and the gaps in the role that must
close before some of the hops. It does not change the framework default. That
change needs its own gated release, and the role gaps below come first.

Sources: the [upgrade guide](https://docs.goauthentik.io/install-config/upgrade/)
and each [release's notes](https://docs.goauthentik.io/releases/). Patch versions
were checked against [GitHub releases](https://github.com/goauthentik/authentik/releases)
on 2026-12-10.

## The rule: every minor release, in order, at its latest patch

Upstream: "Upgrades must follow the sequence of major releases; do not skip
directly from an older major version to the most recent version", and "Always
upgrade to the latest minor version (`.x`) within each `major.minor` version
before upgrading to the next major version." Since 2026.8 the lifecycle tooling
refuses a skip before any migration runs. Authentik does not support downgrades:
the only way back is the database backup taken before the hop.

No release is a special "you must stop here" version. They are all mandatory.
From the framework default, the path is 15 releases (14 hops):

| # | Version | Why it matters for sksso (details below) |
|---|---------|------------------------------------------|
| 0 | 2024.4.4 | Latest patch of the current line (CVE-2024-42490). |
| 1 | 2024.6.5 | PostgreSQL 14 or newer required. Duplicate group names block later edits. |
| 2 | 2024.8.6 | `/-/health/*` returns 200 instead of 204. LDAP mappings converted. External users lose the user and admin UIs. |
| 3 | 2024.10.5 | No breaking changes. Providers gain `invalidation_flow`. |
| 4 | 2024.12.5 | Impersonation needs a reason. `USE_PGBOUNCER`/`USE_PGPOOL` deprecated. |
| 5 | 2025.2.4 | `:latest` frozen; sksso pins a version anyway. |
| 6 | 2025.4.4 | Sessions move into the database: logins during the rollout fail. |
| 7 | 2025.6.4 | Helm only (PostgreSQL 17, Redis 8); nothing for Swarm. |
| 8 | 2025.8.6 | **New task system (Dramatiq).** Drain the old worker; the database must be UTF8; the worker healthcheck changes. |
| 9 | 2025.10.4 | **Redis no longer used at all.** About 50% more PostgreSQL connections. |
| 10 | 2025.12.6 | Storage under `/data` (the image links `/data/media` to `/media`). Duplicate group names now fail the migration. Permissions move to roles. |
| 11 | 2026.2.7 | SCIM providers with a group filter are deactivated until reviewed. |
| 12 | 2026.5.9 | Listens on `[::]`; the image drops curl and runit. |
| 13 | 2026.8.7 | **Forwarded headers trusted only from `AUTHENTIK_LISTEN__TRUSTED_PROXY_CIDRS`.** Base URL setting introduced. Supported. |
| 14 | 2026.11.0 | **Base URL required.** Multi-tenancy removed. API changes that touch our automation. Supported. |

An instance already on 2026.8.x needs only the last hop.

## Before any hop

- **Rehearse on a copy.** Restore the instance's latest `pg_dump` into a lab
  stack with no route to production. Run the hops there and keep a list of
  surprises. A live upgrade on one estate found two traps that a rehearsal would
  have caught (an old worker healthcheck that killed the new worker, and a
  `user_settings.py` mount that crashed the stock image).
- **Back up before every hop**, not once for the whole path. Take a `pg_dump`
  from the `postgres` service plus a copy (or ZFS snapshot) of
  `/var/data/sksso-<env>/`.
- **Outposts must match the server version** after every hop. That means the
  embedded outpost (automatic) and any standalone proxy, LDAP, RADIUS or RAC
  outpost (yours to repin).
- **One hop per deploy:** set `sksso.authentik_version` (or `sksso.IMAGE` with a
  digest) to the next row, deploy, then wait until the server and worker are
  healthy and the migrations have finished in the server log. Log in, then
  move on.
- After the last hop, run `ANALYZE;` in the database (upstream recommendation).

## Hop notes for a Swarm deployment

### 2024.6: PostgreSQL 14 or newer

sksso's Postgres default is 18 (see the README's "Upgrading Postgres to 18").
An instance that pinned an older Postgres must be on 14 or newer first.

Rename duplicate group names now: from 2025.12 on they fail the migration.

```sql
SELECT name, count(*) FROM authentik_core_group GROUP BY name HAVING count(*) > 1;
```

### 2024.8: health returns 200

`/-/health/live/` and `/-/health/ready/` now return 200 instead of 204. The sksso
server healthcheck only checks that the request succeeds (Python `urlopen`), so
it is unaffected. Re-check any external monitor (skpulse) that expects 204.

### 2025.4: sessions in the database

Requests that reach an old server task while the update rolls out fail to
authenticate. Expect a few failed logins during the update, and do it in a quiet
window.

### 2025.8: the new task system

Background tasks move from Celery on Redis to Dramatiq on PostgreSQL. Queued
Celery tasks are not carried over. For a busy instance, upstream's order is:

1. Update the server.
2. In the OLD worker, wait until these report nothing:
   `celery -A authentik.root.celery inspect active`, then `inspect scheduled` and
   `inspect reserved`.
3. Update the worker.

With sksso that means two `docker service update --image` steps (server, then
worker) instead of one stack deploy. Do this hop by hand.

Other changes at this hop:

- The database must be `UTF8`: `SELECT pg_encoding_to_char(encoding) FROM pg_database WHERE datname = current_database();`.
- The worker healthcheck must be `ak healthcheck`. The role has used it since the
  fix for the old Celery-matching check, so make sure the framework pin
  includes it before this hop.
- `AUTHENTIK_WORKER__CONCURRENCY` is renamed `AUTHENTIK_WORKER__THREADS` (the
  old name still works for now). Rename it if you set it in `extra_env`.
- `AUTHENTIK_BROKER__*` and `AUTHENTIK_RESULT_BACKEND__URL` are removed.

### 2025.10: Redis is gone

From this hop on, Authentik never talks to Redis. For 2025.10 and newer the
role no longer renders the `redis` service or `AUTHENTIK_REDIS__HOST`, and the
deploy removes a leftover `<stack>_redis` service (a stack deploy never removes
a service that left the compose file). An existing Redis data directory is kept.
Expect roughly 50% more PostgreSQL connections (upstream's
estimate); compare `SELECT count(*) FROM pg_stat_activity;` against
`SHOW max_connections;` after the hop.

### 2025.12: storage under `/data`

Upstream: local storage now lives under `/data`, with the old `/media` contents
at `/data/media`, and files are served from `/files` instead of `/media`. The
image itself runs `ln -s /media /data/media` in every release from 2025.12.0
through 2026.11.0 (`Dockerfile`, later `lifecycle/container/Dockerfile`), so
what Authentik writes under `/data/media` lands in the role's existing bind
mount of `/var/data/sksso-<env>/media` at `/media`. Nothing moves and no
override is needed. The role keeps `/media` on every release; if a future image
drops that link, the role must follow it.

To confirm on a running instance:

```bash
docker exec <sksso server task> ls -la /data/media /media
```

`/data/media` should be a link to `/media`, and `/media` should hold the
instance's files (application icons, branding).

Also at this hop:

- Duplicate group names now FAIL the migration (see 2024.6).
- Direct user permissions are moved to roles named `ak-migrated-role--user-<id>`.
- Groups inherit permissions from their parents. Review admin access afterwards
  (the sksso access conformance check, `check-access`, helps here).

### 2026.2: SCIM

Providers that used a group filter are deactivated until you review them. sksso
ships no SCIM provider; check any you added.

### 2026.5: IPv6 listen, no curl

The server listens on `[::]`. Inside a Swarm overlay this works; on an IPv4-only
host network, set `AUTHENTIK_LISTEN__HTTP`/`HTTPS` in `extra_env`. The image no
longer ships curl or runit. sksso's server check uses Python and its worker
check uses `ak healthcheck`, so neither is affected. Re-check any healthcheck of
your own that calls curl.

### 2026.8: trusted proxies

Authentik now trusts `X-Forwarded-*` only from `AUTHENTIK_LISTEN__TRUSTED_PROXY_CIDRS`.
Traefik reaches the server over the `cloud-public-<env>` overlay (a
`172.16.0.0/12` address), and instances on 2026.8 behind the stock skfence or
skfenceha work without setting it. If yours fronts Authentik some other way and
you see HTTPS treated as HTTP (failed logins, endless loading), set the CIDR
through `extra_env`.

### 2026.11: Base URL, tenants, API

- **Base URL is required.** Authentik does not start without one. Before the hop,
  open System, Settings, Base URL in the admin UI. If it is empty, Authentik
  fills it from `AUTHENTIK_WEB__BASE_URL` or the embedded outpost's host;
  failing both, it will not start. From 2026.8 the role renders
  `AUTHENTIK_WEB__BASE_URL=https://<sso host>` (override: `sksso.WEB_BASE_URL`).
  Authentik reads it only at startup and only to fill an empty stored Base URL:
  a value already set in the UI wins, and changing `WEB_BASE_URL` later does
  nothing (edit it in the UI).
- **Multi-tenancy removed.** sksso never enabled tenants. If extra tenant
  schemas exist, the upgrade stops before migrating until
  `AUTHENTIK_TENANTS__ACKNOWLEDGE_REMOVAL=true` is set. Remove
  `AUTHENTIK_TENANTS__*` from `extra_env`.
- **API changes that touch this repo's automation (role gap 4, handled):**
  - `GET /core/applications/` no longer evaluates policies and drops
    `superuser_full_list`, `for_user` and `only_with_launch_url`. It lists every
    application the token may view. `sksso/src/sksso/check-access.py` still sends
    `superuser_full_list=true`: older releases need it, and 2026.11 ignores it, so
    the check sees every application on both.
  - `/admin/version/`: `version_latest` is now an object and `version_latest_valid`
    is gone. `version_current` is still a version string, and it is the only field
    the skmesh, skmon, skrac and sksso (capauth) provisioners read. They read it
    through a helper that stops before any write if that ever changes.
  - The `attributes` query parameter is gone from the users and groups lists.
    Nothing in this repo sends it.
  - The tests use response shapes written from the upstream schema, not live
    answers. Run `check-access.py` and one provisioner against a 2026.11 lab
    before the production hop.
- Also in 2026.11:
  - Property mappings must return a dict or `None`.
  - SAML providers require signed logout messages.
  - `user.set_password()` raises. Use password devices.
  - RAC endpoints became devices (the `/rac/endpoints/` API and blueprint model are gone).
  - The event-index migration blocks writes to the events table for about 12 s
    per million events.

## Role gaps to close before raising the framework default

These are framework changes. They are listed here so the version bump can be
gated on them:

1. Done: no `redis` service or `AUTHENTIK_REDIS__*` for 2025.10 and newer.
2. Not needed: the image links `/data/media` to `/media` through 2026.11.0, so
   the existing `/media` mount is correct (see the 2025.12 hop). Recheck when a
   new release changes the Dockerfile.
3. Done: `AUTHENTIK_WEB__BASE_URL` from 2026.8, from the SSO host the role
   already computes, with `sksso.WEB_BASE_URL` as the override.
4. Make `check-access.py` and the `/admin/version/` readers work on 2026.11,
   with tests against recorded 2026.11 responses. Done: both already worked on
   2026.11 (see the 2026.11 section); the tests run them against 2024.4, 2026.8
   and 2026.11 response shapes.
5. Then move `authentik_version` to the newest supported release, by digest,
   with the hop list above in the release notes. A fresh install can start
   there directly; an existing instance on an old version follows this runbook.

## Rollback

There is no downgrade. Stop the stack (or scale `server` and `worker` to 0),
restore the `pg_dump` taken before the failed hop into a fresh database,
restore the media directory copy, set the version back to the previous row and
deploy.
