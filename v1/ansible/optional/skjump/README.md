# skjump

[Apache Guacamole](https://guacamole.apache.org/) on the swarm: an
**agentless** browser jump host. A person signs in through the browser and
opens SSH, RDP or VNC sessions to machines on the networks the swarm can
reach; nothing is installed on those machines. Opt-in: nothing renders or
changes for an instance that never runs `deploy_skjump-<env>.yml`.

Start here: [Deployment](#deployment), then
[Sign-in, SSO and the break-glass admin](#sign-in-sso-and-the-break-glass-admin).
The runbook is [SOP.md](SOP.md); the choice of Guacamole over Nexterm,
Warpgate, Teleport and ShellHub is in
[docs/decisions/skjump.md](../../../../docs/decisions/skjump.md).

## skjump or skrac?

| | skjump (Guacamole) | [skrac](../skrac/README.md) (MeshCentral) |
|---|---|---|
| On the target | nothing: plain SSH, RDP or VNC | an installed meshagent |
| Reaches | hosts the swarm can route to | any enrolled device, behind any NAT |
| Protocols | SSH, RDP, VNC, telnet, Kubernetes exec | its own agent channel (desktop, terminal, files) |
| Good for | servers, network gear, VMs, lab boxes | laptops and desktops in the field, device inventory |
| Credentials | per connection (stored, or prompted) | the agent; no target credentials |

They complement each other: skrac for devices you manage, skjump for
servers you already reach and do not want to put an agent on.

![The connection list after sign-in](../../../../docs/decisions/img/skjump/home.webp)

## Upstream, license and images

- **License.** Apache Guacamole (guacamole-client and guacamole-server) is
  Apache-2.0. Nothing is vendored or rebuilt: the role runs the unmodified
  upstream images.
- **Images.** `guacamole/guacamole` and `guacamole/guacd`, both release
  **`1.6.0`** (published 2025-06-22 and still the latest stable release on
  2026-12-03), and `postgres:18.7-alpine` (server) plus
  `postgres:18.7-bookworm` (dump sidecar and recordings pruner). All are
  multi-arch (amd64, arm64) and pinned by manifest-list digest; the play
  refuses an image without `@sha256:`. Upgrade the web app and guacd
  together: the guacd protocol between them is versioned.
- **No phone-home.** Neither the web app nor guacd calls out by itself.
  guacd only opens the connections people start; the web app talks to
  Postgres and, in OIDC mode, the browser talks to Authentik.

## Design

### Services

| Service | Image | Replicas | What |
|---|---|---|---|
| `guacamole` | `guacamole/guacamole` | **1** | Tomcat web app on `:8080`, served at `/`. The only service on `cloud-public-<env>`. Active sessions live in its memory, so it is one replica. |
| `guacd` | `guacamole/guacd` | 1 | The protocol proxy (`:4822`, overlay only): opens the SSH, RDP and VNC connections and turns them into the Guacamole protocol. Never on the edge network, no router. |
| `postgres` | `postgres:18.7-alpine` | 1 | Users, groups, connections, permissions and history. `stop-first` updates. |
| `postgres-db-backup` | `postgres:18.7-bookworm` | 1 | `pg_dumpall` every `BACKUP_FREQUENCY` seconds into `DUMP_PATH`, gzip, temp file plus rename, prunes after a good dump. |
| `recordings-prune` | `postgres:18.7-bookworm` | 1 | Only with `RECORDING_ENABLED`: deletes recordings older than `RECORDING_KEEP_DAYS` once a day. |

### Placement and data

- Everything lives under `/var/data` by default (NFS on a typical
  instance): the Postgres data dir at `/var/data/runtime/skjump-<env>/postgres`
  (owner 70, `0700`), the dumps at `/var/data/skjump-<env>/database-dump`
  (root `0700`) and recordings at `/var/data/skjump-<env>/recordings`.
- For local disk, set `POSTGRES_PATH`, `DUMP_PATH` or `RECORDING_PATH`
  outside `/var/data` **and** `DATA_NODE`: the play creates the directories
  on that node and pins every service to it. It refuses a local path
  without `DATA_NODE` (Postgres rescheduled to another node would initdb an
  empty cluster there).
- Postgres 18 keeps its data one level down (`/var/lib/postgresql/18/docker`),
  so the bind mount targets `/var/lib/postgresql`. The shared
  `postgres_major_guard` refuses to start on a data dir from another major.

### Schema and the first install

The play generates the schema from the pinned web app image itself
(`/opt/guacamole/bin/initdb.sh --postgresql`), waits for Postgres, and asks
whether `guacamole_entity` exists:

- **First install:** the schema and the bootstrap SQL run in **one
  transaction** (`psql --single-transaction`). Upstream's schema creates
  the admin `guacadmin` with the password `guacadmin`; the bootstrap
  replaces that hash in the same transaction, so the well-known password is
  never committed, not even for a second.
- **Every later deploy:** the bootstrap SQL only. It is idempotent and
  changes nothing when nothing differs.

The bootstrap sets `guacadmin`'s password from `ADMIN_PASSWORD` (salted
SHA-256 exactly as Guacamole stores it; the salt is derived per instance
from secrets, so it is stable across deploys), applies
`LOCAL_ADMIN_DISABLED`, and creates the SSO groups (next section).

### Secrets vs settings

Secrets: `DB_PASSWORD` and `ADMIN_PASSWORD`, 16 or more characters without
whitespace (`openssl rand -hex 24`), required; the play fails closed and
never prints them. They land only in root-only (`0600`) files under
`/var/data/config/skjump-<env>/`. No OIDC client secret exists (see below).
Everything else is a setting with a default.

## Sign-in, SSO and the break-glass admin

`AUTH_MODE` picks one of two modes. The default is **`oidc` when sksso's
vault file sits beside skjump's** (sksso is part of this instance), and
**`local` otherwise**. Set it to choose explicitly.

### AUTH_MODE oidc (default with sksso)

- Guacamole's OpenID extension implements the **implicit flow**
  (`response_type=id_token`): the browser goes to Authentik, comes back to
  `https://<host>/` with a signed id_token, and Guacamole checks it
  against the provider's JWKS. So the Authentik provider is a **public
  client with no client secret**, signs with an asymmetric key, and puts
  the claims into the id_token.
- **Role-owned provisioning** (`AUTHENTIK_PROVISION`, default true): the
  play runs `authentik_provision.py` in a throwaway Python container on
  sksso's network and creates or updates the OAuth2 provider (client id
  `skjump[-env]`, public, implicit grant on Authentik 2026.2 and later,
  strict redirect URI, per-provider issuer) and the application with the
  same slug. The portal tile task then binds who may sign in. The API
  token comes from sksso's vault over stdin, never argv or env. Without
  sksso's network the play warns and skips it.
- **Who may sign in** follows the estate's SSO access standard
  (`SSO_ACCESS`, default `admin-only`: `skadmin` plus
  `app-skjump-admins`). `SSO_ACCESS: app-groups` also admits
  `app-skjump-users`.
- **Who is a Guacamole admin:** Guacamole treats a database group with
  the same name as a group in the id_token's `groups` claim as the same
  group. The bootstrap creates the admin groups (`skadmin`,
  `app-skjump-admins`) as Guacamole groups with **ADMINISTER**, and the user
  groups as plain groups an admin grants connections to. Grant connections
  to groups, not to individual SSO users.
- New SSO users get a database account on first sign-in
  (`AUTO_CREATE_ACCOUNTS`, default true) so their history and per-user
  grants have somewhere to live.
- `OIDC_AUTO_REDIRECT: false` (default) keeps the login form with a
  "Sign in with OpenID" link. `true` sends every visitor straight to
  Authentik; the break-glass form is then unreachable from the browser
  until you set it back.
- The username is the `preferred_username` claim. A database user with the
  same name shares its permissions, so **never create an Authentik user
  called `guacadmin`**.

### AUTH_MODE local

Guacamole accounts only, no Authentik objects, no portal tile groups. A
local-mode vault that also sets an OIDC key, `SSO_HOST_IP`, or a true
`OIDC_AUTO_REDIRECT` / `AUTHENTIK_PROVISION` is refused (the play names the
keys) instead of silently ignoring half of it.

### The break-glass admin

`guacadmin` with `ADMIN_PASSWORD` exists in both modes. The vault is the
source of truth: a password changed in the web UI is reset on the next
deploy. `LOCAL_ADMIN_DISABLED: true` disables the account (SSO only); set
it back to `false` and redeploy to get it back. The brute-force ban is on
(`BAN_MAX_INVALID_ATTEMPTS` failures ban the client address for
`BAN_ADDRESS_DURATION` seconds); `REMOTE_IP_VALVE_ENABLED` makes it see the
real client address from Traefik.

## Traefik and the websocket tunnel

Two routers on the web app, same service, port 8080:

| Router | Rule | Middlewares |
|---|---|---|
| `skjump[-env]` | `Host(<host>)` | `TRAEFIK_MIDDLEWARES` (default `default-no-error-pages@file`) plus `SSO_MIDDLEWARE` when set |
| `skjump[-env]-api` | `Host(<host>) && PathPrefix(/api/)` | `API_MIDDLEWARES` (default = `TRAEFIK_MIDDLEWARES`), **never** `SSO_MIDDLEWARE` |

- The session tunnel is a **websocket** at `/websocket-tunnel`. Traefik
  proxies websocket upgrades with no extra configuration; the router just
  must not run a middleware that rewrites the response (no error-pages, no
  compression). When the websocket is blocked the client falls back to the
  HTTP tunnel under `/tunnel`, which works but is slower.
- **No error pages.** Guacamole's REST API and its HTTP tunnel answer
  4xx/5xx with JSON and `Guacamole-Status-Code` headers the browser app
  reads; the error-pages middleware would replace them and break login
  errors and reconnects. Hence `default-no-error-pages@file`.
- `SSO_MIDDLEWARE` (for example `authentik@file`) adds forward auth on top
  of the app's own login, on the UI router only. The play refuses forward
  auth inside `TRAEFIK_MIDDLEWARES` (it would cover `/api/` too, which
  carries the app's own auth tokens).

## Session recording

Off by default. `RECORDING_ENABLED: true` mounts `RECORDING_PATH` (default
`/var/data/skjump-<env>/recordings`, owner guacd uid 1000, group the web
app's gid 1001, `2750`) into guacd (read-write) and the web app (read-only,
for playback in the history view), and starts `recordings-prune`
(`RECORDING_KEEP_DAYS`, default 30). Recording is per connection: in the
connection's settings, set **Recording path** to
`${HISTORY_PATH}/${HISTORY_UUID}` and tick **Automatically create recording
path**. A recording holds everything shown on screen, typed passwords
included where they are echoed: treat the directory like a secret store.

## Backups

`postgres-db-backup` writes `skjump-<timestamp>.sql.gz` (`pg_dumpall`)
into `DUMP_PATH` every `BACKUP_FREQUENCY` seconds (default 86400) and keeps
`BACKUP_KEEP_DAYS` days (default 7). The dump holds every connection,
including stored target credentials: keep `DUMP_PATH` root-only. Restore is
in [SOP.md](SOP.md). Recordings are files under `RECORDING_PATH`; back them
up with the instance's file backup if you keep them.

## Deployment

```bash
ansible-playbook -i envs/prod/inventory.ini \
  framework/v1/ansible/optional/skjump/deploy_skjump-prod.yml \
  -e target_manager_group=swarm_managers \
  --vault-password-file ~/.vault_pass_env/.<instance>_prod_vault_pass
```

The play: checks the vault (fails on a missing or weak secret, an unknown
`AUTH_MODE`, a contradictory local-mode vault, an unpinned image, forward
auth in `TRAEFIK_MIDDLEWARES`, a local data path without `DATA_NODE`),
creates the directories, writes the env files and the bootstrap SQL,
provisions Authentik (oidc), checks the Postgres major, pre-pulls the
images, deploys stack `skjump-<env>`, initialises the schema on first
install, applies the bootstrap SQL, and creates or updates the portal tile.

## Configuration (vault)

`skjump:` in `optional/group_vars/<env>/skjump-<env>-<domain dashed>-<cluster>_vault.yml`.
Only the two secrets are required.

```yaml
skjump:
  DB_PASSWORD: ""                           # required, 16+ chars, no whitespace; Postgres
  ADMIN_PASSWORD: ""                        # required, 16+ chars, no whitespace; break-glass guacadmin
  CLUSTERNAME: cluster1                     # default: inventory cluster_name
  DOMAIN: example.com                       # default: inventory domain
  CLOUDFLARED: false                        # true: default host is under DOMAIN, not CLUSTERNAME.DOMAIN
  HOSTNAME: ""                              # default skjump[-dev|-staging].<base domain>
  GUACAMOLE_IMAGE: ""                       # default below; must carry @sha256:
  GUACD_IMAGE: ""                           # same release as GUACAMOLE_IMAGE
  POSTGRES_IMAGE: ""
  POSTGRES_BACKUP_IMAGE: ""                 # also runs recordings-prune
  POSTGRES_PATH: ""                         # default /var/data/runtime/skjump-<env>/postgres
  DUMP_PATH: ""                             # default /var/data/skjump-<env>/database-dump
  DATA_NODE: ""                             # pin every service here (required with a local path)
  PLACEMENT_CONSTRAINTS: []                 # default ["node.role == worker"]
  TRAEFIK_MIDDLEWARES: ""                   # default default-no-error-pages@file; no forward auth here
  API_MIDDLEWARES: ""                       # default = TRAEFIK_MIDDLEWARES; /api/ router
  SSO_MIDDLEWARE: ""                        # e.g. authentik@file: extra forward auth, UI router only
  TLS_OPTIONS: ""                           # default "none" = no tls.options label
  AUTH_MODE: ""                             # oidc | local; default oidc with sksso's vault beside this one
  SSO_HOST: ""                              # default sso[-env].<base domain>
  SSO_HOST_IP: ""                           # oidc: pin SSO_HOST to this IP in the web app (extra_hosts)
  OIDC_CLIENT_ID: ""                        # default skjump[-env]; also the Authentik app and tile slug
  OIDC_ISSUER: ""                           # default https://<SSO_HOST>/application/o/<client id>/
  OIDC_AUTHORIZATION_ENDPOINT: ""           # default https://<SSO_HOST>/application/o/authorize/
  OIDC_JWKS_ENDPOINT: ""                    # default <issuer>jwks/
  OIDC_USERNAME_CLAIM: preferred_username
  OIDC_GROUPS_CLAIM: groups
  OIDC_SCOPE: openid email profile
  OIDC_AUTO_REDIRECT: false                 # true: skip the login form, straight to Authentik
  AUTO_CREATE_ACCOUNTS: true                # database account for an SSO user on first sign-in
  LOCAL_ADMIN_DISABLED: false               # true: disable guacadmin (SSO only)
  SSO_ACCESS: admin-only                    # shared SSO access standard: admin-only | app-groups | ...
  SSO_ADMINS_GROUP: ""                      # default app-<slug>-admins
  SSO_USERS_GROUP: ""                       # default app-<slug>-users
  SSO_BASELINE: false                       # shared SSO access standard
  SSO_EXEMPTION: {}                         # shared SSO access standard
  AUTHENTIK_PROVISION: true                 # oidc: create/update the provider and application
  AUTHENTIK_VAULT_FILE: ""                  # default: sksso's vault file next to this one
  AUTHENTIK_INTERNAL_URL: ""                # default http://sksso-<env>_server:9000
  AUTHENTIK_NETWORK: ""                     # default sksso-<env>
  AUTHENTIK_AUTHORIZATION_FLOW: default-provider-authorization-implicit-consent
  AUTHENTIK_INVALIDATION_FLOW: default-provider-invalidation-flow
  AUTHENTIK_SIGNING_KEY: "authentik Self-signed Certificate"
  PROVISIONER_IMAGE: ""                     # default python:3.13.15-alpine@sha256:...
  AUTHENTIK_TILE: true                      # portal tile; when unset: true with sksso's vault beside this one, false without
  AUTHENTIK_TILE_SLUG: ""                   # default = OIDC_CLIENT_ID
  AUTHENTIK_TILE_NAME: SKJump (Guacamole)
  AUTHENTIK_TILE_GROUP: ""                  # legacy single group binding
  AUTHENTIK_TILE_ICON: fa://fa-terminal
  AUTHENTIK_TILE_ICON_NAME: skjump
  AUTHENTIK_TILE_OPEN_IN_NEW_TAB: true
  AUTHENTIK_TILE_DESCRIPTION: SSH, RDP and VNC in the browser
  AUTHENTIK_TILE_CATEGORY: ""
  RECORDING_ENABLED: false
  RECORDING_PATH: ""                        # default /var/data/skjump-<env>/recordings
  RECORDING_KEEP_DAYS: 30
  BAN_MAX_INVALID_ATTEMPTS: 5
  BAN_ADDRESS_DURATION: 300                 # seconds
  LOG_LEVEL: info                           # web app
  GUACD_LOG_LEVEL: info
  TZ: UTC
  DB_WAIT_RETRIES: 60                       # x 10 s waiting for Postgres before the schema step
  HEALTH_CHECK_INTERVAL: 30s
  HEALTH_CHECK_TIMEOUT: 10s
  HEALTH_CHECK_RETRIES: 3
  HEALTH_CHECK_START_PERIOD: 90s
  POSTGRES_HEALTH_START_PERIOD: 300s
  GUACD_CPUS: "2.00"
  GUACD_MEMORY_LIMIT: 1024M
  GUACD_MEMORY_RESERVATION: 64M
  GUACAMOLE_CPUS: "1.00"
  GUACAMOLE_MEMORY_LIMIT: 1024M
  GUACAMOLE_MEMORY_RESERVATION: 256M
  POSTGRES_CPUS: "1.00"
  POSTGRES_MEMORY_LIMIT: 512M
  POSTGRES_MEMORY_RESERVATION: 64M
  LOG_MAX_SIZE: 10m
  LOG_MAX_FILES: "3"
  BACKUP_FREQUENCY: 86400                   # seconds between dumps
  BACKUP_KEEP_DAYS: 7                       # BACKUP_NUM_KEEP is read as a fallback
  BACKUP_NUM_KEEP: ""
  extra_env: {}                             # extra web app env (guacamole.properties keys), e.g. TOTP_ENABLED
```

Default images (full literals in the playbooks and the compose template):

- `guacamole/guacamole:1.6.0@sha256:f344085e618bb05e22b964b0208dbd06d3468275bac70206f93805245e067b40`
- `guacamole/guacd:1.6.0@sha256:8974eaa9ba32f713daf311e7cc8cd7e4cdfba1edea39eed75524e78ef4b08f4f`
- `postgres:18.7-alpine@sha256:0115267ab5a509022df9319c77be365cef335adb71556c75f60f5360ee247e71`
- `postgres:18.7-bookworm@sha256:e742a2668255221388004f3a42b6150a2103f5054ab3a4a93ae9e4f01e551c35`

Networks: override with the flat per-env `skjump_<env>_networks` list.

## Files on the manager

| Path | Mode |
|---|---|
| `/var/data/config/skjump-<env>/skjump.yml` (+ `docker-compose.yml` link) | `0644` |
| `/var/data/config/skjump-<env>/{skjump,postgres,postgres-backup}.env` | `0600` root |
| `/var/data/config/skjump-<env>/bootstrap.sql` | `0600` root |
| `/var/data/config/skjump-<env>/initdb.sql` (upstream schema, no secrets) | `0644` |
| `/var/data/skjump-<env>/deploy` (+ `/var/data/deploy_skjump-<env>` link) | `0755` |

## Networks

| Network | Subnet |
|---|---|
| `skjump-prod` / `-staging` / `-dev` | `172.16.87.0/24` / `172.16.88.0/24` / `172.16.89.0/24` |
| `cloud-public-<env>` | framework-shared Traefik network (web app only) |

guacd reaches targets through the node's own routing (overlay egress), so
a target must be reachable from the swarm node guacd runs on. Pin guacd
with `PLACEMENT_CONSTRAINTS` when only some nodes can reach a network.

## Verification

```bash
docker service ls --filter name=skjump
curl -s -o /dev/null -w '%{http_code}\n' https://<host>/                 # 200
curl -s -o /dev/null -w '%{http_code}\n' https://<host>/api/languages    # 200
```

Tests: `v1/tests/test_skjump_render.py` (the deploy through real Ansible:
defaults, every knob set, the AUTH_MODE default with and without sksso,
the router split and that SSO_MIDDLEWARE never reaches `/api/`, the
bootstrap hash against Guacamole's own formula, recording on and off, and
the failures for missing or weak secrets, unpinned images, a contradictory
local-mode vault and a local path without `DATA_NODE`) and
`v1/tests/test_skjump_authentik_provision.py` (the provisioner against a
fake Authentik API). The render gate (`v1/tests/render/render_playbooks.py`)
renders every env with the example and the every-knob vault.

## Screenshots

From a throwaway local run of the pinned images (local auth, a throwaway
SSH target on the compose network), never production:

![Login page](../../../../docs/decisions/img/skjump/login.webp)
![An SSH session in the browser](../../../../docs/decisions/img/skjump/ssh-session.webp)

More, and the contenders, in [docs/decisions/skjump.md](../../../../docs/decisions/skjump.md).

## Related projects / See also

- [skrac](../skrac/README.md): agent-based remote device management (MeshCentral).
- sksso: Authentik, the OIDC provider and the portal.
- skfenceha: the Traefik edge in front of the web app.
- Upstream: [guacamole.apache.org](https://guacamole.apache.org/),
  [guacamole-client](https://github.com/apache/guacamole-client),
  [guacamole-server](https://github.com/apache/guacamole-server),
  [Docker image docs](https://guacamole.apache.org/doc/gug/guacamole-docker.html),
  [OpenID Connect docs](https://guacamole.apache.org/doc/gug/openid-auth.html).
