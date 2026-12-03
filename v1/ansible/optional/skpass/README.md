# skpass

**Deploys [Vaultwarden](https://github.com/dani-garcia/vaultwarden) (AGPL-3.0) on the swarm: a lightweight server that speaks the Bitwarden client API, so the official Bitwarden browser extensions, desktop apps, mobile apps and CLI work against it, with the Bitwarden web vault bundled.** Accounts by invitation, an argon2-hashed admin page token, optional native OIDC sign-in against Authentik, and a nightly consistent backup.

- **Status:** Active, opt-in. Nothing renders or changes for an instance that never runs `deploy_skpass-<env>.yml`.
- **Maturity-tier:** T0, Classical (see [SOP.md §9](./SOP.md#9-maturity-tier--version-reference)).
- **Version:** framework `v1` tree. Pinned upstream: Vaultwarden `1.37.5` (web vault `2026.10.1`), by digest.
- **Canonical-home:** `v1/ansible/optional/skpass/` in [smilinTux/skstacks](https://github.com/smilinTux/skstacks).
- **Why Vaultwarden:** the comparison with Bitwarden self-hosted, Passbolt CE, Psono and KeePassXC is in [docs/decisions/skpass.md](../../../../docs/decisions/skpass.md).
- **Operating procedures:** [SOP.md](./SOP.md) (build, test, deploy, configuration reference, troubleshooting, runbooks RB-SKPASS-01 to 05).

![The web vault of a local test instance with sample entries](../../../../docs/decisions/img/skpass/vault-list.webp)

*Our local test instance, `vaultwarden/server:1.37.5`, throwaway account and fake sample entries.*

## Quickstart

```bash
# 1. Hash an admin password (type it twice; keep the password in a password manager,
#    put only the printed $argon2id$... string in the vault as skpass.ADMIN_TOKEN)
docker run --rm -it vaultwarden/server:1.37.5 /vaultwarden hash

# 2. Deploy
ansible-playbook -i envs/prod/inventory.ini \
  framework/v1/ansible/optional/skpass/deploy_skpass-prod.yml \
  -e target_manager_group=swarm_managers \
  --vault-password-file ~/.vault_pass_env/.<instance>_prod_vault_pass

# 3. First account: open https://skpass.<cluster>.<domain>/admin, sign in with the
#    admin password, Users, invite your address; then "Create account" on the web
#    vault with that address. Point each Bitwarden app at https://skpass.<cluster>.<domain>.
```

## Start here

| Open this | It is |
|---|---|
| [`deploy_skpass-<env>.yml`](./) | The deploy. Its fail-closed guards: a missing or plaintext `ADMIN_TOKEN`, an unpinned image, half-configured SSO, SMTP or push, forward auth on the client router, a local data path without `DATA_NODE`. |
| [`src/config/skpass/skpass.yml.j2`](./src/config/skpass/skpass.yml.j2) | The stack: `app` and `backup`, the two routers. |
| [`src/config/skpass/skpass.env.j2`](./src/config/skpass/skpass.env.j2) | Vaultwarden's settings, read through `ENV_FILE`. |
| [`src/skpass/skpass-backup`](./src/skpass/skpass-backup) | The backup sidecar's script. |
| [`SOP.md`](./SOP.md) | Build, test, deploy, configuration, troubleshooting, runbooks. |

- **What it owns.** `<DATA_PATH>` (default `/var/data/skpass-<env>/data`): `db.sqlite3` (every account and every vault, end-to-end encrypted by the clients), `attachments/`, `sends/`, `rsa_key.pem` (signs login tokens), `config.json` (admin-page settings). Backups under `<BACKUP_PATH>`.
- **Depends on.** Traefik (skfence or skfenceha). sksso (Authentik) only for the optional web-vault forward auth, native SSO, and the portal tile.
- **Does not do.** Run Postgres or MySQL (SQLite only, see "Design"), relay mobile push without your own Bitwarden installation key, or replace an operator's own offline password store (see the decision record).

## Design

### Services

| Service | Image | Replicas | What |
|---|---|---|---|
| `app` | `vaultwarden/server` | **1, always** | The Rust server plus the bundled web vault on `:80`. One process owns the SQLite file: the replica count is not a knob, and updates are `stop-first`. |
| `backup` | same image and digest (no extra pull) | 1 | `skpass-backup loop`: a consistent archive every `BACKUP_FREQUENCY` seconds. `BACKUP_ENABLED: false` removes it. |

Networks: `skpass-<env>` (both) and `cloud-public-<env>` (`app` only).

### Routers: the Bitwarden clients never meet forward auth

The Bitwarden browser extension, desktop and mobile apps and the CLI talk to
the server with bearer tokens. They carry no Authentik cookie and cannot
follow a forward-auth login redirect, so the paths they call must never sit
behind `authentik@file`. The stack renders two routers on one service:

| Router | Rule | Middlewares |
|---|---|---|
| `skpass[-env]-api` (priority 150) | `Host` and one of `/api/`, `/identity/`, `/notifications/` (the websocket hub), `/events/`, `/icons/`, `/attachments/`, `/alive`, `/app-id.json`, `/.well-known/` | `TRAEFIK_MIDDLEWARES` with each error-pages chain swapped for `default-no-error-pages@file`, CrowdSec kept, **never** `SSO_MIDDLEWARE`; `API_MIDDLEWARES` replaces it whole |
| `skpass[-env]` | `Host` (everything else: the web vault, `/admin`) | `TRAEFIK_MIDDLEWARES`, then `SSO_MIDDLEWARE` when set |

- **Web vault behind SSO (optional).** `SSO_MIDDLEWARE` (default empty, so
  none) puts forward auth in front of the web vault and `/admin` only. People
  then pass Authentik first and Vaultwarden's own login second. The apps keep
  working because their paths are on the other router. Authentik needs a
  forward-auth proxy provider that covers the host (see sksso).
- **Refused:** forward auth inside `TRAEFIK_MIDDLEWARES` or `API_MIDDLEWARES`
  (it would reach the client router). The deploy fails and names the key.
- **Default chain** `default-no-error-pages@file`: skfenceha's error-pages
  middleware would replace Vaultwarden's JSON errors (wrong password, 2FA
  required) with an HTML page the apps cannot read. With sksec, set
  `TRAEFIK_MIDDLEWARES: "crowdsec-bouncer@file,default-no-error-pages@file"`:
  the bouncer then also guards `/identity/connect/token`, the login endpoint.
- Websockets (`/notifications/hub`) need nothing special: Traefik upgrades
  them and Vaultwarden serves them on the same port since 1.29.
- Client addresses: Traefik sets `X-Real-IP`; Vaultwarden trusts it only from
  a non-global address (its `IP_HEADER_TRUSTED_PROXIES=local` default), which
  the overlay is, so the login and admin rate limits see the real client.

### Sign-up, invitations and the first account

`SIGNUPS_ALLOWED: false` (default): nobody can create an account on their
own. `INVITATIONS_ALLOWED: true` (default): an admin invites an address on
`/admin` (Users), or an organization owner invites a member, and that address
can then register. Without SMTP no mail goes out, but the invitation still
works: the person registers on the web vault with the invited address.
`SIGNUPS_DOMAINS_WHITELIST` opens self-signup for listed mail domains only.
`SIGNUPS_ALLOWED: true` is allowed and the play reports it as `OPEN`.

### Admin page token

`ADMIN_TOKEN` is **required** and must be an **argon2id PHC string**. The
deploy fails closed when it is missing, empty, plaintext or malformed, and
never prints it. Generate it with the pinned image:

```bash
docker run --rm -it vaultwarden/server:1.37.5 /vaultwarden hash            # Bitwarden preset (64 MiB, t=3, p=4)
docker run --rm -it vaultwarden/server:1.37.5 /vaultwarden hash --preset owasp
```

Store the printed `$argon2id$v=19$m=...` string in the vault (quote it in
YAML), keep the password itself in your password manager, and sign in on
`/admin` with the password. The env file is single-quoted `KEY='value'`
lines read through Vaultwarden's `ENV_FILE`, so the `$` signs stay literal
(a compose `env_file` would try to interpolate them). Values with a single
quote or a line break are refused.

### Native SSO (OpenID Connect, opt-in)

Vaultwarden has had native OIDC sign-in since `1.35.0` (2025-12-27); the
pinned `1.37.5` has it. Off by default; `SSO_ENABLED: true` turns it on and
then needs `SSO_AUTHORITY`, `SSO_CLIENT_ID` and `SSO_CLIENT_SECRET` (the
deploy refuses it otherwise). Wiring to Authentik (sksso):

1. In Authentik, create an **OAuth2/OpenID provider**: confidential client,
   redirect URI `https://<skpass host>/identity/connect/oidc-signin` (strict),
   a **signing key** selected (RS256; Vaultwarden refuses HS256), no
   encryption key, scopes `openid`, `email`, `profile` and `offline_access`
   (so Vaultwarden gets a refresh token and the session is not cut at the
   access token's lifetime). Bind it to an application whose slug is, for
   example, `skpass`, and bind the groups that may use it.
2. In the vault: `SSO_AUTHORITY: "https://<sso host>/application/o/skpass/"`
   (Authentik's issuer, **with** the trailing slash; it must match the
   discovery document's `issuer` exactly), `SSO_CLIENT_ID`, `SSO_CLIENT_SECRET`.
3. Redeploy. The login page shows "Use single sign-on".

What it does and does not do (upstream wiki): SSO replaces the email and
password step only. **The master password is still required**, because it
is what decrypts the vault on the client; Authentik never sees it.
`SSO_SIGNUPS_ALLOWED` defaults to `false` here (upstream's default is
`true`), so SSO follows the invitation-only rule; `SSO_SIGNUPS_MATCH_EMAIL`
(default `true`) links an SSO login to an existing account with the same
verified email. `SSO_ONLY: true` turns the email/password login off entirely;
keep it off until every user has signed in once with SSO. The Bitwarden
apps offer "Use single sign-on" on their login screen and open a browser for
the Authentik step; upstream notes that the redirect back to the desktop app
can be unreliable with some Linux browsers.

### Data, placement and SQLite

- **SQLite, on purpose.** One family or small team is far below what SQLite
  handles; it is upstream's default, the only engine its `backup` command
  supports, and it keeps the stack at one container. Postgres would add a
  second stateful service and a dump job for no gain at this size. The role
  refuses `DATABASE_URL` in `extra_env`.
- `DATA_PATH` (default `/var/data/skpass-<env>/data`, shared storage) and
  `BACKUP_PATH` (default `/var/data/skpass-<env>/backup`) are bind mounts,
  never named volumes, so a `--prune` redeploy cannot orphan them.
- **`DB_WAL: auto`** (default): SQLite's WAL mode needs shared memory between
  every process that opens the file, which NFS does not provide. WAL is
  therefore **off** when `DATA_PATH` is under `/var/data` and **on** for a
  local path. Upstream notes that turning the setting off does not convert a
  database that already uses WAL: see SOP RB-SKPASS-04 before moving data from
  local disk to NFS.
- For local disk (recommended on a busy instance): set `DATA_PATH` outside
  `/var/data` and `DATA_NODE` to the node that holds it. Both services get
  `node.hostname == <DATA_NODE>`; the play refuses a local path without it.
- `PLACEMENT_CONSTRAINTS` (both services) defaults to `["node.role == worker"]`.

### Admin page settings

Anything saved on `/admin` lands in `<DATA_PATH>/config.json` and
**overrides this role's env file**, sign-up rules included. The deploy warns
when that file exists. Prefer the vault: make changes there, and if someone
saved settings on `/admin`, copy them into the vault and delete
`config.json` (it is backed up).

### Mail and push

- **SMTP** (optional): `SMTP_HOST` and `SMTP_FROM` turn mail on (invitation
  mails, new-device notices, email 2FA, emergency access). `SMTP_USERNAME`
  needs `SMTP_PASSWORD`. skmail or any relay works.
- **Mobile push** (optional): `PUSH_ENABLED: true` with `PUSH_INSTALLATION_ID`
  and `PUSH_INSTALLATION_KEY` from bitwarden.com/host (free). It relays
  through Bitwarden's push service (`PUSH_RELAY_URI`, `PUSH_IDENTITY_URI` for
  the EU region). Off, the mobile apps sync when opened and on refresh;
  browser and desktop clients use the websocket either way.

### Backups

The `backup` sidecar writes `BACKUP_PATH/skpass-<UTC timestamp>.tar.gz`
(root `0600`). Each run:

1. runs `/vaultwarden backup` (SQLite `VACUUM INTO` on a read-only
   connection, consistent while the server runs) and moves the copy out of
   `/data` at once;
2. archives it as `./db.sqlite3` with `attachments/`, `sends/`, `rsa_key*`
   and `config.json` (skipping `icon_cache/` and `tmp/`);
3. checks the archive (gzip and tar read it back, it holds `./db.sqlite3`
   with a SQLite header) and only then renames it into place;
4. prunes archives older than `BACKUP_KEEP_DAYS`, only after a good one.

A failed run keeps every earlier archive and leaves nothing behind. A manual
archive: `docker exec $(docker ps -qf name=skpass-<env>_backup) /bin/sh /usr/local/bin/skpass-backup once`.
With skbackup on the storage host:

```yaml
skbackup:
  copy:
    apps:
      - name: skpass-prod
        newest: [{dir: backup, keep: 2}]
        dump: backup
```

Restore: SOP RB-SKPASS-03.

### Upgrades

Bump `IMAGE` (tag and digest) after reading the upstream release notes, take
an archive (`skpass-backup once`), redeploy. Vaultwarden migrates the schema
on start, so a downgrade is a restore (`probe.yml` marks it
`schema_changing`). Upstream notes for 1.37: invalid config values now stop
start-up, and the bundled web vault 2026.10.1 needs 1.37.x for some
two-step login and emergency access flows.

### Resources

`app`: limit 0.5 CPU / 256M, reservation 32M (measured idle about 15 MiB on
the local test instance). `backup`: 0.25 CPU / 128M. Knobs: `CPUS`,
`MEMORY_LIMIT`, `MEMORY_RESERVATION`.

### Portal tile

On by default, a bookmark to the web vault (`fa://fa-key`, name `SKPass`),
bound through `shared/tasks/sso_access_resolve.yml`. The default
`SSO_ACCESS` is `admin-only`: a password manager for a family or team wants
`SSO_ACCESS: app-groups` (with `SSO_BASELINE`) or `any-account` (which needs
an `SSO_EXEMPTION` record). The tile decides who SEES it, never who can
reach the server. `AUTHENTIK_TILE: false` turns it off.

## Configuration (vault)

`skpass:` in `optional/group_vars/<env>/skpass-<env>-<domain dashed>-<cluster>_vault.yml`.

```yaml
skpass:
  ADMIN_TOKEN: "$argon2id$v=19$m=65540,t=3,p=4$...$..."   # required: `vaultwarden hash`, never plaintext
  CLUSTERNAME: cluster1                     # default: inventory cluster_name
  DOMAIN: example.com                       # default: inventory domain
  CLOUDFLARED: false                        # true: default host is under DOMAIN, not CLUSTERNAME.DOMAIN
  HOSTNAME: ""                              # public host; default skpass[-dev|-staging].<base domain>
  TRAEFIK_MIDDLEWARES: ""                   # default default-no-error-pages@file (both routers, see above)
  API_MIDDLEWARES: ""                       # client router chain; default derived from TRAEFIK_MIDDLEWARES
  SSO_MIDDLEWARE: ""                        # forward auth on the web vault and /admin only; default none
  TLS_OPTIONS: ""                           # default "none" = no tls.options label
  SIGNUPS_ALLOWED: false
  SIGNUPS_VERIFY: false                     # needs SMTP
  SIGNUPS_DOMAINS_WHITELIST: ""             # e.g. "example.com,example.org"
  INVITATIONS_ALLOWED: true
  INVITATION_ORG_NAME: ""                   # name in invitation mails
  ORG_CREATION_USERS: ""                    # "" = everyone, "none", or a comma list of emails
  EMERGENCY_ACCESS_ALLOWED: true
  SENDS_ALLOWED: true
  PASSWORD_HINTS_ALLOWED: false
  SHOW_PASSWORD_HINT: false
  ICON_SERVICE: ""                          # upstream default internal; or bitwarden, duckduckgo, google
  DISABLE_ICON_DOWNLOAD: ""                 # true: the server never fetches site icons
  ADMIN_SESSION_LIFETIME: 20                # minutes
  LOG_LEVEL: info
  TZ: UTC
  DB_WAL: auto                              # auto (off on /var/data, on for a local path) | true | false
  SMTP_HOST: ""                             # set with SMTP_FROM to turn mail on
  SMTP_FROM: ""
  SMTP_FROM_NAME: Vaultwarden
  SMTP_PORT: 587
  SMTP_SECURITY: starttls                   # starttls | force_tls | off
  SMTP_USERNAME: ""
  SMTP_PASSWORD: ""                         # secret, required with SMTP_USERNAME
  SMTP_TIMEOUT: 15
  SSO_ENABLED: false                        # native OIDC (Authentik), see above
  SSO_ONLY: false
  SSO_AUTHORITY: ""                         # https://<sso host>/application/o/<slug>/ (trailing slash)
  SSO_CLIENT_ID: ""
  SSO_CLIENT_SECRET: ""                     # secret, 16+ characters
  SSO_SCOPES: "email profile offline_access"
  SSO_PKCE: true
  SSO_SIGNUPS_ALLOWED: false                # upstream default true; invitation-only here
  SSO_SIGNUPS_MATCH_EMAIL: true
  SSO_ALLOW_UNKNOWN_EMAIL_VERIFICATION: false
  PUSH_ENABLED: false                       # mobile push through Bitwarden's relay
  PUSH_INSTALLATION_ID: ""                  # from bitwarden.com/host
  PUSH_INSTALLATION_KEY: ""                 # secret
  PUSH_RELAY_URI: ""                        # EU region: https://api.bitwarden.eu
  PUSH_IDENTITY_URI: ""                     # EU region: https://identity.bitwarden.eu
  extra_env: {}                             # any other upstream setting, verbatim (not DOMAIN, ADMIN_TOKEN, DATABASE_URL, ...)
  IMAGE: ""                                 # default below; must carry @sha256:
  DATA_PATH: ""                             # default /var/data/skpass-<env>/data
  BACKUP_PATH: ""                           # default /var/data/skpass-<env>/backup
  DATA_NODE: ""                             # pin app + backup to this node (required with a local path)
  PLACEMENT_CONSTRAINTS: []                 # default ["node.role == worker"]
  HEALTH_CHECK_INTERVAL: 30s
  HEALTH_CHECK_TIMEOUT: 10s
  HEALTH_CHECK_RETRIES: 3
  HEALTH_CHECK_START_PERIOD: 30s
  CPUS: "0.50"
  MEMORY_LIMIT: 256M
  MEMORY_RESERVATION: 32M
  BACKUP_ENABLED: true
  BACKUP_FREQUENCY: 86400                   # seconds between archives
  BACKUP_KEEP_DAYS: 7
  BACKUP_START_DELAY: 60
  AUTHENTIK_TILE: true
  AUTHENTIK_TILE_NAME: ""                   # default SKPass
  AUTHENTIK_TILE_SLUG: ""                   # default skpass[-env]
  AUTHENTIK_TILE_ICON: ""                   # default fa://fa-key
  AUTHENTIK_TILE_GROUP: ""                  # deprecated single group; use SSO_ACCESS
  AUTHENTIK_TILE_DESCRIPTION: ""
  AUTHENTIK_TILE_OPEN_IN_NEW_TAB: true
  SSO_ACCESS: admin-only                    # portal tile access, see "Portal tile"
```

Default image: `vaultwarden/server:1.37.5@sha256:4fe17f41...` (full digest in
the playbooks). Networks: override with the flat per-env
`skpass_<env>_networks` list.

## Files on the manager

| Path | Mode |
|---|---|
| `/var/data/config/skpass-<env>/skpass.env` | `0600` (ADMIN_TOKEN, SSO, SMTP and push secrets) |
| `/var/data/config/skpass-<env>/skpass.sh.env` | `0640` |
| `/var/data/config/skpass-<env>/skpass.yml` (+ `docker-compose.yml` link) | `0640` |
| `/var/data/skpass-<env>/deploy` (+ `/var/data/deploy_skpass-<env>` link) | `0755` |
| `/var/data/skpass-<env>/bin/skpass-backup` | `0755` |
| `<DATA_PATH>/` and `<BACKUP_PATH>/` | `0700` root |

## Networks

| Network | Subnet |
|---|---|
| `skpass-prod` / `-staging` / `-dev` | `172.16.72.0/24` / `172.16.73.0/24` / `172.16.74.0/24` |
| `cloud-public-<env>` | framework-shared Traefik network |

## Verification

```bash
docker service ls --filter name=skpass
curl -s https://<host>/alive                  # a timestamp
curl -s -o /dev/null -w '%{http_code}\n' https://<host>/api/config   # 200, also with SSO_MIDDLEWARE set
ls -l <BACKUP_PATH>                           # skpass-<timestamp>.tar.gz, newest within BACKUP_FREQUENCY
```

Tests: `v1/tests/test_skpass_render.py` (the deploy through real Ansible:
defaults, every knob, the client router never carrying forward auth, every
refusal) and `v1/tests/test_skpass_backup.py` (the backup script for real
against a SQLite database: a good archive, failed copies, retention).

## Screenshots

| | |
|---|---|
| ![Login](../../../../docs/decisions/img/skpass/login.webp) | ![Admin page, users](../../../../docs/decisions/img/skpass/admin-users.webp) |

*Our local test instance, `vaultwarden/server:1.37.5`, throwaway account, fake data.* More in the [decision record](../../../../docs/decisions/skpass.md#screenshots).

## Related projects / See also

- ⬆️ **Depends on:** [skfence / skfenceha](../../../../docs/v1-service-catalog.md#skfence) (Traefik); [sksso](../../../../docs/v1-service-catalog.md#sksso) (Authentik) for the optional forward auth, native SSO and the tile.
- ↔️ **Sibling:** [skmail](../../../../docs/v1-service-catalog.md#skmail), an SMTP relay for invitations and 2FA mail; [skbackup](../../../../docs/v1-service-catalog.md#skbackup), which copies the archives off the node.
- ↔️ **Same router pattern:** [skgym](../skgym/README.md) and [skrac](../skrac/README.md) keep their machine paths outside forward auth the same way.
- 📐 **Decision record:** [docs/decisions/skpass.md](../../../../docs/decisions/skpass.md).

*License: this role is part of the framework. The upstream server it deploys, Vaultwarden, is AGPL-3.0 and is referenced by image only: nothing from it is vendored. Vaultwarden is not affiliated with Bitwarden, Inc.; "Bitwarden" is their trademark.*
