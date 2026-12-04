# skinvoice

**Deploys [Invoice Ninja](https://github.com/invoiceninja/invoiceninja) v5 on the swarm: invoices, quotes, recurring invoices, expenses, time tasks, a client portal where clients view, approve and pay, and online payments through Stripe, PayPal, GoCardless, Mollie and about twenty other gateways.** Built for a small service business that bills its own clients. Invoice Ninja is source-available under the Elastic License 2.0, not open source: read [License](#license-read-this) before you deploy it.

- **Status:** Active, opt-in. Nothing renders or changes for an instance that never runs `deploy_skinvoice-<env>.yml`.
- **Maturity-tier:** T0, Classical (TLS at the edge, the app's own Laravel encryption at rest; no crypto of its own).
- **Version:** framework `v1` tree (this repo's [Versions table](../../../../README.md#versions)). Pinned upstream: Invoice Ninja `5.14.1`. Release notes: the repo [CHANGELOG.md](../../../../CHANGELOG.md).
- **Canonical-home:** `v1/ansible/optional/skinvoice/` in [smilinTux/skstacks](https://github.com/smilinTux/skstacks).
- **Decision record:** [docs/decisions/skinvoice.md](../../../../docs/decisions/skinvoice.md) (Invoice Ninja against Akaunting, Kimai, SolidInvoice, InvoicePlane, Crater and InvoiceShelf, Dolibarr and Odoo).
- **Operating procedures:** [SOP.md](./SOP.md) (build, test, deploy, configuration reference, troubleshooting, runbooks RB-SKINVOICE-01 to 06).

![Invoice Ninja dashboard on a local test instance](../../../../docs/decisions/img/skinvoice/invoiceninja-dashboard.webp)

*Our local test instance, `invoiceninja/invoiceninja-debian:5.14.1`, fake company and clients.*

## Quickstart

```bash
# 1. Add the skinvoice block to the instance vault (see "Configuration (vault)").
# 2. Deploy.
ansible-playbook -i envs/prod/inventory.ini \
  framework/v1/ansible/optional/skinvoice/deploy_skinvoice-prod.yml \
  -e target_manager_group=swarm_managers \
  --vault-password-file ~/.vault_pass_env/.<instance>_prod_vault_pass
# 3. Sign in at https://skinvoice.<cluster>.<domain>/ with ADMIN_EMAIL / ADMIN_PASSWORD,
#    finish the company setup, then configure a payment gateway and email.
```

The first start migrates the database, seeds it and creates the first admin before the app answers: allow a few minutes. Full detail is in **[SOP.md](./SOP.md)**.

## Start here

| Open this | It is |
|---|---|
| [`deploy_skinvoice-<env>.yml`](./) | The deploy. Its fail-closed guards live here: missing or malformed secrets, unpinned images, forward auth on the public paths, local data without a `DATA_NODE`. |
| [`src/config/skinvoice/skinvoice.yml.j2`](./src/config/skinvoice/skinvoice.yml.j2) | The stack: services, mounts, the two Traefik routers. |
| [`src/config/skinvoice/skinvoice.env.j2`](./src/config/skinvoice/skinvoice.env.j2) | Invoice Ninja's environment (APP_KEY, database, first admin, SMTP, OIDC). |
| [`src/skinvoice/skinvoice-backup`](./src/skinvoice/skinvoice-backup) | The nightly backup: database dump plus a storage archive, verified before it replaces anything. |
| [`SOP.md`](./SOP.md) | Build, test, deploy, configuration reference, troubleshooting, runbooks. |

- **What it owns.** One MariaDB database (every client, invoice, payment and gateway credential, the credentials encrypted with `APP_KEY`), `storage/` (logos, documents, e-invoice files) and the nightly backups.
- **Depends on.** Traefik (skfence or skfenceha). sksso (Authentik) only for the portal tile, `SSO_MIDDLEWARE` or native OIDC.
- **Does not do.** Host your clients' own Invoice Ninja (the license forbids it, see below), move money (the payment gateway does), or offsite its backups (skbackup picks them up).

## Architecture

```mermaid
flowchart LR
    admin([Staff browser,<br/>mobile and desktop apps]) -->|"https"| traefik["Traefik<br/>(skfence / skfenceha)"]
    client([Client browser]) -->|"https, invitation link"| traefik
    gw([Payment gateway]) -->|"webhooks"| traefik
    traefik -->|"skinvoice router<br/>(SSO_MIDDLEWARE if set)"| web
    traefik -->|"skinvoice-public router<br/>(never SSO)"| web
    web["web<br/>nginx :8080"] -->|"FastCGI app:9000"| app["app<br/>php-fpm, 2 queue workers,<br/>scheduler, Chrome (PDF)"]
    app --> db[("db<br/>MariaDB")]
    app --> redis[("redis<br/>queue, cache, sessions")]
    backup["backup<br/>nightly"] -->|"mariadb-dump"| db
    backup -->|"tar storage/"| store[("DATA_PATH/backup")]
```

Five services in stack `skinvoice-<env>`, all images pinned by digest:

| Service | Image | Why |
|---|---|---|
| `app` | `invoiceninja/invoiceninja-debian:5.14.1` | The official image. supervisord runs php-fpm (FastCGI on `:9000`, no HTTP), two `queue:work` processes (mail, PDFs, webhooks, reminders) and `schedule:work` (recurring invoices, reminders, auto-bill). Google Chrome (amd64) or Chromium (arm64) is in the image for PDF generation (`PDF_GENERATOR=snappdf`). Exactly **one** replica, `stop-first`: two would run the scheduler twice. |
| `web` | `nginx:1.30.8-alpine` | The upstream compose has no web server in the app image, so nginx serves `public/` and hands PHP to `app:9000`. Its config is the stock Laravel site, on port 8080, with swarm's resolver so it starts before `app` is scheduled. The only service on `cloud-public-<env>`. |
| `db` | `mariadb:12.3.3` | Invoice Ninja supports MySQL 5.7+ and MariaDB 10.3+. MariaDB 12.3 LTS is the framework's MariaDB, with the same tc.log guard as skhub and skbook. |
| `redis` | `redis:8.10.3-alpine` | Queue, cache and sessions, as upstream ships it. AOF on, so a queued invoice email survives a restart. Internal network only. |
| `backup` | `mariadb:12.3.3` | Runs `skinvoice-backup loop`: once a day at `BACKUP_TIME`. |

State, all bind mounts under `DATA_PATH` (default `/var/data/skinvoice-<env>`), never a named volume a `--prune` could orphan:

| Path | Holds |
|---|---|
| `public/` | The web root. The app's init script refreshes it from the image on every start (upgrades land here); nginx reads it. Not backed up: it is rebuilt. |
| `storage/` | `app/public` (logos, documents, served at `/storage/...` by hashed URL, which is upstream's design), e-invoice files, logs, framework cache. |
| `db/` | The MariaDB datadir. |
| `redis/` | Redis AOF. |
| `backup/` | `skinvoice-db-<stamp>.sql.gz` and `skinvoice-storage-<stamp>.tar.gz`, root only (0700). |

## License (read this)

Invoice Ninja v5 is released under the **[Elastic License 2.0](https://github.com/invoiceninja/invoiceninja/blob/v5-stable/LICENSE)** (ELv2, SPDX `Elastic-2.0`). It is source-available, not an OSI open source license. Checked on 2026-12-03 against the `LICENSE` file in the repo and in the pinned image. What it means for an SKStacks instance:

- **Free to self-host for your own business**, with no user, client or company cap. Every Pro and Enterprise feature of the hosted plan is in the self-hosted code ([README](https://github.com/invoiceninja/invoiceninja/blob/v5-stable/README.md)).
- **You may not provide it to third parties as a hosted or managed service.** Running Invoice Ninja so that other businesses do their own invoicing in it is not licensed. An estate that bills its own clients is fine; an MSP that offers "invoicing as a service" to its customers on this role is not (that needs a reseller agreement with Invoice Ninja, per their [self-hosting terms](https://github.com/invoiceninja/invoiceninja.github.io/blob/HEAD/docs/legal/self-hosting-terms.md)).
- **You may not move, change, disable or circumvent the license key functionality**, and you may not remove or obscure licensing, copyright or other notices.
- **White-label is paid: USD 40 per year.** Without it, the client portal, client emails and PDFs carry "Powered by Invoice Ninja" branding. The license key (set in the app, or `LICENSE_KEY` through `extra_env`) removes the branding from the client-facing pages and PDFs; the admin app and admin notification emails keep it ([white-label docs](https://github.com/invoiceninja/invoiceninja.github.io/blob/HEAD/docs/self-host/self-host-white-labeling.md)). Do not patch the branding out: that is exactly what the license forbids.
- **E-invoicing (PEPPOL and similar) needs a license key** from Invoice Ninja.
- History: Attribution Assurance License from 2019, Elastic License 2.0 since June 2021.

This role (the framework's own files) is AGPL-3.0, the repository's license; it references the upstream image by digest and vendors nothing from it.

## What stays public

Clients, payment gateways and the mobile and desktop apps have no SSO account, so these paths go to the `skinvoice[-env]-public` router (priority 1000), which **never** carries the SSO middleware and never carries error-pages (Invoice Ninja answers with JSON errors, Livewire and gateway callbacks need the real status):

| Paths | Who |
|---|---|
| `/client`, `/client/` (portal, login, invitation links `/client/invoice/<key>`, `/client/quote/<key>`, `/client/pay/<key>`, PDF downloads), `/vendors`, `/vendor/` (vendor portal), `/set_password`, `/error`, `/documents/` | Clients and vendors |
| `/payments/`, `/checkout/`, `/mollie/`, `/gocardless/`, `/stripe/`, `/square/`, `/nordigen/`, `/yodlee/`, `/livewire/` | Payment pages, 3-D Secure returns, gateway and bank-feed callbacks, the portal's Livewire calls |
| `/payment_webhook/`, `/payment_notification_webhook/` | Gateway webhooks (Stripe, Mollie, GoCardless, ...) |
| `/api/` | The admin web app itself, the mobile and desktop apps, the client contact API, inbound mail-provider webhooks |
| `/storage/`, `/build/`, `/images/`, `/css/`, `/js/`, `/gateway-card-images/`, `/favicon.ico`, `/favicon.png` | Logos, documents and the static files the portal loads |
| `/auth/`, `/.well-known/`, `/app/`, `/health` | OAuth and OIDC callbacks, Apple Pay domain file and app links, the health probe |

`PUBLIC_PATHS_EXTRA` adds prefixes (e.g. `/webcron`). Everything else, mainly the admin web app at `/`, goes to `skinvoice[-env]`.

`TRAEFIK_MIDDLEWARES` sets the admin router's chain; the public router gets the same chain with each error-pages-bearing chain swapped for `default-no-error-pages@file` (CrowdSec and custom middlewares kept). `PUBLIC_MIDDLEWARES` replaces it whole. The deploy refuses forward auth in either one.

## Sign-in and SSO

Invoice Ninja has its own accounts (with 2FA and passkeys) and, since 5.13.38, **native OIDC** (`OIDC_*` below; verified in the 5.14.1 source, `config/services.php` and `LoginController`). OIDC is not a paid feature on a self-hosted instance. It signs in **existing** users only (it never creates an account) and links an OIDC identity to a user by verified email. With Authentik: create an OAuth2/OpenID provider with redirect URI `https://<host>/auth/oidc`, invite the staff in Invoice Ninja first, then set the three `OIDC_*` secrets.

`SSO_MIDDLEWARE` (default empty) puts Authentik forward auth in front of the admin web app shell only. It is **not** an access boundary: the admin web app talks to `/api/v1`, and so do the phone and desktop apps, so `/api/` has to stay outside forward auth and Invoice Ninja's own login still decides who gets in. Use it to keep the admin page off the open internet for browsers; use OIDC for single sign-on.

## Configuration (vault)

```yaml
skinvoice:
  # --- required (no defaults: the deploy fails closed and names the key) ---
  APP_KEY: "base64:..."          # echo "base64:$(openssl rand -base64 32)"; never change it afterwards
  DB_PASSWORD: "..."             # openssl rand -hex 24
  DB_ROOT_PASSWORD: "..."        # openssl rand -hex 24
  ADMIN_EMAIL: "you@example.com" # first admin, created on the first start only
  ADMIN_PASSWORD: "..."          # at least 12 characters; change it in the app afterwards

  # --- host ---
  CLUSTERNAME: site-a            # default: inventory cluster_name
  DOMAIN: example.com            # default: inventory domain
  CLOUDFLARED: false             # true: default host is under DOMAIN, not CLUSTERNAME.DOMAIN
  HOSTNAME: ""                   # public host; default skinvoice[-dev|-staging].<base domain>

  # --- images (each must carry @sha256:) ---
  IMAGE: ""                      # default invoiceninja/invoiceninja-debian:5.14.1@sha256:e1b6...
  WEB_IMAGE: ""                  # default nginx:1.30.8-alpine@sha256:8eb0...
  MARIADB_IMAGE: ""              # default mariadb:12.3.3@sha256:4ebb...
  REDIS_IMAGE: ""                # default redis:8.10.3-alpine@sha256:7958...

  # --- data and placement ---
  DATA_PATH: ""                  # default /var/data/skinvoice-<env>; outside /var/data needs DATA_NODE
  DATA_NODE: ""                  # pin every service to this node (local disk)
  PLACEMENT_CONSTRAINTS: []      # default ["node.role == worker"]
  WEB_REPLICAS: 1
  DB_DATABASE: ninja
  DB_USER: ninja

  # --- routing ---
  TRAEFIK_MIDDLEWARES: ""        # admin router chain; default default-no-error-pages@file
  SSO_MIDDLEWARE: ""             # e.g. authentik@file; admin web app only
  PUBLIC_MIDDLEWARES: ""         # public router chain; default derived (see "What stays public")
  PUBLIC_PATHS_EXTRA: []         # more public path prefixes, e.g. ["/webcron"]
  TLS_OPTIONS: none              # a Traefik TLS options name, or none
  REQUIRE_HTTPS: true            # links and redirects use https
  TRUSTED_PROXIES: "*"           # who may set X-Forwarded-*; only nginx and Traefik reach the app
  UPLOAD_MAX_SIZE: 20M           # nginx client_max_body_size (logos, documents, imports)

  # --- mail (optional; without MAIL_HOST mail goes to the app log) ---
  MAIL_HOST: ""
  MAIL_PORT: 587
  MAIL_USERNAME: ""
  MAIL_PASSWORD: ""
  MAIL_ENCRYPTION: tls           # tls (STARTTLS) or ssl
  MAIL_FROM_ADDRESS: ""          # default noreply@<base domain>
  MAIL_FROM_NAME: Invoices

  # --- native OIDC sign-in (optional; all three secrets or none) ---
  OIDC_ISSUER: ""                # e.g. https://sso.example.com/application/o/skinvoice
  OIDC_CLIENT_ID: ""
  OIDC_CLIENT_SECRET: ""
  OIDC_SCOPES: "openid profile email"
  OIDC_PROVIDER_LABEL: "Single Sign-On"
  OIDC_AUTO: false               # true: the login page goes straight to the IdP

  # --- backup ---
  BACKUP_ENABLED: true
  BACKUP_TIME: "02:30"           # HH:MM, daily
  BACKUP_TZ: UTC                 # IANA zone, checked on the control node
  BACKUP_KEEP_DAYS: 14

  # --- resources and health ---
  APP_CPUS: "2.00"
  APP_MEMORY_LIMIT: 2048M        # php-fpm (10 children), 2 workers and Chrome for PDFs
  APP_MEMORY_RESERVATION: 512M
  WEB_CPUS: "0.50"
  WEB_MEMORY_LIMIT: 64M
  DB_CPUS: "1.00"
  DB_MEMORY_LIMIT: 1024M
  DB_STOP_GRACE_PERIOD: 120s
  HEALTH_CHECK_START_PERIOD: 600s  # first start migrates and seeds before it answers

  # --- Authentik portal tile (who sees it: SSO_ACCESS, default admin-only = skadmin) ---
  SSO_ACCESS: admin-only         # or app-groups / any-account (shared/tasks/sso_access_resolve.yml)
  AUTHENTIK_TILE: true
  AUTHENTIK_TILE_SLUG: skinvoice
  AUTHENTIK_TILE_NAME: "SKInvoice (Invoice Ninja)"
  AUTHENTIK_TILE_GROUP: ""       # legacy: one extra group bound to the tile
  AUTHENTIK_TILE_ICON: "fa://fa-file-invoice-dollar"
  AUTHENTIK_TILE_OPEN_IN_NEW_TAB: true
  AUTHENTIK_TILE_DESCRIPTION: ""

  # --- anything else Invoice Ninja reads (LICENSE_KEY, NORDIGEN_SECRET_ID, ...) ---
  extra_env: {}
```

Networks: `skinvoice-<env>` is `172.16.109.0/24` (prod), `172.16.110.0/24` (staging), `172.16.111.0/24` (dev); override per env with `skinvoice_<env>_networks`.

**APP_KEY.** Laravel encrypts gateway credentials, bank tokens and other secrets in the database with it. Pin it in the vault before the first deploy and never change it: a new key makes every stored gateway credential unreadable. A restore needs the same key.

## Backups and restore

The `backup` service writes, once a day at `BACKUP_TIME` (`BACKUP_TZ`):

- `skinvoice-db-<stamp>.sql.gz`: `mariadb-dump --single-transaction --quick --routines --events` of the database (a consistent snapshot without locking the app out), checked for gzip integrity and mariadb-dump's completion footer;
- `skinvoice-storage-<stamp>.tar.gz`: `storage/` without `framework/` and `logs/`.

Each run writes to hidden temp files and renames only what checked out, and prunes files older than `BACKUP_KEEP_DAYS` only after a fully good run. The password comes from `MYSQL_PWD` in a root-only env file, never a command line. skbackup copies `DATA_PATH/backup` offsite. Run one now with `docker exec <backup task> skinvoice-backup once`. Restore: [SOP.md RB-SKINVOICE-03](./SOP.md#rb-skinvoice-03-restore-from-a-backup).

## skinvoice and skpayment

They sit in the same "Business" corner of the catalog and do different jobs:

| | skinvoice | [skpayment](../skpayment/README.md) |
|---|---|---|
| What | Invoice Ninja: a complete billing app for a service business (clients, quotes, invoices, recurring invoices, expenses, time, a client portal) | An in-house FastAPI gateway that sells **subscriptions to the estate's own apps** through Stripe Checkout and sets each subscriber's LiteLLM budget |
| Who uses it | Staff who bill clients; clients who view, approve and pay | Other apps (`POST /checkout/<app>`), Stripe (`/webhook/stripe`) |
| Money | Any of ~25 gateways (Stripe, PayPal, GoCardless, Mollie, Square, ...), or bank transfer and manual payments | Stripe only |
| State | MariaDB with every client and invoice | One SQLite file of customer ids |
| License | Elastic License 2.0 (source-available) | The estate's own code |

Use skinvoice to send a client an invoice for work done. Use skpayment when an app of the estate needs a "subscribe" button. They do not talk to each other; both can use the same Stripe account.

## Screenshots

![Invoice PDF preview, generated by the bundled Chrome](../../../../docs/decisions/img/skinvoice/invoiceninja-invoice-pdf.webp)

*Invoice PDF preview, rendered by the image's own Chrome (snappdf). Our local test instance, `invoiceninja/invoiceninja-debian:5.14.1`, fake company "Example Services LLC" and fake clients. The "Invoice Ninja" logo under the terms is the branding the white-label license removes. More in the [decision record](../../../../docs/decisions/skinvoice.md#screenshots).*

## Related projects / See also

- ⬆️ **Depends on:** [skfence / skfenceha](../../../../docs/v1-service-catalog.md#skfence), the Traefik edge; [sksso](../../../../docs/v1-service-catalog.md#sksso) for the tile, `SSO_MIDDLEWARE` and OIDC.
- ↔️ **Sibling:** [skpayment](../skpayment/README.md), the subscription gateway (see above).
- ↔️ **Sibling:** [skbook](../skbook/README.md), the other Laravel app on MariaDB, with the same tc.log guard.
- ⬇️ **Backed up by:** [skbackup](../../../../docs/v1-service-catalog.md#skbackup), which copies `DATA_PATH/backup` offsite.
- 📐 **Standards:** [sk-standards](https://github.com/smilinTux/sk-standards): [SK_REPO_DOC_STANDARD](https://github.com/smilinTux/sk-standards/blob/main/standards/SK_REPO_DOC_STANDARD.md).

*License: this role is AGPL-3.0 (the framework's own license). The upstream application it deploys, Invoice Ninja, is Elastic License 2.0 and is referenced by image digest only: nothing from it is vendored.*
