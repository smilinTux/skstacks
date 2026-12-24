# skbook (BookStack wiki)

BookStack (the LinuxServer.io image) plus its supporting MariaDB database and
a `db-backup` sidecar, on Docker Swarm. Modeled structurally on
[skmem-pg](../skmem-pg) (app + db + backup) and the Traefik router-hook
convention from [skhub](../skhub)/[skdash](../skdash).

## Architecture

- Services: `bookstack` (app), `db` (MariaDB), `db-backup` (mysqldump sidecar)
- Networks: `skbook-<env>` (internal, app to db to backup), `cloud-public-<env>`
  (external, shared with Traefik - see the framework README's "Instance
  contract")
- Bind mounts:
  - `/var/data/skbook-<env>/config:/config` (BookStack app data)
  - `/var/data/runtime/skbook-<env>/db:/var/lib/mysql` (MariaDB data, a local
    bind on the manager, not NFS, so MariaDB never does file locking over
    a network filesystem)
  - `/var/data/skbook-<env>/database-dump:/dump` (backup sidecar output)

## Overlay network subnets

| Network | Env | Subnet |
|---|---|---|
| `skbook-dev` | dev | `172.16.220.0/24` |
| `skbook-staging` | staging | `172.16.221.0/24` |
| `skbook-prod` | prod | `172.16.153.0/24` |
| `cloud-public-dev` | dev | `172.16.202.0/24` (shared) |
| `cloud-public-staging` | staging | `172.16.201.0/24` (shared) |
| `cloud-public-prod` | prod | `172.16.200.0/24` (shared) |

## Deploy race safety

Every `deploy_skbook-<env>.yml` selects a single manager
(`hosts: selected_manager_group`, via `select_manager_node.yml`) for all real
work, in dev, staging and prod alike. A play targeting the whole manager
group would run `docker stack deploy` from every manager in parallel on
first creation, racing on the shared `/var/data` tree.

## Required instance vars (vault)

`skbook-<env>_vault.yml` (see the framework README's "Instance contract" for
the lookup path):

```yaml
skbook:
  # REQUIRED - no framework default, these are all estate-specific
  MYSQL_ROOT_PASSWORD: "..."
  DB_DATABASE: bookstack
  DB_USER: bookstack
  DB_PASSWORD: "..."
  APP_KEY: "base64:..."            # Laravel app key - generate once, then pin it
  CLUSTERNAME: "<your-cluster-name>"
  DOMAIN: "<your-domain>"

  # optional
  PUID: 1000                        # default: 1000
  PGID: 1000                        # default: 1000
  TZ: UTC                            # default: UTC
  APP_URL: "https://wiki.example.com"  # default: derived host rule below
  DB_PORT: 3306                      # default: 3306
  BOOKSTACK_VERSION: v26.09-ls285    # default shown
  EXPORT_PAGE_SIZE: letter           # default: letter
  BACKUP_FREQUENCY: 86400            # default: 86400 (seconds)
  BACKUP_NUM_KEEP: 7                 # default: 7
  # BACKUP_TIME: "03:00"              # optional: fixed daily run HH:MM, unset = today's sleep-BACKUP_FREQUENCY loop (byte-identical render)
  # BACKUP_TZ: America/New_York       # optional: IANA zone for BACKUP_TIME, default UTC, DST-correct
  replicas: 1                        # default: 1

  # mail (SMTP) - all optional, only rendered if MAIL_HOST is set
  MAIL_HOST: "smtp.example.com"
  MAIL_DRIVER: smtp                  # default: smtp
  MAIL_PORT: 587                     # default: 587
  MAIL_USERNAME: "..."
  MAIL_PASSWORD: "..."
  MAIL_ENCRYPTION: tls               # default: tls
  MAIL_FROM: "bookstack@example.com" # default: bookstack@<cluster>.<domain>

  # SSO / OIDC - OFF by default
  ENABLE_SSO: false                  # default: false
  OIDC_NAME: SSO                     # default: SSO
  OIDC_CLIENT_ID: "..."              # required if ENABLE_SSO is true
  OIDC_CLIENT_SECRET: "..."          # required if ENABLE_SSO is true
  OIDC_ISSUER: "https://sso.example.com"  # required if ENABLE_SSO is true

  # Traefik router hooks - never hardcoded, empty/unset by default
  router_middlewares: []             # appended after the built-in router
  router_middlewares_pre: []         # prepended before the built-in router
  tls_options: ""                    # e.g. "generic-tls@file"
  sticky_samesite: ""                # e.g. "strict"
```

**PHP2Shell (CVE-2026-109618, CVE-2026-109619), checked 2026-10-21:** PHP
shipped fixes the same day in 8.5.12, 8.4.27, 8.3.36 and 8.2.35. Verified
live (`docker run --rm --entrypoint sh <image> -c "php -v"`, not the tag
name): the framework default `lscr.io/linuxserver/bookstack:v26.09-ls285`
bundles PHP 8.5.10 (unpatched), and even `lscr.io/linuxserver/bookstack:latest`
only has PHP 8.5.11 as of this check -- no PHP 8.5.12+ build exists yet
anywhere for this image, so the default is left unchanged. Revisit once
linuxserver.io rebuilds with a patched PHP.

## Deployment

```bash
ansible-playbook -i envs/prod/inventory.ini \
  framework/v1/ansible/optional/skbook/deploy_skbook-prod.yml \
  -e target_manager_group=swarm_managers \
  --vault-password-file ~/.vault_pass_env/.<instance>_prod_vault_pass
```

## Verifying health

```bash
curl -sf https://skbook[-<env>].<your-domain>/
```

or, from the swarm manager: `docker service logs <stack>_bookstack` /
`docker service ps <stack>_bookstack` where `<stack>` is `skbook-<env>`.

## MariaDB image

`db` and `db-backup` use `skbook.MARIADB_IMAGE` (default: the MariaDB 12.3 LTS,
digest-pinned). BookStack needs MariaDB 10.6 or newer, so 12.3 is supported.
The env file sets `MARIADB_AUTO_UPGRADE=1`: an older datadir is upgraded in
place on first start, with a system-tables backup written to the datadir first.
There is no downgrade. To keep an older major, pin `skbook.MARIADB_IMAGE` in
the vault to a build of that major (for example `mariadb:10.11`).

## API router (raw status codes for machine traffic)

The router chain usually ends in `error-pages@file`, which replaces any backend 4xx/5xx with an HTML page and
replays the original method there, so API clients never see the app's own status or JSON error. `skbook[-env]-api` carries the
machine paths (`/api/`, `/status` (rendered when `router_middlewares` is set)) through the same chain with each error-pages-bearing chain swapped for its
no-error-pages form; anything else in the chain (CrowdSec, SSO, custom middlewares) is kept. Vault key
`API_MIDDLEWARES` replaces the derived chain whole. `default-no-error-pages@file` carries CrowdSec (when the edge has
`CROWDSEC_ENABLED`) but not `default@file`'s optional IP allowlist: set `API_MIDDLEWARES` if the main chain relies on it. See "API routers" in
`docs/v1-service-catalog.md`.

## Data directories

A deploy creates this role's data directories only when they are missing. It
never changes the owner, group or mode of an existing one, because the service
that writes it owns it after the first start. If a directory has the wrong
owner, fix it by hand once.
