# SKPods

Solid pod hosting for an SKStacks cluster. Every user gets a
[Solid](https://solidproject.org/) pod (a WebID plus personal storage) at
`https://pods[-<env>].<cluster>.<domain>`, and apps read and write it over
plain Solid HTTP with Solid-OIDC and DPoP, with the user's consent.

The service is defined by one setting, `skpods.ENGINE`:

| Engine | Status | What runs |
|---|---|---|
| `nextcloud` | implemented (default) | A standalone, slim Nextcloud whose only added app is Solid, plus Postgres, Redis and the Nextcloud cron. No Talk, Office, notify_push or other extras, and most default apps disabled. |
| `rust` | planned | Not implemented: the deploy refuses any engine other than `nextcloud`. A new engine adds `tasks/engine_<name>.yml` and `tasks/seed_<name>.yml` with the same contract (serve Solid at the public host, seed users the same way). |

Start here: [SOP.md](./SOP.md) has the full operating procedure (deploy,
seed and reset, verification, troubleshooting).

## Quickstart

Starting from nothing? Use the
[skstacks-config-template](https://github.com/smilinTux/skstacks-config-template)
repo: its "Just want Solid pods?" section sets up a private instance repo
that runs only this role.

1. Build and push an engine image (see [Engine image](#engine-image)) and
   note its digest.
2. Add an `skpods` block to the instance vault (minimal snippet below).
3. Deploy:

```bash
ansible-playbook -i v1/ansible/shared/hosts \
  framework/v1/ansible/optional/skpods/deploy_skpods-dev.yml \
  -e target_manager_group=swarm_managers \
  -e skstacks_vault_dir=$(pwd)/v1/ansible \
  --vault-password-file ~/.vault_pass_env/.<instance>_dev_vault_pass
```

4. Check discovery: `curl -s https://pods-dev.<cluster>.<domain>/.well-known/openid-configuration`
   must show `"issuer": "https://pods-dev.<cluster>.<domain>"`.

Minimal vault snippet (`optional/group_vars/<env>/skpods-<env>-<domain>-<cluster>_vault.yml`):

```yaml
skpods:
  CLUSTERNAME: "<cluster>"
  DOMAIN: "example.com"
  NEXTCLOUD_IMAGE: "registry.example.com/skpods/skpods-nextcloud:35.0.3-solid-<sha>@sha256:<digest>"
  ADMIN_PASSWORD: "<16+ characters>"
  DB_PASSWORD: "<16+ characters>"
```

## Engine image

The `nextcloud` engine does not use the Nextcloud app store. The instance
builds a thin derived image: the official `nextcloud:<version>-apache` image
(pinned by digest) plus the Solid app source the instance chooses, with its
composer `vendor/` tree, under `/usr/src/skpods-apps/solid`. A
`before-starting` entrypoint hook in that image copies every app under
`/usr/src/skpods-apps/` into `custom_apps/` on every start, so a new image
digest always ships its own app code, and finishes an app upgrade
(`occ upgrade`) if one is pending.

Besides `solid`, the role expects two more apps in the image:
`skpods` (writes each account's `Readme.md`, `occ skpods:readme`) and
`files_antivirus` (when `ANTIVIRUS` is on). A public engine image is not
published yet.

The role only pins that image by digest (`NEXTCLOUD_IMAGE`). Where the image
is built and which Solid app revision it carries is the instance's choice.
Rollback is pinning the previous digest and redeploying. The deploy turns
the Nextcloud app store off (`appstoreenabled=false`) before it enables
anything, because `occ app:enable` of an app that is not on disk yet
downloads the store build. It waits until `custom_apps/solid` is exactly the
image's copy, enables it, and checks again; it fails closed otherwise (and
when the image has no `/usr/src/skpods-apps/solid`). An engine image should
also ship `appstoreenabled => false` in a config snippet, so the store is off
from the very first start.

## Configuration (vault)

| Key | Default | Meaning |
|---|---|---|
| `CLUSTERNAME`, `DOMAIN` | inventory `cluster_name`, `domain` | Build the hostname. |
| `ENGINE` | `nextcloud` | Engine selector (`SKPODS_ENGINE`). Only `nextcloud` is implemented. |
| `HOST_PREFIX` | `pods` | Hostname is `<HOST_PREFIX>[-<env>].<cluster>.<domain>`. |
| `HOSTNAME` | unset | Full hostname override. **Permanent once pods exist** (SOP "Hostname is permanent"). |
| `NEXTCLOUD_IMAGE` | required | Engine image, `repo:tag@sha256:digest`. |
| `ADMIN_USER` | `skpods-admin` | Nextcloud install admin. |
| `ADMIN_PASSWORD` | required | Install admin password (16+ characters). |
| `DB_PASSWORD` | required | Postgres password (16+ characters). |
| `DB_USER`, `DB_NAME` | `nextcloud` | Postgres role and database. |
| `POSTGRES_IMAGE`, `REDIS_IMAGE` | pinned digests (`postgres:18.7-alpine`) | Override the datastore images (keep them pinned). `POSTGRES_IMAGE` also serves the `pgdump` sidecar, and its major decides the data mount; an existing 17 cluster needs a pin or the runbook in [Upgrading Postgres to 18](#upgrading-postgres-to-18). |
| `REGISTRY_LOGIN` | unset | `{registry, username, password}`: `docker login` on the manager and on every Ready, active swarm node the inventory knows under its Swarm hostname, before the pre-pull (which pulls on each node with that node's own login) and the stack deploy (`--with-registry-auth`). Nodes it cannot reach are reported. Needed when the engine image is private. Use a read-only pull token. |
| `INGRESS_NETWORK` | `cloud-public-<env>` | The Traefik overlay the Nextcloud service joins. A dev stack on a cluster whose Traefik only joins `cloud-public-prod` sets `cloud-public-prod`, and lists it in `skpods_<env>_networks` too. |
| `skpods_<env>_networks` (top-level) | `skpods-<env>` + `cloud-public-<env>` | Overlay networks and subnets (`172.16.184/185/186.0/24` for prod/staging/dev). |
| `TRUSTED_PROXIES` | subnet of `INGRESS_NETWORK` | Nextcloud `trusted_proxies` (space separated). |
| `MIDDLEWARES` | `skpods[-<env>]-headers` | The router's whole middleware chain. See [Traefik](#traefik) before changing it. |
| `TLS_OPTIONS` | unset | Router `tls.options`. |
| `IDENTITY_DOMAIN` | unset | Serve WebIDs at `https://<user>.<IDENTITY_DOMAIN>/profile/card#me` (for example `skpods.id`). Passed to the engine as `SKPODS_IDENTITY_DOMAIN` and adds a second Traefik router for `<user>.<IDENTITY_DOMAIN>`. Must be a lowercase hostname, and `HOSTNAME` must then be `pods.<IDENTITY_DOMAIN>`. **Permanent once pods exist**. See [Identity domain](#identity-domain). |
| `IDENTITY_CERTRESOLVER` | unset | Traefik certificate resolver for the user-host router. Unset: no resolver, TLS uses a certificate Traefik already holds for `*.<IDENTITY_DOMAIN>`. Set: that resolver (it must use the DNS-01 challenge) is asked for `<IDENTITY_DOMAIN>` plus `*.<IDENTITY_DOMAIN>`. |
| `DATA_NODE` | unset | Pin all services to this node (required when a path below is node-local). |
| `APP_PATH` | `/var/data/skpods-<env>` | Nextcloud `html/`, `config/`, `data/` (pods live in each user's Files under `solid/`). |
| `POSTGRES_PATH`, `REDIS_PATH` | `/var/data/runtime/skpods-<env>/{postgres,redis}` | Datastore paths. |
| `PLACEMENT_CONSTRAINTS` | `[]` | Extra swarm constraints for every service. |
| `THEME` | `skpods` | `skpods` brands the engine as skpods.id (login, titles, links, logo, dark UI); `none` restores the stock look. See [Branding](#branding). |
| `SKELETON` | `skpods` | `skpods`: new accounts start with a welcome note and pod folders instead of the stock files, and stock files are removed from existing accounts. `stock` restores the upstream defaults. See [New accounts](#new-accounts). |
| `ENABLE_APPS` | `files_pdfviewer`, `text`, `twofactor_totp`, `skpods`, and `files_antivirus` with `ANTIVIRUS` | Shipped apps to enable. An app listed here is never disabled by `DISABLE_APPS`. See [Files](#files). |
| `NEXTCLOUD_SHARING` | `false` | `false` turns off Nextcloud shares and public links so pod data is shared only through Solid ACLs. See [Files](#files). |
| `ANTIVIRUS` | `true` | Runs a `clamav` service in the stack and enables `files_antivirus` (shipped in the engine image): uploads with a virus are refused. See [Antivirus](#antivirus). |
| `CLAMAV_IMAGE`, `CLAMAV_PATH`, `CLAMAV_MEMORY_LIMIT`, `CLAMAV_MEMORY_RESERVATION` | pinned digest, `/var/data/runtime/skpods-<env>/clamav`, `2G`, `512M` | ClamAV service. |
| `CLAMD_MAX_THREADS`, `CLAMD_STREAM_MAX_LENGTH_MB`, `CLAMD_MAX_SCAN_SIZE_MB` | `2`, `100`, `200` | `clamd.conf` limits; the stream limit also sets `files_antivirus`'s `av_stream_max_length`. |
| `ANTIVIRUS_INFECTED_ACTION`, `ANTIVIRUS_MAX_FILE_SIZE` | `only_log`, `-1` | What background scans do with an infected stored file; upload refusal does not depend on it. |
| `DEFAULT_QUOTA` | `10 GB` | Storage per account (`files` `default_quota`). Per-user overrides stay as set. |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_SECURE`, `SMTP_AUTHTYPE`, `SMTP_USER`, `SMTP_PASSWORD`, `MAIL_FROM`, `MAIL_DOMAIN` | unset, `465`, `ssl`, `LOGIN` | Outgoing mail (password reset). Without `SMTP_HOST` the "Forgot password?" link is hidden. |
| `DB_DUMP_PATH`, `DB_DUMP_KEEP_DAYS`, `DB_DUMP_FREQUENCY` | `<APP_PATH>/database-dump`, `7`, `1d` | The `pgdump` service's consistent Postgres dumps, for skbackup. See [Backups](#backups). |
| `DB_TLS` | `false` | Postgres serves TLS 1.3 and Nextcloud, cron and the dump sidecar verify it (`verify-full`). Off, nothing changes. See [Internal links and TLS](#internal-links-and-tls). |
| `DB_TLS_CA_CERT`, `DB_TLS_SERVER_CERT`, `DB_TLS_SERVER_KEY` | required with `DB_TLS` | PEM CA certificate, server certificate (SAN `postgres`) and server private key, from the vault. Delivered as swarm secrets. |
| `DB_TLS_GROUPS` | `X25519MLKEM768:X25519:prime256v1` | Postgres `ssl_groups`, passed only when the `POSTGRES_IMAGE` tag is Postgres 18 or newer (older majors cannot take a list). |
| `S3_NETWORK` | unset | Name of an external overlay (for example `skstor-<env>`) that Nextcloud and cron join, to reach a [skstor](../skstor/README.md) S3 endpoint over TLS (`skstor.S3_TLS`). |
| `S3_TLS_CA_CERT` | unset | PEM CA that signed the S3 endpoint's certificate. Imported into Nextcloud's certificate store (`occ security:certificates:import`) so external-storage S3 mounts can verify it. |
| `DISABLE_APPS` | built-in list (includes `files_trashbin` and `files_versions`) | Default Nextcloud apps to disable (best effort; always-enabled apps are skipped). |
| `DEFAULT_PHONE_REGION`, `MAINTENANCE_WINDOW_START`, `TZ` | `US`, `1`, `UTC` | Nextcloud housekeeping. |
| `PHP_MEMORY_LIMIT`, `PHP_UPLOAD_LIMIT` | `512M`, `1G` | PHP limits. |
| `NEXTCLOUD_MEMORY_LIMIT`, `POSTGRES_MEMORY_LIMIT`, `REDIS_MEMORY_LIMIT`, `CRON_MEMORY_LIMIT` | `1536M`, `512M`, `128M`, `512M` | Container limits. |
| `first_install_wait_seconds` | `1200` | How long the play waits for the first install. |
| `SEED_USERS` | `[]` | Test or demo users; see [Seed and reset](#seed-and-reset). |
| `CREDENTIALS_OUT` | unset | Controller path for minted client credentials (JSON, 0600). |
| `AUTHENTIK_TILE`, `AUTHENTIK_TILE_*` | `true` | Portal tile (a bookmark only; it never puts Authentik in front of the service). |
| `SSO_ACCESS`, `SSO_*` | `admin-only` | Who sees the tile in the portal (shared `sso_access_resolve.yml`; `app-groups` uses `app-<slug>-admins`/`-users`). It never gates the pod server itself. |

## Branding

`THEME: skpods` (the default) installs `files/theme/skpods` into the engine's
`themes/` folder and sets the theming app to match, so no page shows the
upstream product name or its links:

- `defaults.php`: product name, page titles, help and client links (all point at https://skpods.id).
- `core/css/server.css`: the login and guest pages (aurora background, glass card, "Enter your pod"), the dark signed-in header and the Solid consent screen. It also hides the upstream promo block in personal settings.
- `core/img/logo.svg`: logo, header logo and favicon.
- `core/fonts/`: Space Grotesk and JetBrains Mono, self-hosted (the engine's CSP only allows `font-src 'self'`), both SIL OFL 1.1 (license texts next to the fonts).

The theme also sets `enforce_theme=dark` and disables per-user theming. Edit the
files in the role and redeploy (`--tags theme` re-applies only this step); the
play re-runs the theming commands only when a file changed or the theme is not
active. `THEME: none` removes the folder and resets the theming settings.

`apps/settings/l10n/en.{js,json}` in the theme renames the two upstream
settings strings that name the product ("Public profile", "Choose from your
files").

## Files

The Files app is the owner's view of their own pod (`solid/` is the pod):
browse what apps wrote, upload, move and delete. It is part of Nextcloud and
cannot be disabled. The role adds:

- `text`: `.md` and plain text open in the browser (and the owner can edit them). Pod files such as `.ttl` and `.acl` still only download.
- `files_pdfviewer`: PDFs open in the browser. Images and video already preview (`viewer`).
- No trash (`files_trashbin` off): a delete, from Files or a Solid `DELETE`, removes the file for good. With the trash on, Nextcloud copies each deleted file into the account's local `files_trashbin`, also when the pod is an external mount (S3, WebDAV), so the file would stay on this server after the user deleted it from the storage they chose. The deploy empties every account's trash (`occ trashbin:cleanup --all-users`) before it disables the app. Listing `files_trashbin` in `ENABLE_APPS` keeps it on (and its trash untouched).
- Version history (`files_versions`) stays off: apps write often (every chat message is a write), and versions are kept in the local `files_versions` whatever storage the file is on.
- Quota: `DEFAULT_QUOTA` (and a per-user quota) is enforced only on pods stored on this server. Nextcloud does not count or limit an external mount, so a pod on S3 needs a quota at the storage (for Garage, `garage bucket set-quotas <bucket> --max-size <size>`).
- Nextcloud sharing is off (`shareapi_enabled=no`): shares and public links would reach pod data without the pod's ACLs. Share through Solid instead. `NEXTCLOUD_SHARING: true` turns it back on.

## New accounts

`SKELETON: skpods` (the default) sets `skeletondirectory` to
`config/skpods-skeleton` (copied from `files/skeleton`), `templatedirectory`
to empty and the templates folder name to `.templates` (Nextcloud always
creates one; the dot hides it in Files and it sits outside the pod), so a new
account starts with:

    Readme.md          (written by the skpods app, see "Accounts and sign-in")
    solid/private/{documents,notes,photos}/
    solid/public/shared/

The Solid app adds the rest of the pod (root ACL, `inbox/`, `settings/`) on the
first Solid request and only fills in what is missing. Folders without their
own `.acl` inherit the owner-only root ACL, so nothing is public until shared.

On every deploy the play also removes the stock files from existing accounts,
but only files byte-identical to the image's `core/skeleton` copy, then any
stock folder left empty, and gives each account it cleaned the skeleton entries
it lacks (never overwriting). An account it has cleaned once is not touched
again, so deleted skeleton files stay deleted. `--tags skeleton` runs only this
step; `SKELETON: stock` restores the upstream defaults for new accounts.

## Accounts and sign-in

- **Readme.md**: the `skpods` app in the engine image writes each account's `Readme.md` on first login: their own WebID, pod address, where things live and how to sign in to a Solid app. The Text app shows it at the top of the Files view. The deploy runs `occ skpods:readme --all` for accounts that existed before (never overwrites) and removes the earlier static welcome note where it is unchanged.
- **Owner-only pod roots**: engine images from this release write a root `.acl` that grants only the owner (no anonymous listing of the pod root). The deploy removes exactly the old stock public block from existing pods' root `.acl`; `inbox/` (public append), `public/` (public read) and the profile card are unchanged.
- **Two-factor**: `twofactor_totp` (authenticator apps) and backup codes are available in Personal settings, Security; passkeys ("Log in with a device") are built in. Nothing is enforced.
- **Mail**: with `SMTP_*` set, password reset and notifications send through it; without, the reset link is hidden.

## Antivirus

`ANTIVIRUS: true` (default) adds a `clamav` service (signatures in
`CLAMAV_PATH`, `clamd.conf` from `clamd.conf.j2`) and points `files_antivirus`
at it in daemon mode. An upload that clamd flags is refused with an error;
background scans of stored files follow `ANTIVIRUS_INFECTED_ACTION`. ClamAV
needs about 1 GB of RAM once its signatures load, and a few minutes after a
first start before it answers.

## Backups

The `pgdump` service writes a consistent `pg_dump -Fc` of the Nextcloud
database to `<APP_PATH>/database-dump` every `DB_DUMP_FREQUENCY`, keeping
`DB_DUMP_KEEP_DAYS` days. Register the app with skbackup on the storage host
(instance vault, `apps`):

    - name: skpods-<env>
      src: skpods-<env>
      dump: database-dump
      newest: [{dir: database-dump, keep: 7}]

That copies the pods (`data/`), the code tree and config, and the dumps.
Do not back up the live Postgres directory (`POSTGRES_PATH`) as a substitute
for the dumps. Restore: stop the stack, restore `<APP_PATH>`, recreate the
database from the newest dump (`pg_restore -d nextcloud`), start the stack.

## Traefik

Solid clients are browser apps on other origins and headless agents, so the
router is deliberately plain:

- The default middleware chain is only the role's own headers middleware
  (HSTS, `nosniff`). It sets **no** `Access-Control-*` header: the Solid app
  answers CORS and `OPTIONS` itself on `/apps/solid/*` and `/.well-known/*`,
  and a proxy-level CORS header would override it.
- No error-pages middleware: it would replace Solid's `401`/`403` bodies and
  headers (`WWW-Authenticate`).
- No forward auth (Authentik or other) on any path: Solid clients call
  `/apps/solid/*` and `/.well-known/*` cross-origin without an SSO session,
  and DPoP requests must not be redirected.
- No carddav/caldav `.well-known` redirect, so `/.well-known/openid-configuration`
  and `/.well-known/solid` reach Nextcloud unchanged.
- `Authorization` and `DPoP` request headers pass through (Traefik's default).
- Rate limiting: none by default. Solid apps poll and probe ACLs (many `401`,
  `403` and `404` answers), so an IP-reputation or rate-limit middleware can
  lock real clients out; add one through `MIDDLEWARES` only with limits that
  allow that traffic.

## Identity domain

By default a WebID is `https://<host>/apps/solid/~<user>/profile/card#me`.
With `IDENTITY_DOMAIN: skpods.id` (and `HOSTNAME: pods.skpods.id`) each user
gets their own host instead: `https://<user>.skpods.id/profile/card#me`.

- The deploy passes `SKPODS_IDENTITY_DOMAIN` to the engine. The engine image's
  start hook sets the Solid app value `identityDomain`, adds `*.<domain>` to
  `trusted_domains`, and its Apache rules serve `<user>.<domain>/profile/...`
  (everything else on a user host redirects to `pods.<domain>`). The image
  refuses an invalid value at start; the deploy refuses it first.
- A second router, `skpods[-<env>]-identity`, matches one-label subdomains,
  `HostRegexp(`^[a-z0-9-]+\.skpods\.id$`)`, with the same entrypoint,
  middlewares, TLS options and service as the main router. It has priority 3:
  Traefik picks the higher number, so `pods.<domain>` (also matched by the
  regexp) stays on the main router (5), and user hosts still beat the edge's
  per-domain catch-alls (1).
- DNS: a wildcard record `*.<domain>` (and `pods.<domain>`) pointing at the
  edge.
- TLS: the user-host router sets no ACME resolver unless
  `IDENTITY_CERTRESOLVER` is set, because the HTTP-01 and TLS-ALPN-01
  challenges cannot issue a wildcard certificate. Give Traefik a certificate
  for `*.<domain>` (for example a CDN origin certificate in its file
  provider), or set `IDENTITY_CERTRESOLVER` to a DNS-01 resolver.
- Treat the identity domain like the hostname: WebIDs are stored in each
  pod's root `.acl`, so changing it after pods exist locks owners out.
  Removing the setting alone does not turn user hosts off (the engine keeps
  the stored value); see SOP "Identity domain".

## Seed and reset

`SEED_USERS` lists users to create on every deploy (existing users keep
their pods; their password and display name are set again):

```yaml
skpods:
  CREDENTIALS_OUT: "/root/skpods-dev-credentials.json"   # controller path, 0600
  SEED_USERS:
    - { id: alice, display_name: "Alice", password: "<12+ chars>" }
    - { id: robot, password: "<12+ chars>", client_credentials: true }
    - { id: keeper, password: "<12+ chars>", resettable: false }
```

- `--tags seed` runs only the seed (plus the lookups it needs).
- `--tags seed -e skpods_reset=true` deletes and recreates every user with
  `resettable: true` (the default), and with it their pod data. Users with
  `resettable: false` are never touched unless named:
  `-e '{"skpods_reset_users": ["keeper"]}'`.
- `client_credentials: true` mints, for a newly created or reset user, a
  Nextcloud app password and Solid client credentials bound to the user's
  WebID (`POST /apps/solid/client-credentials`). They are written only to
  `CREDENTIALS_OUT` (or `-e skpods_credentials_out=...`) on the controller,
  never printed. `-e skpods_mint_credentials=true` mints a fresh pair for
  existing users too.

## Internal links and TLS

Which of this stack's links can leave a host, and what the opt-in TLS covers.
Traffic that stays on one host is not worth protecting this way. In a
multi-node swarm, a service without a `DATA_NODE` or `PLACEMENT_CONSTRAINTS`
pin can be scheduled on any node, and the overlay then carries the link between
hosts. A single-node estate gains almost nothing from any of this.

| Link | Can cross hosts? | Today | Worth TLS? | Status |
|---|---|---|---|---|
| Traefik to `nextcloud:80` (ingress overlay) | yes (edge node to the data node) | plain HTTP | yes, but it is the edge's job | not implemented: the Apache image serves no TLS. Alternative: an encrypted overlay, or pin Traefik and Nextcloud together |
| nextcloud, cron to `postgres:5432` | yes without `DATA_NODE` | plain, scram-sha-256 auth | yes (all content and credentials) | **`DB_TLS`** |
| `pgdump` to `postgres:5432` | yes without `DATA_NODE` | plain | yes (full dumps) | **`DB_TLS`** |
| nextcloud, cron to `redis:6379` | yes without `DATA_NODE` | plain, no auth | medium (sessions, locks, cache) | not implemented: no cheap, verifiable hybrid path. Pin it with `DATA_NODE` |
| nextcloud to `clamav:3310` | yes without `DATA_NODE` | plain, every upload is streamed | yes | not possible: clamd has no TLS. Pin it with `DATA_NODE` (it is pinned with the rest) |
| nextcloud to Garage S3 (external storage) | yes, always (separate stack) | plain HTTP on the overlay | yes (the pod data itself) | **`S3_NETWORK`, `S3_TLS_CA_CERT`** with `skstor.S3_TLS` (see the skstor README) |
| Docker Swarm overlay (VXLAN) under all of the above | yes | clear unless the network is created `encrypted` (classical IPsec) | n/a | out of scope here |

### Database TLS (`DB_TLS`)

Set `DB_TLS: true` and put three PEM values in the vault. The deploy writes
them root-only under `/var/data/config/skpods-<env>/tls/` on the manager,
`docker stack deploy` turns them into swarm secrets (named with a hash of the
content, so a changed certificate rolls the services), and Postgres starts with
`ssl=on`, `ssl_min_protocol_version=TLSv1.3`, the certificate and key from
`/run/secrets`. Nextcloud and cron get `PGSSLMODE=verify-full`,
`PGSSLROOTCERT` and `PGSSLMINPROTOCOLVERSION=TLSv1.3` (libpq reads them; the
PHP pgsql driver and `occ` go through libpq), and the `pgdump` service the same.
The server certificate must carry the SAN `postgres` (the service name the
clients connect to), or `verify-full` refuses it.

A throwaway CA and server certificate (P-256; keep the CA key off the cluster):

```bash
openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 825 \
  -subj "/CN=skpods-db-ca" -keyout ca.key -out ca.crt
openssl req -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes \
  -subj "/CN=postgres" -keyout db-server.key -out db-server.csr
printf 'subjectAltName=DNS:postgres\nextendedKeyUsage=serverAuth\n' > ext
openssl x509 -req -in db-server.csr -CA ca.crt -CAkey ca.key -CAcreateserial \
  -days 825 -extfile ext -out db-server.crt
```

**What is and is not hybrid.** The hybrid key exchange X25519MLKEM768 (ML-KEM
as standardized in FIPS 203, combined with X25519) is negotiated only when both
ends support it:

- Client side: the Nextcloud image's libpq must be linked against OpenSSL 3.5 or
  newer. The upstream `nextcloud:*-apache` image (Debian trixie) is; an
  instance-built image may not be: check `docker exec <task> openssl version`
  (or the `libssl` package) before relying on it.
- Server side: **Postgres 18 or newer.** Postgres 17 and older set exactly one
  ECDH curve (`ssl_ecdh_curve`, default `prime256v1`) and no group list, so the
  server refuses X25519MLKEM768 and the handshake falls back to a classical
  P-256 key exchange. An instance pinned to `postgres:17.7-alpine` therefore
  still gets TLS 1.3 with server authentication (confidentiality and integrity
  against a network observer today), but **not** a hybrid key exchange. Moving
  to Postgres 18 is a major upgrade (the data directory layout changes), not
  something this knob does for you: see [Upgrading Postgres to 18](#upgrading-postgres-to-18).
  On a Postgres 18+ `POSTGRES_IMAGE`, the default `postgres:18.7-alpine`
  included (alpine, OpenSSL 3.5), the role passes `ssl_groups` (`DB_TLS_GROUPS`).
- Authentication stays classical (ECDSA certificates, scram-sha-256). Hybrid key
  exchange protects the recorded session against later decryption; it does not
  make the certificate chain post-quantum.
- The server still accepts plain connections from clients that do not ask for
  TLS (the cluster's `pg_hba.conf` rule is `host`). Every client in this stack
  asks for `verify-full`; to refuse plain ones you must also change `pg_hba.conf`
  to `hostssl` by hand.

Check from a container on the `skpods-<env>` overlay with an OpenSSL 3.5+
`s_client`: `openssl s_client -starttls postgres -connect postgres:5432 -groups
X25519MLKEM768 -CAfile ca.crt` prints `Negotiated TLS1.3 group:
X25519MLKEM768` on Postgres 18, and a handshake failure on 17 when only that
group is offered. In Postgres, `select ssl, version from pg_stat_ssl where pid =
pg_backend_pid()` shows `t` and `TLSv1.3` for the connecting client.

Rollback: set `DB_TLS: false` and redeploy. Postgres restarts without `ssl`
and the clients lose the `PGSSL*` variables; the swarm secrets stay until
removed (`docker secret rm`).

### S3 external storage over TLS

The role does not create the S3 mount. With `skstor.S3_TLS` on, join the skstor
overlay with `S3_NETWORK: skstor-<env>`, give the CA that signed the S3
certificate as `S3_TLS_CA_CERT`, and add the mount with the TLS endpoint, for
example `occ files_external:create ... amazons3 amazons3::accesskey -c
bucket=<bucket> -c hostname=skstor-<env>-s3-tls -c port=3943 -c use_ssl=true
-c use_path_style=true -c region=garage` (the hostname must be in the
certificate's SAN). Nextcloud's S3 client verifies against the store the CA was
imported into. A rotated CA is imported under a new name; remove the old one
with `occ security:certificates:remove`.

## Networks

| Network | Purpose |
|---|---|
| `skpods-<env>` | Service-local overlay: `172.16.184.0/24` (prod), `172.16.185.0/24` (staging), `172.16.186.0/24` (dev) |
| `INGRESS_NETWORK` | Traefik ingress (default `cloud-public-<env>`) |

## Storage

Everything is under `/var/data` by default (shared storage): the code tree,
config and Files (`APP_PATH`), Postgres and Redis (`/var/data/runtime`).
A user's pod is the `solid/` folder in their Files, so it is backed up and
inspectable as ordinary files.

## Upgrading Postgres to 18

Framework default: `postgres:18.7-alpine` (pinned `tag@sha256:digest`) for the server and the
`pgdump` sidecar. Until this release the default was `postgres:17.7-alpine`. Postgres 18 is what
lets the database link offer the hybrid post-quantum key exchange (`ssl_groups`, see
[docs/PQC.md](../../../../docs/PQC.md#postgres-majors-and-the-hybrid-key-exchange)); 17 and older
accept a single classical curve. **Postgres 18 cannot open a 17 data directory, and the upgrade is
never automatic.**

- **Fail-closed guard.** Before any file is rendered, `shared/tasks/postgres_major_guard.yml` reads
  `PG_VERSION` under `POSTGRES_PATH` (default `/var/data/runtime/skpods-<env>/postgres`, on
  `DATA_NODE` when set) and stops the play when the data on disk is another major than
  `POSTGRES_IMAGE`, or in the other layout. The running stack, its compose file and its deploy
  script are left untouched. A fresh install (no `PG_VERSION`) passes. **Doing nothing is safe**:
  an existing 17 instance that redeploys on the new default is refused with a message naming this
  section, and keeps running 17.
- **Data layout.** 18+ images keep the cluster in `/var/lib/postgresql/<major>/docker` and declare
  `VOLUME /var/lib/postgresql`, so for an 18+ `POSTGRES_IMAGE` the compose file mounts
  `POSTGRES_PATH` at `/var/lib/postgresql`; a 17 or older image keeps `/var/lib/postgresql/data`.
  Never mount `/var/lib/postgresql/data` under an 18 image.
- **To stay on 17** (for now): pin the old default in the vault. The rendered stack is then
  byte-identical to the previous release's.

  ```yaml
  skpods:
    POSTGRES_IMAGE: "postgres:17.7-alpine@sha256:bb377b7239d2774ac8cc76f481596ce96c5a6b5e9d141f6d0a0ee371a6e7c0f2"
  ```

- **To move to 18:** dump and restore, below. Not `pg_upgrade`: it needs the old and the new
  binaries in one container (a third-party image), and a Postgres 18 `initdb` enables data
  checksums by default, so a 17 cluster without them only upgrades into a new cluster made with
  `--no-data-checksums`. A Nextcloud database is small; a logical dump avoids both problems and
  the restore below was rehearsed from `postgres:17.7-alpine` to `postgres:18.7-alpine`.

### Runbook: dump and restore (17 to 18)

All commands run on the swarm manager; with `DATA_NODE` set, run them on that node. `<stack>` is
`skpods-<env>`, `<pg>` is `POSTGRES_PATH`, `<dumps>` is `DB_DUMP_PATH` (default
`<APP_PATH>/database-dump`), `<user>` and `<db>` are `DB_USER` and `DB_NAME` (default `nextcloud`).
Nextcloud and cron are down from step 1 to step 4.

1. **Stop the writers and take a fresh dump** (mandatory, even with recent `pgdump` dumps):
   `docker service scale <stack>_nextcloud=0 <stack>_cron=0`, then
   `docker exec "$(docker ps -q -f name=<stack>_postgres)" pg_dump -Fc -U <user> -d <db> > <dumps>/pre-pg18.pgc`
   and check it: `docker exec -i "$(docker ps -q -f name=<stack>_postgres)" pg_restore -l < <dumps>/pre-pg18.pgc | grep -c 'TABLE DATA'`
   must print a number above zero. Keep the file `0600`.
2. **Remove the stack and move the old data aside** (the rollback copy): `docker stack rm <stack>`,
   wait until `docker ps -f name=<stack>_` is empty, then `mv <pg> <pg>.pg17` and
   `mkdir -m 0700 <pg> && chown 70:70 <pg>` (uid 70 = `postgres` in the alpine image).
3. **Initialise 18 and restore before Nextcloud starts** (Nextcloud's `config.php` says installed,
   so it must never see an empty database):

   ```sh
   IMG='postgres:18.7-alpine@sha256:0115267ab5a509022df9319c77be365cef335adb71556c75f60f5360ee247e71'
   docker run -d --name <stack>-pg18-restore --env-file /var/data/config/<stack>/postgres.env \
     -v <pg>:/var/lib/postgresql -v <dumps>:/dump:ro "$IMG"
   until docker exec <stack>-pg18-restore pg_isready -h 127.0.0.1 -U <user> -d <db>; do sleep 2; done
   docker exec <stack>-pg18-restore pg_restore -U <user> -d <db> --single-transaction --exit-on-error /dump/pre-pg18.pgc
   docker exec <stack>-pg18-restore psql -U <user> -d <db> -Atc 'SHOW server_version' -c 'SELECT count(*) FROM oc_users'
   docker stop <stack>-pg18-restore && docker rm <stack>-pg18-restore
   ```

   `-h 127.0.0.1` matters: the image's first-start server listens on the socket only, so a TCP
   answer means initialisation has finished. `ls <pg>` now shows `18/`.
4. **Deploy.** Remove any 17 pin of `POSTGRES_IMAGE` (or pin the 18 image) and run the playbook.
   The guard sees `<pg>/18/docker/PG_VERSION` and passes. Sign in, open a pod, and check that a
   `pgdump` dump appears in `<dumps>` after its first run.
5. **Clean up** after a few days of good operation: remove `<pg>.pg17` and `pre-pg18.pgc`.

**Rollback.** `docker stack rm <stack>`, move `<pg>` aside, move `<pg>.pg17` back, pin
`POSTGRES_IMAGE` to the 17 image above, redeploy. Anything written after step 4 is lost on
rollback.

## Related projects / See also

- [SOP.md](./SOP.md): deploy, verify, reset, troubleshoot.
- [`skhub`](../skhub/README.md): the full Nextcloud role (file sync and
  collaboration). skpods is a separate, slim Nextcloud and shares nothing
  with it.
- [Solid Protocol](https://solidproject.org/TR/protocol),
  [Solid-OIDC](https://solidproject.org/TR/oidc),
  [WAC](https://solidproject.org/TR/wac).
- [docs/v1-service-catalog.md](../../../../docs/v1-service-catalog.md#skpods).

## Data directories

A deploy creates this role's data directories only when they are missing. It
never changes the owner, group or mode of an existing one, because the service
that writes it owns it after the first start. If a directory has the wrong
owner, fix it by hand once.
