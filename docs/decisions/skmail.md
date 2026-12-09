# skmail: SMTP and IMAP mail server

| | |
|---|---|
| **Status** | `built` |
| **Pick** | docker-mailserver `17.0.0` (MIT) |
| **Runner-up** | Stalwart |
| **Role** | [`v1/ansible/optional/skmail`](../../v1/ansible/optional/skmail/README.md) |
| **Last reviewed** | 2026-12-03 |

## What this slot is for

Receive and send mail for the estate's domains: mailboxes for people,
SMTP submission for services (alerts, password resets, invoices) and IMAP for
any mail client. It replaces a hosted mailbox provider or a transactional
mail relay. Self-hosted mail lives or dies on deliverability (SPF, DKIM, DMARC,
a clean IP, reverse DNS), which no software choice fixes on its own.

## What we required

- **Swarm fit**: few containers, no database to babysit, works with
  host-published ports or behind Traefik TCP with PROXY protocol.
- **Configuration as code**: env vars and files Ansible can render, not a
  web admin that drifts from git.
- **Spam and malware filtering** built in (Rspamd, ClamAV), DKIM signing.
- **License**: OSI open source, nothing behind a paid tier.
- **Footprint**: fits beside other services on a small node.
- **Upstream health** and **backup**: active releases; maildir on disk.

## Contenders

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| docker-mailserver (DMS) | MIT | 1 container (Postfix, Dovecot, Rspamd, ClamAV, Fail2ban), no DB; 512 MB minimum, 2 GB recommended with ClamAV | OAuth2 token auth for clients (XOAUTH2, OAUTHBEARER); no web UI to protect | Smallest moving parts, all config as env and files, mature components, active (17.0.0 on 2026-11-05) | No admin or webmail UI; accounts managed with `setup` CLI; 17.0.0 had breaking changes (Valkey replaces Redis, Xapian dropped) | **Pick** |
| Stalwart | AGPL-3.0 plus proprietary Enterprise license | 1 binary or container, RocksDB default (Postgres optional); about 2 GB | OIDC in the free edition | Modern single binary (SMTP, IMAP, JMAP, CalDAV, CardDAV), web admin, 1.0 since 2026-10-26, weekly releases | Open core: multi-tenancy, AI spam filter, SCIM, live telemetry and more are Enterprise; 1.0 changed the storage layout with no in-place upgrade from 0.16 | Runner-up |
| Mailcow (dockerized) | GPL-3.0 | 18 containers, MySQL, Redis; 6 GiB RAM minimum | Generic OIDC and Keycloak login since 2025-03 (free) | Most complete suite: admin UI, SOGo webmail, quarantine, per-domain admin | Heaviest by far; wants its own host and its own compose tooling, poor Swarm fit | Considered: the best choice for a dedicated mail host |
| Mailu | MIT | About 10 containers; 1 GB (3 GB with ClamAV) | Header auth behind a proxy; no native OIDC | Admin UI and webmail, lighter than Mailcow | Still on the 2024.06 release line, patched but no new major in over two years | Considered |
| Mail-in-a-Box | CC0-1.0 | A whole dedicated Ubuntu 22.04 machine | Not documented | One-command appliance with DNS and webmail | Not a container; takes over the box; bundles an end-of-life Nextcloud | Rejected: not deployable on Swarm |

## Why the pick

1. **Swarm fit**: one container and no database, so the role is a single
   service with a `mail-vip` placement label or, on skfenceha, Traefik TCP
   entrypoints with PROXY protocol v2.
2. **Configuration as code**: every setting is an env var or a rendered file;
   the playbook generates DKIM and prints the DNS records to publish.
3. **License**: MIT with no paid tier. Stalwart's best newer features sit
   behind its Enterprise license.
4. **Proven components**: Postfix, Dovecot and Rspamd are the same daemons
   most mail operators already know how to debug.

Weaknesses we accept: no web admin and no webmail (pair with a webmail app
or a desktop client), account changes through `setup` commands, and major
releases that need their changelog read (17.0.0 renamed the Rspamd Redis
settings to Valkey).

## When we would switch

- To **Stalwart** if a consumer needs JMAP, built-in CalDAV and CardDAV, or a
  web admin for non-operators, and the features we need stay in the AGPL
  edition. Its single binary fits Swarm as well as DMS does.
- To **Mailcow** for an estate that gives mail its own host and wants a
  full admin and webmail suite.
- If DMS releases stall for a year, or its maintainers step back.

## Sources

- docker-mailserver: https://github.com/docker-mailserver/docker-mailserver,
  v17.0.0 https://github.com/docker-mailserver/docker-mailserver/releases/tag/v17.0.0,
  FAQ (RAM) https://github.com/docker-mailserver/docker-mailserver/blob/master/docs/content/faq.md
- Stalwart: https://github.com/stalwartlabs/stalwart, v1.0.0
  https://github.com/stalwartlabs/stalwart/releases/tag/v1.0.0, editions
  https://stalw.art/compare/, requirements https://stalw.art/docs/install/requirements
- Mailcow: https://github.com/mailcow/mailcow-dockerized, prerequisites
  https://docs.mailcow.email/getstarted/prerequisite-system/, OIDC
  https://github.com/mailcow/mailcow-dockerized/releases/tag/2025-03
- Mailu: https://github.com/Mailu/Mailu/releases, requirements
  https://github.com/Mailu/Mailu/blob/master/docs/compose/requirements.rst
- Mail-in-a-Box: https://github.com/mail-in-a-box/mailinabox,
  https://mailinabox.email/guide.html
