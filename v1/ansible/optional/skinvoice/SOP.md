# skinvoice: Standard Operating Procedures

Deploys and operates [Invoice Ninja](https://github.com/invoiceninja/invoiceninja) v5 (Elastic License 2.0, source-available) on the swarm: invoicing, quotes, recurring billing, a client portal and online payments for a small service business. Called by: the operator (deploys, upgrades, restores). Companion: [README.md](./README.md) (what it is, the license, what stays public, the vault block).

Conventions in this file: placeholders are `<env>` (`dev`, `staging`, `prod`), `<instance>`, `<host>` (the public host), `<stamp>` (a backup timestamp). Real names live in the instance repo. The stack is `skinvoice-<env>`; its services are `skinvoice-<env>_app`, `_web`, `_db`, `_redis` and `_backup`.

## 1. Overview

**Purpose.** Give a small business one place to bill its own clients: quotes that become invoices, recurring invoices with auto-bill, reminders, expenses and time, PDFs and email, and a client portal where clients view, approve and pay through the business's own payment gateway account.

**Scope, what it owns.** The five services of the stack, the MariaDB database (every client, invoice and payment, and the gateway credentials, encrypted with `APP_KEY`), `storage/` (logos, documents, e-invoice files), the Redis queue, and the nightly backups in `DATA_PATH/backup`.

**What it explicitly does NOT do.**

- It does not offer invoicing to other businesses. The Elastic License 2.0 forbids providing Invoice Ninja to third parties as a hosted or managed service (README "License").
- It does not hold card data. Card entry happens on the gateway's own fields (Stripe Elements, PayPal and so on); Invoice Ninja keeps gateway tokens, never card numbers.
- It does not sell subscriptions to the estate's apps. That is [skpayment](../skpayment/README.md).
- It does not copy its backups offsite. skbackup picks up `DATA_PATH/backup`.
- It does not remove Invoice Ninja's branding. That is the paid white-label license key.

**Why the public router matters.** Clients and payment gateways never have an SSO account. A forward-auth middleware on `/client/`, `/payment_webhook/` or `/api/` would lock clients out of their invoices and make every gateway webhook fail silently (a paid invoice would stay unpaid in the books). The deploy refuses that configuration, and a render test proves those paths never carry SSO.

**Service management (ITIL operating model).** This SOP follows [`ITIL_AND_RUNBOOK_OPERATING_MODEL_STANDARD`](https://github.com/smilinTux/sk-standards/blob/main/standards/ITIL_AND_RUNBOOK_OPERATING_MODEL_STANDARD.md): the runbooks in Appendix A are version-controlled definition, not state. Incidents and follow-ups are recorded in the ITIL and GTD stores, never in this repo.

## 2. Architecture

```mermaid
flowchart TD
    subgraph edge["Traefik (skfence / skfenceha)"]
        r1["skinvoice[-env]<br/>Host(host)<br/>TRAEFIK_MIDDLEWARES + SSO_MIDDLEWARE"]
        r2["skinvoice[-env]-public<br/>Host(host) && public paths<br/>priority 1000, never SSO"]
    end
    subgraph stack["stack skinvoice-env"]
        web["web: nginx :8080<br/>public/ and storage/ read-only"]
        app["app: invoiceninja-debian<br/>php-fpm :9000, 2 x queue:work,<br/>schedule:work, Chrome"]
        db[("db: MariaDB<br/>DATA_PATH/db")]
        redis[("redis: AOF<br/>DATA_PATH/redis")]
        backup["backup: skinvoice-backup loop"]
    end
    r1 --> web
    r2 --> web
    web -->|FastCGI| app
    app --> db
    app --> redis
    backup -->|mariadb-dump| db
    backup -->|"tar storage/ (read-only)"| out[("DATA_PATH/backup")]
```

- **app** is the official image. Its entrypoint (`init.sh`) copies the image's `public/` into the bind mount, chowns `public/` and `storage/`, caches config, runs `migrate --force`, and on an empty database seeds it and creates the first account from `IN_USER_EMAIL` and `IN_PASSWORD` (the vault's `ADMIN_EMAIL` and `ADMIN_PASSWORD`). Then supervisord starts php-fpm, two queue workers and the scheduler. One replica, `stop-first`, because a second task would run the scheduler twice.
- **web** is plain nginx. The app image has no web server. It serves static files from `public/` and `public/storage` (a link into `storage/app/public`) and passes PHP to `app:9000`, which it re-resolves through swarm's DNS.
- **db** carries the same tc.log guard as skhub and skbook (a closed-but-not-deleted `tc.log` on an NFS datadir would crashloop MariaDB 12).
- **redis** holds the queue, the cache (including the OIDC exchange code) and sessions.
- **backup** sleeps until `BACKUP_TIME`, then dumps and archives (§6 "Backups").

Traefik routing:

| Router | Rule | Middlewares | Serves |
|---|---|---|---|
| `skinvoice[-env]` | `Host(<host>)` | `TRAEFIK_MIDDLEWARES` (default `default-no-error-pages@file`), plus `SSO_MIDDLEWARE` if set | The admin web app (`/`) and anything not public |
| `skinvoice[-env]-public` | `Host(<host>) && (<public paths>)`, priority 1000 | The admin chain with error-pages swapped out, or `PUBLIC_MIDDLEWARES`; never forward auth | Portal, payments, webhooks, API, static files (README "What stays public") |

## 3. Build

Nothing is built. Every image is upstream, pinned by tag and digest in the playbook's play vars (`ski_default_app_image`, `ski_default_web_image`, `ski_default_db_image`, `ski_default_redis_image`) and repeated as the compose template's fallback; a test keeps the two equal. To find the digest of a new release:

```bash
docker buildx imagetools inspect invoiceninja/invoiceninja-debian:<tag> --format '{{json .Manifest.Digest}}'
```

## 4. Test

From the repository root:

```bash
python -m pytest -q v1/tests/test_skinvoice_render.py v1/tests/test_skinvoice_backup.py
python v1/tests/render/render_playbooks.py --service skinvoice
```

- `test_skinvoice_render.py` renders the real playbook with Ansible for every env and checks the services, mounts, networks, the two routers (every public path wins the public router with no SSO in its chain, every admin path wins the admin router with SSO when set), the env files, the secret file modes, and every fail-closed guard.
- `test_skinvoice_backup.py` runs the backup script with a fake `mariadb-dump`: a good run, a failed dump that keeps the old files, a cut-short dump, and retention.
- The shared guards (`test_mariadb_tclog_guard.py`, `test_mariadb_major_default.py`, `test_error_pages_api_paths.py`, `test_portal_tile_lint.py`, `test_networks_registry.py`) include skinvoice.

Local smoke run, no swarm: the decision record's screenshots came from a plain `docker compose` run of the same pinned images and the env files and nginx site the render gate produced, on `127.0.0.1` (see [docs/decisions/skinvoice.md](../../../../docs/decisions/skinvoice.md#how-it-was-tested)). That run also took a real backup with `skinvoice-backup once` and restored the dump into a scratch database. For a local run set `APP_URL=http://127.0.0.1:<port>` and `REQUIRE_HTTPS=false`, and `docker compose down -v` afterwards.

## 5. Release / Deploy

```bash
ansible-playbook -i envs/<env>/inventory.ini \
  framework/v1/ansible/optional/skinvoice/deploy_skinvoice-<env>.yml \
  -e target_manager_group=swarm_managers \
  --vault-password-file ~/.vault_pass_env/.<instance>_<env>_vault_pass
```

What the play does, in order:

1. Loads the vault and **fails closed** naming any missing `skinvoice.APP_KEY`, `DB_PASSWORD`, `DB_ROOT_PASSWORD`, `ADMIN_EMAIL` or `ADMIN_PASSWORD`. It also refuses a malformed `APP_KEY` (must be `base64:` plus 32 random bytes), an `ADMIN_PASSWORD` under 12 characters, a bad `ADMIN_EMAIL`, a half-set OIDC block, a bad `BACKUP_TIME` or `BACKUP_TZ`, an image without `@sha256:`, forward auth in `TRAEFIK_MIDDLEWARES` or `PUBLIC_MIDDLEWARES`, and a `DATA_PATH` outside `/var/data` without `DATA_NODE`.
2. Creates `/var/data/config/skinvoice-<env>/` and the data directories (`public`, `storage`, `db`, `redis`, and `backup` at mode 0700).
3. Writes the three env files (`skinvoice.env`, `skinvoice-db.env`, `skinvoice-backup.env`) root-only, mode 0600, the nginx site, the compose file and the deploy script; copies the backup script.
4. Creates the overlay network, pre-pulls the images (a registry refusal stops the play before the running stack is touched), and runs `docker stack deploy --prune`.
5. Force-restarts a service only when the play changed a file it reads that the stack spec cannot see (an env file, the nginx site, the backup script), and never on its first install.
6. Waits up to ten minutes for `app` to reach 1/1, then prints the admin and portal URLs.
7. Creates or updates the Authentik portal tile.

**First deploy takes minutes.** Migrations and seeding run before php-fpm starts; the health check's `start_period` (600 s) and the wait loop cover it.

**Rollback.** The image tag is the only version. Rolling the app image back after migrations ran is not supported by upstream; restore the backup taken before the upgrade instead (RB-SKINVOICE-03). `probe.yml` declares `schema_changing: true` for that reason.

## 6. Configuration / Usage

The full vault block, with defaults, is in [README.md "Configuration (vault)"](./README.md#configuration-vault). The knobs that need judgment:

- **`APP_KEY`.** Generate once with `echo "base64:$(openssl rand -base64 32)"`. Laravel encrypts gateway credentials and bank tokens with it. Never rotate it in place.
- **`ADMIN_EMAIL` / `ADMIN_PASSWORD`.** Used once, on the first start against an empty database. Changing them later changes nothing in the app; change the password in the app (Settings, User Details).
- **`TRUSTED_PROXIES`** defaults to `*`. Only nginx (on the private stack network) reaches php-fpm, and only Traefik reaches nginx, so the forwarded headers come from Traefik. Narrow it (for example to the cloud-public subnet) if your estate prefers.
- **Mail.** Without `MAIL_HOST` the app logs mail instead of sending it (`MAIL_MAILER=log`), so invoices are not delivered. Set `MAIL_HOST`, `MAIL_PORT`, `MAIL_USERNAME`, `MAIL_PASSWORD`, `MAIL_ENCRYPTION` (`tls` for STARTTLS on 587, `ssl` for 465) and `MAIL_FROM_ADDRESS`. Invoice Ninja can also send through Gmail, Microsoft, Postmark or Mailgun per company (Settings, Email Settings).
- **OIDC.** `OIDC_ISSUER`, `OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET` all or none (RB-SKINVOICE-05).
- **`extra_env`** passes anything else Invoice Ninja reads, for example `LICENSE_KEY` (white-label and e-invoicing), `NORDIGEN_SECRET_ID` and `NORDIGEN_SECRET_KEY` (bank feeds).

**Backups.** The `backup` service writes `skinvoice-db-<stamp>.sql.gz` and `skinvoice-storage-<stamp>.tar.gz` daily at `BACKUP_TIME` in `BACKUP_TZ`, each to a hidden temp file that is checked (gzip integrity; for the dump, mariadb-dump's `-- Dump completed` footer) before it is renamed into place. Files older than `BACKUP_KEEP_DAYS` are pruned only after a run where both succeeded. A manual run:

```bash
docker exec $(docker ps -q -f name=skinvoice-<env>_backup) skinvoice-backup once
```

**After the first sign-in** (in the app): company details and logo, invoice design, tax rates, a payment gateway (Settings, Payment Settings, Configure Gateways; the gateway's webhook URL is under `https://<host>/payment_webhook/...` and is public), email settings, and invite the other staff (Settings, User Management).

## 7. API / Reference

- **REST API:** `https://<host>/api/v1/...` with an `X-API-TOKEN` header (Settings, Account Management, Integrations, API Tokens). Upstream reference: <https://api-docs.invoicing.co/>.
- **Client portal:** `https://<host>/client/login`; invitation links are `https://<host>/client/<entity>/<key>`.
- **Health:** `https://<host>/health` returns `{"status":"ok","message":"API is healthy"}` (public router). nginx alone: `/nginx-health` inside the stack.
- **Artisan:** `docker exec -it $(docker ps -q -f name=skinvoice-<env>_app) php artisan <command>` (for example `ninja:check-data`, `queue:failed`, `migrate:status`).
- **Probe:** [`probe.yml`](./probe.yml) checks `/health` and `/client/login` (both public, so they work with `SSO_MIDDLEWARE` set).

## 8. Troubleshooting

| Symptom | Likely cause | Check / fix |
|---|---|---|
| The deploy stops with `skinvoice.<KEY> is missing` | A required secret is not in the vault | Add it (README vault block). |
| `app` restarts during the first start | Migrations and seeding are still running when something kills it | `docker service logs skinvoice-<env>_app`. If it is the health check, raise `HEALTH_CHECK_START_PERIOD`. If it is the OOM killer, raise `APP_MEMORY_LIMIT`. |
| `app` restarts a few times on the first deploy with `SQLSTATE[HY000] [2002] Connection refused` | The app's `migrate` ran before MariaDB accepted connections; the swarm restart policy retries | Normal; it settles once `db` is healthy. The first-run check (`accounts` table exists, no account yet) makes the retry safe. |
| `app` exits with "Initialization failed - Set IN_USER_EMAIL and IN_PASSWORD" | Empty database and an empty first admin | Cannot happen through the play (it fails closed); check a hand-edited env file. |
| 502 from Traefik on every path | `web` up, `app` not answering on 9000 | `docker service ps skinvoice-<env>_app`; nginx re-resolves `app` every 10 s. |
| PDFs blank or "PDF generation failed" | Chrome killed (memory) or `PDF_GENERATOR` changed | `docker service logs` for snappdf errors; raise `APP_MEMORY_LIMIT`; keep `PDF_GENERATOR=snappdf`. |
| Invoices "sent" but nobody receives them | No `MAIL_HOST`: mail goes to the log | Set the mail knobs, redeploy, send a test (Settings, Email Settings). |
| Paid invoices stay unpaid | The gateway's webhook cannot reach `/payment_webhook/...` | Check the gateway's webhook log; check nothing in `PUBLIC_MIDDLEWARES` blocks it (for example a geo-block). |
| Gateway credentials unreadable, "The MAC is invalid" | `APP_KEY` changed or a restore used another key | Restore the original `APP_KEY` (KE-SKINVOICE-1). |
| Recurring invoices or reminders did not go out | Scheduler not running, or two app tasks | `docker exec <app task> ps -eo pid,args` must show `schedule:work`; `docker service ls` must show `app` 1/1. |
| `chown: Operation not permitted` in the app log | `storage/` on NFS with root squash | Export the share without root squash for this path, or use a local `DATA_PATH` with `DATA_NODE`. |
| MariaDB crashloops "Bad magic header in tc log" | Closed tc.log not deleted on NFS | The wrapper moves it aside; if it still loops, see skhub's SOP for the crashed-log case. |
| Login works, then "Page Expired" (419) | Session or CSRF lost: `redis` restarted without AOF, or `APP_URL` does not match the host | `docker service logs skinvoice-<env>_redis`; `APP_URL` is `https://<host>`. |
| Backup log "database dump failed" | Wrong `DB_*` in `skinvoice-backup.env`, db down | `docker service logs skinvoice-<env>_backup`; the previous dumps are kept. |

## 9. Maturity-tier + Version reference

- **Maturity tier:** `T0, Classical`. TLS terminates at Traefik; at-rest protection of secrets in the database is Laravel's own AES-256 encryption with `APP_KEY`. This role adds no cryptography.
- **Crypto component status:** not a crypto component under `SK_REPO_DOC_STANDARD`'s operative definition. No `docs/CRYPTO_SPEC.md`.
- **Version phase:** framework `v1` tree (this repo's [Versions table](../../../../README.md#versions)). The role has no version of its own; it ships with the framework release. Pinned upstream:

| Image | Tag | Digest |
|---|---|---|
| `invoiceninja/invoiceninja-debian` | `5.14.1` | `sha256:e1b63474b7d95268eb82430b78d759ca5872e8cf626d15cbb76e5d078c577f7f` |
| `nginx` | `1.30.8-alpine` | `sha256:8eb04fe3b385090e9aa02961f77398ad09b6bf33ab07f6669a5bb7acce22c0d3` |
| `mariadb` | `12.3.3` | `sha256:4ebbcf100a3ba320766dfa0e1af008df12261301db6ef72798c7650f70794aed` |
| `redis` | `8.10.3-alpine` | `sha256:7958cfbb9d152f87dadfbc89f1b0b15938f0b81ff8982feb327476f4911935c3` |

- **CRYPTOGRAPHY_STANDARD compliance:** N/A.

**Open gaps** (recorded, not hidden):

| Gap | Why it is not closed here |
|---|---|
| `SSO_MIDDLEWARE` guards the admin web app shell only | The admin app, the mobile and desktop apps all call `/api/v1`, so `/api/` must stay outside forward auth. Native OIDC is the real single sign-on. |
| No automated restore test | A restore needs a running stack; RB-SKINVOICE-03 is run by hand. |

## Appendix A: Runbooks (ITIL operating model)

Each runbook names its class (`incident response`, `standard change`, `normal change`), whether it is reversible, and its blast radius. Rules for all of them:

1. **Back up first.** Before any change that touches the app image, the database or `APP_KEY`, run `skinvoice-backup once` and copy the two files off the node.
2. **Never print a secret.** Read vault values with `ansible-vault view`, not into a shared terminal or a ticket.
3. **Never screenshot or copy client data** into a ticket, a chat or this repo.
4. **Recording.** Incident runbooks (06) are recorded as an ITIL incident (`source skinvoice`). Change runbooks (02, 03, 04) are proposed as a change with their "Reversible" text as rollback.

### RB-SKINVOICE-01: First deploy

| | |
|---|---|
| Class | `standard change` |
| Reversible | Yes: `docker stack rm skinvoice-<env>`, then remove `DATA_PATH` (only before real data exists). |
| Blast radius | The new stack only. |

1. Generate `APP_KEY`, `DB_PASSWORD`, `DB_ROOT_PASSWORD`, `ADMIN_PASSWORD`; put them, `ADMIN_EMAIL` and the mail knobs in the vault.
2. Run the play (§5). Expect several minutes on the first start.
3. Sign in at `https://<host>/` with `ADMIN_EMAIL` / `ADMIN_PASSWORD`. Change the password, turn on 2FA.
4. Configure the company, a gateway (test mode first), and email. Send a test invoice to yourself and pay it in test mode; check the payment shows on the invoice (proves the webhook path is public).
5. Confirm a backup ran the next morning (`ls -l DATA_PATH/backup`).

### RB-SKINVOICE-02: Upgrade Invoice Ninja

| | |
|---|---|
| Class | `normal change` (migrations run on start) |
| Reversible | Only by restore (RB-SKINVOICE-03) of the backup from step 2. |
| Blast radius | All billing data of the instance. |

1. Read the upstream release notes from the pinned tag to the new one; look for breaking changes and required env.
2. `skinvoice-backup once`; copy both files off the node.
3. Set `IMAGE` in the vault (or bump the defaults by PR) to `invoiceninja/invoiceninja-debian:<tag>@sha256:<digest>`.
4. Run the play. `app` stops, the new task migrates, then serves.
5. Check `/health`, sign in, open an invoice PDF, open the client portal from an invitation link.

### RB-SKINVOICE-03: Restore from a backup

| | |
|---|---|
| Class | `normal change` |
| Reversible | Take a fresh backup first; restoring that undoes this. |
| Blast radius | All billing data since `<stamp>` is lost. |

1. Keep `APP_KEY` exactly as it was when the backup was taken.
2. Scale the app down: `docker service scale skinvoice-<env>_app=0`.
3. Restore the database:
   ```bash
   gunzip -c DATA_PATH/backup/skinvoice-db-<stamp>.sql.gz | \
     docker exec -i -e MYSQL_PWD="<DB_ROOT_PASSWORD>" $(docker ps -q -f name=skinvoice-<env>_db) \
     mariadb -u root <DB_DATABASE>
   ```
   (Type the password at a prompt or read it from a root-only file; do not leave it in shell history.)
4. Restore storage: `tar -C DATA_PATH/storage -xzf DATA_PATH/backup/skinvoice-storage-<stamp>.tar.gz`.
5. `docker service scale skinvoice-<env>_app=1`; wait for 1/1; check an invoice PDF and a logo.

### RB-SKINVOICE-04: Rotate the database passwords

| | |
|---|---|
| Class | `standard change` |
| Reversible | Yes: put the old values back and redeploy. |
| Blast radius | The app is down until the new password matches. |

MariaDB reads `MARIADB_PASSWORD` only when it creates a datadir. Change the user's password in the database first (`ALTER USER '<DB_USER>'@'%' IDENTIFIED BY '...'`), then set the same value in the vault and redeploy (the play restarts `app` and `backup` because their env files changed). Same for `DB_ROOT_PASSWORD` with `'root'@'%'` and `'root'@'localhost'`. **Never rotate `APP_KEY`** this way: see KE-SKINVOICE-1.

### RB-SKINVOICE-05: Turn on OIDC sign-in with Authentik

| | |
|---|---|
| Class | `standard change` |
| Reversible | Yes: remove the three `OIDC_*` secrets and redeploy; password login keeps working throughout. |
| Blast radius | Staff sign-in only. |

1. In Authentik create an OAuth2/OpenID provider (confidential client, redirect URI `https://<host>/auth/oidc`, scopes `openid profile email`) and an application with slug `skinvoice`.
2. Make sure every staff member already exists in Invoice Ninja with the same, verified email. OIDC never creates users.
3. Set `OIDC_ISSUER` (`https://<sso-host>/application/o/skinvoice/`), `OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET`; optionally `OIDC_PROVIDER_LABEL` and `OIDC_AUTO`. Redeploy.
4. Sign out, use the new button on the login page.

### RB-SKINVOICE-06: Queue or PDFs stuck

| | |
|---|---|
| Class | `incident response` |
| Reversible | Yes (restarts only). |
| Blast radius | Pending emails and PDFs are delayed. |

1. `docker exec $(docker ps -q -f name=skinvoice-<env>_app) ps -eo pid,args`: the php-fpm master, two `artisan queue:work` and one `artisan schedule:work` must be there (the image's supervisord has no `supervisorctl` socket).
2. `php artisan queue:failed` lists failed jobs; `php artisan queue:retry all` after the cause is fixed.
3. Check `redis` is 1/1 and `app` has memory headroom (`docker stats`); Chrome needs a few hundred MB per PDF.
4. Restart the app: `docker service update --force skinvoice-<env>_app`.

## Appendix B: Known errors (KEDB seed text)

| Id | Symptom | Root cause | Workaround | Runbook |
|---|---|---|---|---|
| KE-SKINVOICE-1 | "The MAC is invalid" or gateways fail after a restore or redeploy | `APP_KEY` changed; the encrypted gateway and bank credentials cannot be decrypted | Restore the original `APP_KEY`; otherwise re-enter every gateway credential | RB-SKINVOICE-03 |
| KE-SKINVOICE-2 | Clients get the SSO login page from an invoice link; webhooks fail | Forward auth put on the public paths by hand (outside the play) | Remove it; the play refuses it | §2 routing |
| KE-SKINVOICE-3 | Invoice PDF says "Powered by Invoice Ninja" | No white-label license | Buy the white-label license (USD 40 per year) and enter the key; never patch the branding out | README "License" |

<!-- docs-evidence
     Executed by the docs-check gate (DOCS_FRESHNESS_STANDARD 1.3), run from the
     repository root. Hermetic: repo-local, no network, no live host.
verified: 2026-12-03
checks:
  - name: all three deploy playbooks exist
    run: for e in dev staging prod; do test -f v1/ansible/optional/skinvoice/deploy_skinvoice-$e.yml || exit 1; done
  - name: documented app image matches the prod playbook pin
    run: grep -q 'invoiceninja/invoiceninja-debian:5.14.1@sha256:e1b63474b7d95268eb82430b78d759ca5872e8cf626d15cbb76e5d078c577f7f' v1/ansible/optional/skinvoice/deploy_skinvoice-prod.yml
  - name: public router never carries the SSO middleware (render test)
    run: grep -q 'def test_portal_payment_and_api_paths_never_meet_sso' v1/tests/test_skinvoice_render.py
  - name: SOP has the nine required sections, a mermaid diagram and six runbooks
    run: f=v1/ansible/optional/skinvoice/SOP.md; test "$(grep -c '^## [1-9]\. ' $f)" = 9 && grep -q 'mermaid' $f && test "$(grep -c '^### RB-SKINVOICE-' $f)" = 6
  - name: no em or en dashes in these docs (writing standard)
    run: ! grep -q $'\xe2\x80\x94\|\xe2\x80\x93' v1/ansible/optional/skinvoice/README.md v1/ansible/optional/skinvoice/SOP.md
-->
