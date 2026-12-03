# skpass: password manager for a family or a small team

| | |
|---|---|
| **Status** | `built` |
| **Pick** | Vaultwarden `1.37.5` (AGPL-3.0-only) |
| **Runner-up** | Bitwarden self-hosted, lite deployment |
| **Role** | [`v1/ansible/optional/skpass`](../../v1/ansible/optional/skpass/README.md) |
| **Last reviewed** | 2026-12-03 |

## What this slot is for

A shared, self-hosted password manager: every person in a household or a
small team keeps their own encrypted vault, shares selected logins through
organizations and collections, and fills them from browser extensions,
desktop and mobile apps. It replaces a hosted password manager subscription
(or passwords in a spreadsheet). Its users are people, not services: secrets
that services read at deploy time stay in ansible-vault.

## What we required

1. **Clients people already trust**: polished browser, desktop and mobile
   apps with autofill, passkeys and offline access. A password manager no one
   in the family will install has failed.
2. **End-to-end encryption**: the server stores ciphertext only; a server
   compromise must not reveal vault contents.
3. **License**: OSI open source, and the features a small estate needs
   (organizations, sharing, 2FA, SSO) not behind a paywall.
4. **Swarm fit and footprint**: few containers, little RAM, simple state.
5. **SSO**: native OIDC against Authentik is a plus; the client API must stay
   reachable without forward auth either way.
6. **Backup and portability**: a consistent backup while running, and export
   to a standard format.
7. **Upstream health**: active releases and prompt security fixes.

## Contenders

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| [Vaultwarden](https://github.com/dani-garcia/vaultwarden) 1.37.5 (2026-11-01) | AGPL-3.0 | 1 container, SQLite; about 15 MiB RAM idle on our test instance | Native OIDC since 1.35.0, free | Works with every official Bitwarden app; organizations, Send, emergency access, 2FA and passkeys free; one Rust binary plus the web vault; about 72k GitHub stars | Unofficial reimplementation: not audited like Bitwarden, and a new client feature can lag; one maintainer team | **Pick** |
| [Bitwarden](https://github.com/bitwarden/server) self-hosted, lite (server v2026.11.1, 2026-11-24) | AGPL-3.0 core, Bitwarden License for `bitwarden_license/` | lite: 1 container, 200 MB RAM minimum, SQLite, Postgres, MySQL/MariaDB or SQL Server; standard: about 10 containers, 2 GB RAM minimum (4 GB recommended), MS SQL | Enterprise plan only | The official server, audited, same clients; lite left beta in December 2025 | Lite is documented as "intended for personal use and home-labs, not for use in business contexts"; needs an installation id and key from bitwarden.com; organizations beyond the free two-person tier and SSO need a paid license | Runner-up |
| [Passbolt](https://github.com/passbolt/passbolt_api) CE 5.18.0 (2026-11-12) | AGPL-3.0 | 2 containers (PHP app, MariaDB) | Pro only (Microsoft, Google, OpenID, AD FS); Pro is $4.9 per user per month, 10 users minimum | Team sharing built on OpenPGP, good audit trail, about 6.3k stars | Browser-extension first, mobile apps less mature; SSO needs Pro; MariaDB to run and back up | Rejected: SSO paywalled, heavier |
| [Psono](https://gitlab.com/psono/psono-server) CE 7.5.14 (2026-12-02) | Apache-2.0 | combo image (server, web client, admin) plus PostgreSQL | LDAP, SAML and OIDC listed as Enterprise Edition features | Permissive license, client-side encryption, file sharing | Small community (about 106 GitLab stars), Enterprise Edition gates SSO and audit logging, needs Postgres | Rejected: small upstream, SSO paywalled |
| [KeePassXC](https://github.com/keepassxreboot/keepassxc) 2.8.0 (2026-10-21) with file sync | GPL-2.0 or GPL-3.0 | No server; a `.kdbx` file synced by Syncthing or Nextcloud | None | No server to attack; offline; strong single-user tool; about 30k stars | No multi-user model: sharing is a shared file or KeeShare; concurrent edits on a synced file conflict; mobile apps are third party | Rejected for this slot (no server, no per-user sharing) |

**An offline KeePass-style vault is a different tool, and can stay.** An
operator who keeps their own offline password database (for break-glass
credentials, ansible-vault passwords, the skpass admin password itself) should
keep it. skpass is the shared, synced, everyday manager for people; it should
not hold the credentials needed to recover skpass. The two coexist, and
neither replaces the other.

## Why the pick

1. **The official Bitwarden clients** (criterion 1): Vaultwarden speaks the
   Bitwarden API, so the browser extensions, desktop, mobile apps and CLI work
   unchanged. Passbolt, Psono and KeePassXC each have a weaker client story for
   non-technical family members.
2. **Everything a small estate needs is free** (criterion 3): organizations,
   collections, emergency access, Send, TOTP, passkeys, and since 1.35.0 native
   OIDC. With Bitwarden lite, the same features need a paid organization or
   Enterprise plan, and lite is not meant for business use.
3. **Smallest footprint** (criterion 4): one container and one SQLite file,
   about 15 MiB RAM idle. The role stays one service plus a backup sidecar.
4. **Consistent backup built in** (criterion 6): `vaultwarden backup` makes a
   `VACUUM INTO` copy on a read-only connection while the server runs; the
   role archives it with attachments, Sends and the signing key. Export to
   Bitwarden JSON or CSV works from any client.
5. **Active upstream** (criterion 7): regular releases with security
   advisories handled publicly through GitHub, a large user base.

**SQLite, not Postgres.** One family or a small team is far below SQLite's
limits; it is upstream's default and the only engine its `backup` command
supports. Postgres would add a stateful service and a dump job for no gain.

**SSO decision.** Native OIDC against Authentik is wired but **off by
default**. It replaces only the email and password step; the master password
still decrypts the vault on the client, so SSO adds convenience and central
account control, not vault security. The Bitwarden client paths (`/api/`,
`/identity/`, `/notifications/` and the rest) never carry forward auth: the
apps cannot follow an Authentik redirect. The web vault and `/admin` may sit
behind `SSO_MIDDLEWARE` (default none) as a second gate.

## When we would switch

To **Bitwarden self-hosted lite** if Vaultwarden fell behind the clients for
long (a client release that cannot log in to Vaultwarden for weeks), if its
upstream stalled, or if a consumer needed a vendor-audited server and accepted
Bitwarden's license terms. The data moves by export and import (Bitwarden
JSON, encrypted or not); attachments move by hand.

## Screenshots

Our local test instance, `vaultwarden/server:1.37.5`, run on `127.0.0.1` with
a throwaway account and fake sample entries, captured 2026-12-03.

| | |
|---|---|
| ![Login page](./img/skpass/login.webp) | ![Vault list with sample entries](./img/skpass/vault-list.webp) |
| Login (web vault 2026.10.1) | Vault list, fake entries |
| ![An item](./img/skpass/item.webp) | ![Admin page, users](./img/skpass/admin-users.webp) |
| A login item with TOTP | `/admin`, Users |

No competitor screenshots: none of the contenders offers a public demo of the
self-hosted server that could be captured without creating an account there.

## Sources

Checked 2026-12-03.

- Vaultwarden: [repository](https://github.com/dani-garcia/vaultwarden),
  [LICENSE.txt](https://github.com/dani-garcia/vaultwarden/blob/main/LICENSE.txt),
  [release 1.37.5](https://github.com/dani-garcia/vaultwarden/releases/tag/1.37.5),
  [`.env.template` at 1.37.5](https://github.com/dani-garcia/vaultwarden/blob/1.37.5/.env.template),
  wiki: [Enabling SSO support using OpenID Connect](https://github.com/dani-garcia/vaultwarden/wiki/Enabling-SSO-support-using-OpenId-Connect),
  [Enabling admin page, secure the ADMIN_TOKEN](https://github.com/dani-garcia/vaultwarden/wiki/Enabling-admin-page#secure-the-admin_token),
  [Backing up your vault](https://github.com/dani-garcia/vaultwarden/wiki/Backing-up-your-vault),
  [Mobile push](https://github.com/dani-garcia/vaultwarden/wiki/Enabling-Mobile-Client-push-notification).
  Image digest from Docker Hub `vaultwarden/server:1.37.5`.
- Bitwarden: [server repository](https://github.com/bitwarden/server) and
  [LICENSE_FAQ.md](https://github.com/bitwarden/server/blob/main/LICENSE_FAQ.md),
  [Linux standard deployment, system requirements](https://bitwarden.com/help/install-on-premise-linux/),
  [Install and deploy lite](https://bitwarden.com/help/install-and-deploy-lite/),
  [About SSO](https://bitwarden.com/help/about-sso/),
  [installation id and key](https://bitwarden.com/host).
- Passbolt: [API repository](https://github.com/passbolt/passbolt_api),
  [CE docker compose](https://github.com/passbolt/passbolt_docker/blob/master/docker-compose/docker-compose-ce.yaml),
  [pricing](https://www.passbolt.com/pricing).
- Psono: [server repository](https://gitlab.com/psono/psono-server) (license
  from the GitLab API),
  [supported features by edition](https://doc.psono.com/admin/overview/supported-features.html),
  [CE install](https://doc.psono.com/admin/installation/install-psono-ce.html).
- KeePassXC: [repository](https://github.com/keepassxreboot/keepassxc),
  [project site](https://keepassxc.org/).
