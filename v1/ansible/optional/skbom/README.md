# skbom

**Deploys [OWASP Dependency-Track](https://github.com/DependencyTrack/dependency-track) (Apache-2.0) on the swarm: an SBOM store that matches every uploaded SBOM continuously against NVD/GHSA/OSV.** This is the image-patching half of the wider [skpatch program](../../../../docs/skpatch-program.md); the host-patching half (Linux package updates over SSH) is the separate `skpatch-hosts` role. **Maturity tier:** T0, Classical (see "Honest claims"). **Version phase:** framework `v1` tree (see this repo's own [Versions table](../../../../README.md#versions): "Published, one service at a time", not the generic ecosystem `VERSION_LIFECYCLE` "Legacy" phase).

Opt-in: nothing renders or changes for an instance that never runs
`deploy_skbom-<env>.yml`.

## Quickstart

```bash
ansible-playbook -i envs/prod/inventory.ini \
  framework/v1/ansible/optional/skbom/deploy_skbom-prod.yml \
  -e target_manager_group=swarm_managers \
  --vault-password-file ~/.vault_pass_env/.<instance>_prod_vault_pass
```

Full detail (build, test, deploy, configuration, API, troubleshooting) is
in **[SOP.md](./SOP.md)**.

## Upstream, license and image

- **License.** Dependency-Track itself is Apache-2.0: both images are
  vendored by reference only, nothing is rebuilt.
- **Images.** `dependencytrack/apiserver` and `dependencytrack/frontend`,
  release **`4.14.8`** (2026-12-09, the last planned 4.x release; v5 is a
  separate, incompatible major line upstream maintains in parallel, see
  "Why 4.x, not 5.x" below), both multi-arch and pinned by the
  manifest-list digest. Postgres is `postgres:18.7-alpine`, the exact
  same literal [skflow](../skflow/) defaults to, so the two roles share a
  layer on any node that runs both; the dump sidecar uses `postgres:18.7-bookworm`
  (the Debian variant, because its dump loop needs bash), also matching
  skflow. The play refuses any of the four without `@sha256:`.
- **Why 4.x, not 5.x.** At the time this role was written, Dependency-
  Track 5.x had shipped (5.2.1) alongside 4.x still receiving stable
  releases (4.14.7) and support through v4's documented end-of-life in
  December 2026. 4.x was the conservative choice for a first release of
  this role; a 5.x migration is a separate, deliberate change (new
  architecture, its own upgrade path), not a drive-by version bump.
- **4.x end of life.** Upstream security support for 4.x ended on
  2026-12-09, the day it shipped 4.14.8, which fixes a high severity flaw in
  the OIDC login (GHSA-58v4-33qg-wxj8). Every instance should take 4.14.8 now
  (an instance with `OIDC_ENABLED: true` especially), then plan the move to
  5.x: it is a manual, offline migration (v4 must be 4.14.2 or newer and
  stopped), not an image swap. Do not point `APISERVER_IMAGE`/`FRONTEND_IMAGE`
  at a 5.x tag on a running 4.x database.
- **5.x (opt-in, `DTRACK_MAJOR: 5`).** The role can run Dependency-Track
  5.2.3 (`dependencytrack/apiserver` and `dependencytrack/frontend`, same
  names, pinned by digest) after the offline migration in
  [MIGRATING-TO-V5.md](./MIGRATING-TO-V5.md). v5 gets its own database
  (`DB_NAME_V5`, default `dtrack5`) in the same Postgres, `DT_*` config
  instead of `ALPINE_*`, and its health on the management port 9000. The
  deploy refuses `DTRACK_MAJOR: 5` until `V5_DATABASE` says the database is
  `migrated` or `fresh`, and refuses an image whose major does not match.
- **Phone-home.** Not audited for this role. Review the instance's own
  Dependency-Track settings after the first deploy if this matters for a
  given estate.

## How this fits the program

`skbom` is the CVE register the wider [skpatch program](../../../../docs/skpatch-program.md)
is built around: a Trivy SBOM scan (planned, an `skflow` `f/skpatch` flow)
uploads a CycloneDX SBOM per image per estate, and Dependency-Track
matches it continuously against NVD/GHSA/OSV instead of a hand-kept
register that can only ever be as current as the last person who updated
it. See `docs/skpatch-program.md` for the cadence/policy table and what
is live today versus still planned (this role itself, and its upstream
images, are live the day it is deployed; the automation that feeds it
SBOMs on a schedule is still planned).

## Design

### Two services, one host, split by path

`apiserver` (the Java API, holds the data and does the CVE matching) and
`frontend` (a static SPA, nginx, that calls the API from the browser) are
two separate Swarm services, not one service proxying to the other
(unlike [skgym](../skgym/), whose `web` container's own nginx config
proxies `/api/` to its `api` sibling internally). Traefik is told about
both directly: `PathPrefix(`/api`)` routes to `apiserver`, everything
else routes to `frontend`, each with its own
`traefik.http.services.<name>.loadbalancer.server.port=8080` label on
its own service. `frontend`'s `API_BASE_URL` points the browser at this
same host, so the browser's own `/api/...` calls land on `apiserver`
through the same router split.

### Data

| Path | What |
|---|---|
| `/var/data/skbom-<env>/apiserver-data` (`APISERVER_DATA_PATH`) | apiserver's `/data`: its own secret/keystore (encrypts any integration credentials it stores) and uploaded plugin state. Owned `1000:1000` (the image runs as uid 1000 directly, no root entrypoint step to chown it itself, confirmed against the live image). |
| `/var/data/runtime/skbom-<env>/postgres` (`POSTGRES_PATH`) | Postgres data: every SBOM, every project, every finding. |
| `/var/data/skbom-<env>/database-dump` (`DUMP_PATH`) | `pg_dumpall` archives for skbackup. |

`/var/data` is shared storage on every node, so any service can land on
any node matching `PLACEMENT_CONSTRAINTS` (default
`node.labels.skbom == true`, **not** the bare `node.role == worker` most
other optional roles default to: this app's apiserver needs a
3-4G-heap-sized node, see "Sizing" below, so it is placed only on a node
an operator has explicitly labelled, not any worker at random). To keep
Postgres on a node's local disk instead, set `POSTGRES_PATH`/`DUMP_PATH`
to local paths **and** `DATA_NODE` to that node; the same rule covers
`APISERVER_DATA_PATH`. The play refuses a local path without `DATA_NODE`
(Swarm would otherwise reschedule apiserver or Postgres onto an empty
directory: apiserver would mint a fresh secret/keystore and Postgres
would `initdb` a fresh, empty cluster, losing every stored finding).

### Sizing

`apiserver`'s default `EXTRA_JAVA_OPTIONS` is `-Xmx3g` and its default
memory limit is `4096M` (reservation `1024M`), sized for an 8GB node with
headroom for Postgres and the frontend alongside it. Label the intended
node `skbom=true` (`docker node update --label-add skbom=true <node>`)
before deploying, or the default placement constraint matches nothing
and the stack never schedules.

### Health checks

- `apiserver`: `GET /health` on `:8080`, unauthenticated. Confirmed
  against a live container (not assumed from documentation, which does
  not cover this): a healthy instance with Postgres reachable answers
  `{"status":"UP","checks":[{"name":"database","status":"UP",...}]}`.
  The apiserver image ships `curl` (Debian trixie base); `/api/version`
  is a second unauthenticated endpoint that also works, used in this
  README's verification command.
- `apiserver` on 5.x (`DTRACK_MAJOR: 5`): the image's own check, `wget` on
  `http://127.0.0.1:9000/health` (the management port; 8080 is the API only).
  Traefik's load-balancer check uses `/health/ready` on port 9000. Neither
  router exposes 9000, so `/metrics` there stays internal.
- `frontend`: `wget --spider` on `/` (nginx, Alpine base, ships both
  `curl` and `wget`).
- `postgres`: `pg_isready`, with a 300s start period
  (`POSTGRES_HEALTH_START_PERIOD`): first-boot initdb over NFS `/var/data`
  took about 2.5 minutes on one estate, and a 30s window let Swarm kill it half-way,
  leaving a cluster without its `pg_hba` host line or the app role.

Neither image needed the Node-one-liner workaround
[sksec-web](../sksec-web/) needed for a thin image with no HTTP client at
all; both ship a real one, confirmed by inspecting the actual images, not
assumed from either role's own precedent.

### Sign-in gate (`AUTH_MODE`, default `sso`)

The web UI router (the frontend) gets Authentik forward auth by default:
`AUTH_MODE: sso` appends `SSO_MIDDLEWARE` (default `authentik@file`) to
its middleware chain, so an estate without a domain-wide forward-auth
catch-all does not publish Dependency-Track's login page to the internet.
`AUTH_MODE: local` drops it and leaves only Dependency-Track's own login,
for an estate that already gates the host some other way; setting
`SSO_MIDDLEWARE` with `local` fails the play, and so does any other
`AUTH_MODE` value. The `-api` router never gets forward auth: CI uploads
SBOMs with an `X-Api-Key` header, and the API server refuses an
unauthenticated call on its own.

### OIDC login (optional, off by default)

Dependency-Track has its own OIDC login (not a forward-auth proxy like
most dashboards in this catalog): set `OIDC_ENABLED: true` plus
`OIDC_ISSUER` and `OIDC_CLIENT_ID` (one Authentik OIDC application,
public/SPA client, trusted by both `apiserver` and `frontend` with the
same issuer and client id). The play refuses `OIDC_ENABLED: true` with
either of those two empty; it does not refuse enabling OIDC alongside the
local username/password login, which Dependency-Track keeps available
side by side (same as most of its own documented deployments). Without
`OIDC_ENABLED`, the app's own local admin login is the only path in.

### Vulnerability sources (OSV, enabled by the role)
Dependency-Track ships with NVD as its only enabled source. NVD matches components by CPE, and a Trivy
CycloneDX SBOM carries package URLs (purls) and no CPEs, so with NVD alone every project shows zero
vulnerabilities however many components it has (seen on 4.14.7: 100 projects, hundreds of components each,
none matched). The OSV source matches by purl, so after the stack deploys the role enables it:
`vuln-source` / `google.osv.enabled` set to a semicolon list of ecosystems and
`google.osv.alias.sync.enabled` set to `true`, through the admin API
(`POST /api/v1/configProperty/aggregate`). Dependency-Track keeps these in its database, not in the
environment, so a fresh skbom loses them and the next deploy puts them back.

- The step logs in as `ADMIN_USERNAME` (default `admin`) with `ADMIN_PASSWORD` from the vault, from a
  throwaway container on the stack's overlay network, waiting up to `OSV_WAIT_SECONDS` for the apiserver
  `/health` first. The password goes in on stdin, every task that carries it is `no_log`, and the script
  prints status lines only. It reads the current settings and writes only what differs, so a rerun says
  `osv: unchanged`.
- Without `ADMIN_PASSWORD` the step says so and does nothing; the deploy does not fail. Dependency-Track
  forces a password change at the very first `admin` login: do that once in the UI and put the new password
  in the vault.
- `OSV_ECOSYSTEMS` overrides the default list (`Go;npm;PyPI;Maven;crates.io;Alpine;Debian;Ubuntu;NuGet;Packagist;RubyGems;Wolfi`),
  as a semicolon string or a YAML list. `OSV_ENABLED: false` skips the step.
- **The first OSV mirror takes hours.** Dependency-Track downloads one advisory archive per ecosystem and
  imports it on its own schedule, so right after the first deploy the projects still show no OSV findings.
  Expect them to appear over the following hours, and do not rerun the deploy to "fix" that. The enabled
  ecosystems show under Administration, Vulnerability Sources, Google OSV in the UI.

### Backups

`postgres-db-backup` runs `pg_dumpall` every `BACKUP_FREQUENCY` (seconds,
default 86400) into `DUMP_PATH`, the identical dump loop skflow's own
sidecar runs (temp file renamed only on success, pruned only after a good
dump). Point skbackup at `/var/data/skbom-<env>/database-dump`. The
`apiserver-data` directory (the secret/keystore) is not covered by this
loop; add it to skbackup separately if an instance wants it recoverable
without regenerating a fresh keystore (which, note, makes any previously
stored integration credential unreadable, the same risk skpatch-hosts's own
`LUDASH_ENCRYPTION_KEY` carries).

## Upgrading Postgres to 18

Framework default: `postgres:18.7-alpine` for the server and `postgres:18.7-bookworm` for the dump sidecar
(both pinned `tag@sha256:digest`). Until this release the default was 17.12. Postgres 18 is the major
whose `ssl_groups` can offer the hybrid post-quantum key exchange on a database link (see
[docs/PQC.md](../../../../docs/PQC.md#postgres-majors-and-the-hybrid-key-exchange)). **Postgres 18
cannot open a 17 data directory, and an upgrade is never automatic.**

- **Fail-closed guard.** Before any directory, env file, compose file or deploy script is written
  (tagged `always`), `shared/tasks/postgres_major_guard.yml` reads
  `PG_VERSION` under `<skbom.POSTGRES_PATH, default /var/data/runtime/skbom-<env>/postgres>` and stops the play when the data on disk is another major than
  `skbom.POSTGRES_IMAGE`. The running stack and its files are left untouched. Fresh installs (no `PG_VERSION`) pass.
  **Doing nothing is safe**: an existing 17 instance on the new default is refused with a message
  naming this section, and keeps running 17.
- **Data layout.** 18+ images keep the cluster in `/var/lib/postgresql/<major>/docker` and declare
  `VOLUME /var/lib/postgresql`, so for an 18+ `POSTGRES_IMAGE` the compose file mounts the data
  directory at `/var/lib/postgresql`; a 17 or older image keeps `/var/lib/postgresql/data` (a 17 pin
  renders exactly what the previous default did). Never mount `/var/lib/postgresql/data` under an 18 image: the real data would
  land on an anonymous volume.
- **To stay on 17** (for now), pin both knobs to the previous defaults:

  ```yaml
  skbom:
    POSTGRES_IMAGE: "postgres:17.12-alpine@sha256:f9cf3e1f0066f0eb0c48707d864f0ac5941e9ff454a072077d97a4d278d07d73"
    POSTGRES_BACKUP_IMAGE: "postgres:17.12-bookworm@sha256:837bed18782820fe967067cb5328b02b0d9992c1be9a37ee0c9c492cfc03af3b"
  ```

- **Move to 18 by dump and restore only** (below). The sidecar stays the Debian variant (it needs
  bash) and its major must match the server's.

### Runbook: dump and restore (17 to 18)

All commands run on the swarm manager (with `DATA_NODE` set, run the `mv`/`mkdir` on that node);
`<stack>` is `skbom-<env>`. Writers (`apiserver`, `frontend`) are down from step 1 to step 4.

1. **Dump from the running 17:** `docker service scale <stack>_apiserver=0 <stack>_frontend=0`, then
   `docker exec "$(docker ps -q -f name=<stack>_postgres)" pg_dumpall -U <DB_USERNAME, default dtrack> > /var/data/skbom-<env>/database-dump/pre-pg18.sql`
   and check the file ends with `PostgreSQL database cluster dump complete`. It holds password hashes: keep it `0600`.
2. **Stop the stack and move the old data aside** (the rollback copy): `docker stack rm <stack>`,
   `mv <skbom.POSTGRES_PATH, default /var/data/runtime/skbom-<env>/postgres> <skbom.POSTGRES_PATH, default /var/data/runtime/skbom-<env>/postgres>.pg17`, `mkdir -p <skbom.POSTGRES_PATH, default /var/data/runtime/skbom-<env>/postgres> && chown 70:70 <skbom.POSTGRES_PATH, default /var/data/runtime/skbom-<env>/postgres>` (uid 70 = `postgres` in the alpine image).
3. **Remove the 17 pins** of `POSTGRES_IMAGE` and `POSTGRES_BACKUP_IMAGE` (the defaults are 18) and deploy. The guard sees an empty
   directory and passes; the 18 image initialises `<skbom.POSTGRES_PATH, default /var/data/runtime/skbom-<env>/postgres>/18/docker`. Wait for `postgres` to be healthy.
4. **Stop the app again, drop the fresh database, restore and verify.** Step 3 started Dependency-Track, which
   migrated the empty 18 cluster, and the backup sidecar could dump that empty database, so first
   `docker service scale <stack>_apiserver=0 <stack>_frontend=0 <stack>_postgres-db-backup=0`, then in the postgres container
   `psql -U <DB_USERNAME, default dtrack> -d postgres -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = 'dtrack' AND pid <> pg_backend_pid()" -c 'DROP DATABASE "dtrack"'`.
   Restore the whole dump: `docker exec -i <postgres container> psql -U <DB_USERNAME, default dtrack> -d postgres < .../pre-pg18.sql`
   (an `already exists` error for the bootstrap role is expected; one about the `dtrack` tables means the drop did not run), check
   `SHOW server_version`, scale the writers and `<stack>_postgres-db-backup` back up and check `/health` on the apiserver and the project list in the UI.
5. **Clean up** after a few days of good operation: remove `<skbom.POSTGRES_PATH, default /var/data/runtime/skbom-<env>/postgres>.pg17` and the dump file.

**Rollback.** `docker stack rm <stack>`, move the new directory aside, move `.pg17` back, pin both knobs
to the 17 images above, redeploy. A deploy run before step 2 is stopped by the guard with a message naming this
section: that is intended, not a fault.

## Configuration (vault)

`skbom:` in `optional/group_vars/<env>/skbom-<env>-<domain dashed>-<cluster>_vault.yml`
(or `skbom-<env>_vault.yml`). Every key this role reads; SOP.md §6 carries
the same block alongside the build/test/deploy/troubleshooting procedure.

```yaml
skbom:
  # REQUIRED (no default)
  DB_PASSWORD: ""                           # 16+ chars; Postgres password. Secret.

  # optional
  CLUSTERNAME: cluster1                     # default: inventory cluster_name
  DOMAIN: example.com                       # default: inventory domain
  CLOUDFLARED: false                        # true: default host is under DOMAIN, not CLUSTERNAME.DOMAIN
  HOSTNAME: ""                              # public host; default skbom[-dev|-staging].<base domain>
  APISERVER_IMAGE: ""                       # default dependencytrack/apiserver:4.14.8@sha256:...; must carry @sha256:
  FRONTEND_IMAGE: ""                        # default dependencytrack/frontend:4.14.8@sha256:...; must carry @sha256:
  POSTGRES_IMAGE: ""                        # default postgres:18.7-alpine@sha256:...; must carry @sha256: (same literal as skflow's default)
  POSTGRES_BACKUP_IMAGE: ""                 # dump sidecar, default postgres:18.7-bookworm@sha256:...; must carry @sha256:
  DB_USERNAME: dtrack                       # Postgres role name AND ALPINE_DATABASE_USERNAME
  DB_NAME: dtrack                           # Postgres database name
  # Dependency-Track 5.x (MIGRATING-TO-V5.md). Leave all three unset to stay on 4.x.
  DTRACK_MAJOR: 4                           # 4 (default) or 5: picks the default images, ALPINE_* vs DT_* config, health port and database
  V5_DATABASE: ""                           # required with DTRACK_MAJOR 5: migrated (v4 migrator has loaded DB_NAME_V5) or fresh (new install)
  DB_NAME_V5: dtrack5                       # v5's own database, next to DB_NAME (never the same name; v4's stays for rollback)
  EXTRA_JAVA_OPTIONS: "-Xmx3g"               # apiserver JVM heap; the target node has 8GB
  LOGGING_LEVEL: INFO                       # apiserver LOGGING_LEVEL
  TZ: UTC
  # OIDC login (Dependency-Track's own, not a forward-auth proxy) - OFF by
  # default. All-or-nothing: OIDC_ENABLED: true needs OIDC_ISSUER and
  # OIDC_CLIENT_ID both set, or the deploy refuses.
  OIDC_ENABLED: false
  OIDC_ISSUER: ""                           # e.g. https://sso.example.com/application/o/skbom/
  OIDC_CLIENT_ID: ""                        # one Authentik OIDC app (public/SPA client), used by apiserver AND frontend
  OIDC_USERNAME_CLAIM: preferred_username    # apiserver ALPINE_OIDC_USERNAME_CLAIM
  OIDC_TEAMS_CLAIM: groups                  # apiserver ALPINE_OIDC_TEAMS_CLAIM
  OIDC_USER_PROVISIONING: true              # apiserver ALPINE_OIDC_USER_PROVISIONING
  OIDC_TEAM_SYNCHRONIZATION: false          # apiserver ALPINE_OIDC_TEAM_SYNCHRONIZATION
  OIDC_LOGIN_BUTTON_TEXT: "Login with SSO"  # frontend's login button label
  EXTRA_ENV: {}                             # extra apiserver env vars (map), written to apiserver.env
  PLACEMENT_CONSTRAINTS: ["node.labels.skbom == true"]   # NOT node.role == worker; label a node first
  DATA_NODE: ""                             # required when APISERVER_DATA_PATH/POSTGRES_PATH/DUMP_PATH are outside /var/data
  APISERVER_DATA_PATH: ""                   # default /var/data/skbom-<env>/apiserver-data
  POSTGRES_PATH: ""                         # default /var/data/runtime/skbom-<env>/postgres
  DUMP_PATH: ""                             # default /var/data/skbom-<env>/database-dump
  TRAEFIK_MIDDLEWARES: ""                   # default default-no-error-pages@file (both routers)
  AUTH_MODE: "sso"                         # sso (default): SSO_MIDDLEWARE on the web UI router; local: Dependency-Track's own login only
  SSO_MIDDLEWARE: ""                       # default authentik@file; only with AUTH_MODE sso; never on the -api router
  TLS_OPTIONS: ""                           # default "none" = no tls.options label (Traefik default options, skstacks #463)
  APISERVER_CPUS: "2.00"
  APISERVER_MEMORY_LIMIT: 4096M
  APISERVER_MEMORY_RESERVATION: 1024M
  FRONTEND_REPLICAS: 1
  FRONTEND_CPUS: "0.50"
  FRONTEND_MEMORY_LIMIT: 256M
  FRONTEND_MEMORY_RESERVATION: 64M
  POSTGRES_CPUS: "1.00"
  POSTGRES_MEMORY_LIMIT: 1024M
  POSTGRES_MEMORY_RESERVATION: 256M
  POSTGRES_HEALTH_START_PERIOD: 300s       # first-boot initdb on NFS can take minutes; 30s killed it on one estate
  HEALTH_CHECK_INTERVAL: 30s
  HEALTH_CHECK_TIMEOUT: 10s
  HEALTH_CHECK_RETRIES: 3
  HEALTH_CHECK_START_PERIOD: 90s            # apiserver's first boot runs schema migrations
  BACKUP_FREQUENCY: 86400                   # seconds between dumps
  BACKUP_KEEP_DAYS: 7                       # BACKUP_NUM_KEEP is accepted as a fallback
  LOG_MAX_SIZE: 10m
  LOG_MAX_FILES: 3
  OSV_ENABLED: true                         # false: leave Dependency-Track's vulnerability sources alone
  ADMIN_USERNAME: admin                     # the Dependency-Track account the OSV step logs in as
  ADMIN_PASSWORD: ""                        # its password (set once in the UI; the first login forces a change). Secret. Unset: OSV is not applied
  OSV_ECOSYSTEMS: ""                        # google.osv.enabled: "Go;npm;PyPI;..." or a list; default Go;npm;PyPI;Maven;crates.io;Alpine;Debian;Ubuntu;NuGet;Packagist;RubyGems;Wolfi
  OSV_ALIAS_SYNC: true                      # google.osv.alias.sync.enabled
  OSV_WAIT_SECONDS: 600                     # how long to wait for the apiserver /health before the OSV step
  PROVISIONER_IMAGE: ""                     # throwaway container for the OSV step, default python:3.13.15-alpine@sha256:...
  AUTHENTIK_TILE: true                      # false opts out of the portal tile
  AUTHENTIK_TILE_SLUG: ""                   # default skbom[-env]
  AUTHENTIK_TILE_NAME: "SKBom (Dependency-Track)"
  AUTHENTIK_TILE_GROUP: "skadmin"
  AUTHENTIK_TILE_ICON: "fa://fa-shield-alt"
  AUTHENTIK_TILE_ICON_FILE: "icon.png"
  AUTHENTIK_TILE_ICON_NAME: "skbom"
  AUTHENTIK_TILE_OPEN_IN_NEW_TAB: true
  AUTHENTIK_TILE_DESCRIPTION: ""
```

## Related projects / See also

- ⬆️ **Depends on:** [skfence / skfenceha](https://github.com/smilinTux/skstacks/blob/main/docs/v1-service-catalog.md#skfence), Traefik ingress every router here assumes.
- ⬇️ **Part of:** [the skpatch program](../../../../docs/skpatch-program.md): this role is the image-patching half's CVE register; the planned `skflow` `f/skpatch` flows feed it SBOMs on a schedule.
- ↔️ **Sibling:** [skpatch-hosts](../skpatch-hosts/), the host-patching half of the same program.
- ↔️ **Sibling:** [skflow](https://github.com/smilinTux/skstacks/blob/main/docs/v1-service-catalog.md#skflow), Windmill, the engine the program's `f/skpatch`/`f/skrelease`/`f/ops` flows run on; this role's Postgres image default is copied from it on purpose.
- ↔️ **Sibling:** [skgym](../skgym/), another two-image role behind one host, routed differently: its `web` proxies to `api` internally, this role's Traefik routes to both services directly.
- 📐 **Standards:** [sk-standards](https://github.com/smilinTux/sk-standards), the doc/SOP, architecture & data-flow, and cryptography standards this README and its SOP follow.

*License: this role is Apache-2.0 (the framework's own license). The
upstream application it deploys, Dependency-Track, is also Apache-2.0,
referenced by image reference only: nothing from it is vendored.*

## Data directories

A deploy creates this role's data directories only when they are missing. It
never changes the owner, group or mode of an existing one, because the service
that writes it owns it after the first start. If a directory has the wrong
owner, fix it by hand once.
