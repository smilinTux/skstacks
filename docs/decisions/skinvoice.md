# skinvoice: invoicing, quotes, client portal and online payments

| | |
|---|---|
| **Status** | `built` |
| **Pick** | Invoice Ninja `5.14.1` (Elastic License 2.0, SPDX `Elastic-2.0`, source-available) |
| **Runner-up** | InvoiceShelf |
| **Role** | [`v1/ansible/optional/skinvoice`](../../v1/ansible/optional/skinvoice/README.md) |
| **Last reviewed** | 2026-12-03 |

## What this slot is for

A small service business (a consultancy, a studio, a trade) needs to send its clients quotes and invoices, bill retainers on a schedule, chase late payers, and let clients pay online and download their own invoices. This slot is that billing app: staff use the admin app, clients use a portal they reach from an emailed link, and a payment gateway reports payments back by webhook. It replaces a hosted invoicing SaaS (FreshBooks, Zoho Invoice, QuickBooks invoicing, the hosted Invoice Ninja) or a spreadsheet and a word processor.

It is not [skpayment](../../v1/ansible/optional/skpayment/README.md), which sells subscriptions to the estate's own apps through Stripe Checkout. That one is a gateway for software; this one bills clients for work.

## What we required

- **Client portal and online payments**: clients view, approve and pay without an account of their own, through the gateways a small business actually has (Stripe, PayPal, GoCardless, Mollie, bank transfer). This is the reason the slot exists.
- **The billing basics, finished**: quotes that convert to invoices, recurring invoices with auto-bill, reminders, partial payments, credits, taxes, PDF output that looks professional, multiple currencies.
- **License**: OSI open source preferred; source-available is acceptable when the restriction does not touch an estate billing its own clients, and is stated plainly.
- **SSO**: native OIDC for staff. The portal, payment pages and webhooks must stay public whatever the SSO setup is.
- **Swarm fit**: official image, state in a database plus a files directory, no host networking or privileged mode.
- **Footprint**: a few hundred MB idle for one company.
- **Upstream health**: frequent releases, several maintainers, no sign of abandonment.
- **Backup and portability**: a plain SQL dump plus a files directory; CSV and API export.
- **Clients**: browser admin app, mobile apps, a documented REST API.

## Contenders

Checked on 2026-12-03 against each project's repository, license file, latest release and official Docker material.

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| [Invoice Ninja](https://github.com/invoiceninja/invoiceninja) 5.14.1 (2026-11-27) | Elastic License 2.0, source-available (was Attribution Assurance License until June 2021) | 4 containers here (php-fpm app with workers and scheduler, nginx, MariaDB, Redis); about 2 GB limit set for Chrome PDF rendering | Native generic OIDC since 5.13.38 (existing users only); Google, Microsoft; 2FA and passkeys | Everything in the requirements, finished: client and vendor portals, about 25 gateways, recurring with auto-bill, quotes, expenses, time, e-invoicing; official Docker image; very frequent releases (30 tagged releases from August to November 2026); mobile and desktop apps; REST API | Not OSI open source: no offering to third parties as a hosted service, license key functionality must not be circumvented; "Powered by Invoice Ninja" on client pages and PDFs unless you buy the USD 40 per year white-label; e-invoicing needs a license key | **Pick** |
| [InvoiceShelf](https://github.com/InvoiceShelf/InvoiceShelf) 2.4.8 (2026-11-22); 3.0.0-alpha.17 | AGPL-3.0 | 1 container with SQLite, or 2 with MariaDB or Postgres; scheduler inside | 2.x: none. 3.x preview: native generic OIDC | OSI licensed; modern Laravel and Vue UI; customer portal; very active (the maintained successor of Crater); light | Online payments are an add-on module (Stripe, PayPal, Razorpay) that supports 2.x only, with a rebuilt billing module planned for 3.x; OIDC only in an alpha; younger and smaller project | Runner-up |
| [Dolibarr](https://github.com/Dolibarr/dolibarr) 24.0.4 (2026-11-25) | GPL-3.0-or-later | 2 containers (app, MariaDB or Postgres) | OpenID Connect login, LDAP, Google | OSI licensed; WebPortal for customers, public online payment pages with Stripe and PayPal modules in core; very mature, very active | A full ERP and CRM: hundreds of modules to switch off, an older UI, much more surface than invoicing needs | Considered: the pick when the business wants an ERP, not an invoicing app |
| [Akaunting](https://github.com/akaunting/akaunting) 3.3.2 (2026-11-20) | Business Source License 1.1 since 2023-10-03 (free use capped at 2 users, 1 company, 1,000 invoices; each version becomes GPL-3.0 after 4 years) | 2 containers | None | Accounting, not just invoicing; client portal | Source-available with usage caps; Stripe is a paid app, only PayPal Standard and offline methods are bundled; no SSO | Rejected: tighter license than the pick and fewer gateways |
| [Kimai](https://github.com/kimai/kimai) 2.74.0 (2026-11-28) | AGPL-3.0 (MIT before 2.0) | 2 containers | SAML, LDAP (no OIDC) | Excellent time tracking that produces invoices; free customer-portal plugin | Invoices without online payment; a time tracker first | Rejected: no payment gateways |
| [SolidInvoice](https://github.com/SolidInvoice/SolidInvoice) 3.1.4 (2026-12-01) | MIT | 2 containers | Google OAuth only | OSI licensed; per-invoice pay links through Payum (Stripe, PayPal and more) | No full client portal; small project | Rejected: no portal |
| [InvoicePlane](https://github.com/InvoicePlane/InvoicePlane) v1.7.2 (2026-08-28) | MIT, plus a trademark notice | No official Docker image | None | Simple, MIT; guest portal; Stripe and PayPal | No official image, no SSO, older code base | Rejected: no official image |
| [Crater](https://github.com/crater-invoice-inc/crater) 6.0.6 (2022-03-06) | AGPL-3.0 | | | Was a popular modern invoicer | Abandoned: last commit 2023-02-19. InvoiceShelf is its maintained fork | Rejected: abandoned |
| [Odoo Community](https://github.com/odoo/odoo) 20.0 (September 2026) | LGPL-3.0 | 2 containers (Odoo, Postgres) | `auth_oauth` (OAuth2, not a full OIDC code flow), LDAP; OIDC through a third-party module | Portal and many payment provider addons in Community | A full ERP; the polished invoicing experience and many apps are Enterprise only | Considered: same reason as Dolibarr |

## Why the pick

1. **It is the only contender that does the whole job today in a stable release**: client portal, quotes to invoices, recurring with auto-bill, reminders, and about 25 payment gateways with webhooks, all in the self-hosted code. InvoiceShelf has the portal but its payments are an add-on tied to the 2.x line while its SSO is in the 3.x alpha; Dolibarr has everything but as an ERP.
2. **The license restriction does not touch this use.** Elastic License 2.0 forbids offering the software to third parties as a hosted or managed service and circumventing the license key. An estate that bills its own clients does neither. We say so in the role README, and we do not build anything that strips the branding.
3. **Native OIDC.** Since 5.13.38 Invoice Ninja signs staff in through any OIDC provider (Authentik here), not as a paid feature, while the portal, payment and webhook paths stay public on their own router.
4. **Swarm fit and upstream health.** An official, multi-arch image with the queue workers, the scheduler and Chrome for PDFs already inside, MariaDB and Redis as plain dependencies, and a release every week or two.

## When we would switch

To **InvoiceShelf**, when its 3.x line is stable with OIDC and the rebuilt billing (payments) module, if any of these happens:

- Invoice Ninja moves features behind a license key for self-hosters, or tightens the Elastic License terms in a way that touches an estate billing its own clients.
- Release cadence drops sharply or the project changes hands.
- An estate needs to offer invoicing to other businesses (an MSP use), which the Elastic License forbids without a reseller agreement. An OSI-licensed pick would then be required, and Dolibarr is the one that does it today.

## How it was tested

The screenshots come from a plain `docker compose` run (not swarm) on `127.0.0.1` with the same pinned images (`invoiceninja/invoiceninja-debian:5.14.1@sha256:e1b6...`, `nginx:1.30.8-alpine`, `mariadb:12.3.3`, `redis:8.10.3-alpine`) and the env files and nginx site that the role's render gate produced, with `APP_URL` set to the local address. Steps: first start (migrations, seed, first admin from the vault values), a fake company "Example Services LLC", two fake clients, two invoices, the PDF rendered by the bundled Chrome, the client portal opened from the invitation link, a real `skinvoice-backup once` (database dump plus storage archive), and the dump restored into a scratch database. The stack and its volumes were removed afterwards. Finding from that run: on a cold start the app's `migrate` can run before MariaDB accepts connections and the container exits; the swarm restart policy retries it, and the image's first-run check makes the retry safe.

## Screenshots

![Invoice Ninja dashboard](./img/skinvoice/invoiceninja-dashboard.webp)

*Invoice Ninja dashboard. Our local test instance, `invoiceninja/invoiceninja-debian:5.14.1`, fake company and clients.*

![Invoice Ninja invoice PDF preview](./img/skinvoice/invoiceninja-invoice-pdf.webp)

*Invoice PDF, rendered by the image's Chrome. Our local test instance, `invoiceninja/invoiceninja-debian:5.14.1`, sample data. The logo under the terms is the branding the white-label license removes.*

![Invoice Ninja client portal](./img/skinvoice/invoiceninja-client-portal.webp)

*Client portal, opened from the invoice's invitation link (no client account). Our local test instance, `invoiceninja/invoiceninja-debian:5.14.1`, sample data.*

![InvoiceShelf dashboard](./img/skinvoice/invoiceshelf-demo-dashboard.webp)

*InvoiceShelf (runner-up), public demo at <https://demo.invoiceshelf.com>, captured 2026-12-03 (it runs 3.0.0-alpha.17).*

## Sources

Checked 2026-12-03.

- Invoice Ninja: [repository](https://github.com/invoiceninja/invoiceninja), [LICENSE](https://github.com/invoiceninja/invoiceninja/blob/v5-stable/LICENSE) (Elastic License 2.0), [README](https://github.com/invoiceninja/invoiceninja/blob/v5-stable/README.md) ("All Pro and Enterprise features ... included", "$40 per year white-label license"), [releases](https://github.com/invoiceninja/invoiceninja/releases), [white-label docs](https://github.com/invoiceninja/invoiceninja.github.io/blob/HEAD/docs/self-host/self-host-white-labeling.md), [self-hosting terms](https://github.com/invoiceninja/invoiceninja.github.io/blob/HEAD/docs/legal/self-hosting-terms.md) (no reselling without a reseller agreement), [Docker files, `debian` branch](https://github.com/invoiceninja/dockerfiles/tree/debian), [Docker Hub `invoiceninja/invoiceninja-debian`](https://hub.docker.com/r/invoiceninja/invoiceninja-debian). OIDC settings read from `config/services.php` and the login controller in the 5.14.1 image.
- Elastic License 2.0 text: <https://www.elastic.co/licensing/elastic-license>.
- InvoiceShelf: [repository](https://github.com/InvoiceShelf/InvoiceShelf), [releases](https://github.com/InvoiceShelf/InvoiceShelf/releases), [Docker](https://github.com/InvoiceShelf/docker), [demo](https://demo.invoiceshelf.com).
- Dolibarr: [repository](https://github.com/Dolibarr/dolibarr), [Docker](https://github.com/Dolibarr/dolibarr-docker), [demo](https://demo.dolibarr.org/public/demo/index.php).
- Akaunting: [repository](https://github.com/akaunting/akaunting) (LICENSE.txt, Business Source License 1.1), [Docker](https://github.com/akaunting/docker).
- Kimai: [repository](https://github.com/kimai/kimai), [demo](https://demo.kimai.org).
- SolidInvoice: [repository](https://github.com/SolidInvoice/SolidInvoice).
- InvoicePlane: [repository](https://github.com/InvoicePlane/InvoicePlane), [demo](https://demo.invoiceplane.com).
- Crater: [repository](https://github.com/crater-invoice-inc/crater) (last commit 2023-02-19, last release 6.0.6 on 2022-03-06).
- Odoo: [repository](https://github.com/odoo/odoo), [Odoo 20 release notes](https://www.odoo.com/odoo-20-release-notes).
