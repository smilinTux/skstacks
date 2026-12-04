# skhub: files, calendar, contacts, chat and office

| | |
|---|---|
| **Status** | `built` |
| **Pick** | Nextcloud Server `35.0.2` (AGPL-3.0) |
| **Runner-up** | OpenCloud (the 2025 fork of ownCloud Infinite Scale) |
| **Role** | [`v1/ansible/optional/skhub`](../../v1/ansible/optional/skhub/README.md) |
| **Last reviewed** | 2026-12-03 |

## What this slot is for

The estate's own cloud: synced files on every laptop and phone, shared
folders and public links, calendars and contacts over CalDAV and CardDAV,
tasks, chat and video calls (Talk), and in-browser office editing
(Collabora). Families, staff and clients use it daily, and agents work on it
through WebDAV and its APIs. It replaces Google Workspace or Microsoft 365
(Drive, Calendar, Contacts, Docs, Meet) and Dropbox.

## What we required

- **Breadth in one login**: files, calendar, contacts, tasks, chat, office.
  Each extra product is another account, backup and upgrade.
- **Open protocols and clients**: WebDAV, CalDAV, CardDAV; desktop sync for
  Windows, macOS and Linux; iOS and Android apps.
- **SSO**: OIDC against sksso without breaking app passwords for sync clients
  (forward auth would break every client).
- **License**: OSI open source for everything we run.
- **Swarm fit**: upstream images, files on shared storage or S3, a SQL DB.
- **Backup and portability**: plain files on disk plus a DB dump; easy exit.

## Contenders

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| Nextcloud | AGPL-3.0 | Heavy: PHP app, MariaDB, Redis, cron, notify_push, plus optional Collabora, Talk HPB, ClamAV, imaginary | `user_oidc`, SAML, LDAP; app passwords for clients | The only open source suite covering files, groupware, chat and office together; huge app ecosystem; clients on every platform; files stay plain on disk | PHP performance needs tuning (Redis, notify_push, preview workers); upgrades go one major at a time and are one-way; app quality varies; enterprise support is a subscription | **Pick** |
| OpenCloud | Apache-2.0 | One Go service, no SQL DB; light | OIDC (built around an IdP) | Fast, modern, spaces model, scales well; fork led by former ownCloud developers (repo since 2025-01); v9.2.0 2026-11-17 | Files first: groupware and office need separate products; smaller app ecosystem; young as an independent project | Runner-up |
| ownCloud Infinite Scale (oCIS) | Apache-2.0 | One Go service, no SQL DB | OIDC | Same architecture as OpenCloud; used at very large scale; quarterly releases (v8.2.4, 2026-11-26) | Owned by Kiteworks since 2023, a commercial secure-file vendor; much of the original team left to found OpenCloud | Considered |
| Seafile | AGPL-3.0 (Community Edition); Pro edition proprietary | C server plus Python web app, MySQL | OIDC, SAML, LDAP (some in Pro) | Fastest sync engine (block-level dedup), very reliable clients | Files in its own block store, not plain files on disk; Community Edition 13 is Docker-only; groupware absent; key features in Pro | Considered |
| Pydio Cells | AGPL-3.0 (Enterprise edition paid) | Go microservices plus MySQL | OIDC built in | Fast, good sharing and workspaces; v5.1.1 (2026-11-02) | Files only; smaller community; several governance features in Enterprise | Considered |
| Google Workspace / Microsoft 365 | Commercial SaaS | None to host | Vendor IdP | Best office editing and collaboration polish | Data and identity held by the vendor; per-seat pricing | Rejected: the thing this slot replaces |

## Why the pick

1. **One product for the whole office.** Files, calendar, contacts, tasks,
   Talk and Collabora behind one login; the alternatives each cover files and
   leave groupware to three more services.
2. **Open protocols and plain files.** CalDAV, CardDAV and WebDAV clients
   work with no vendor app, and the data directory is ordinary files plus a DB
   dump, so leaving is possible.
3. **AGPL with no feature paywall** for what we use.
4. **Agents can work on it**: WebDAV, OCS and live editing make it a shared
   workspace for people and automation.

Honest weaknesses: it is the heaviest stack in the catalog and the one most
likely to need tuning; the role does not yet configure OIDC (it is a manual
`occ` step, see the role README); and the service catalog row still lists
Nextcloud 31 while the template default is 35.0.2 (upstream is at 35.0.3).

## When we would switch

OpenCloud, for an estate that only needs files and sharing and is outgrowing
Nextcloud's PHP footprint, or if Nextcloud moved core features behind its
enterprise subscription. Seafile, for a files-only estate where sync speed of
large trees matters most.

## Screenshots

![Nextcloud Files with sample files](img/skhub/nextcloud-files.webp)

Our local test instance, `nextcloud:35.0.2`, sample data (the default skeleton files of a fresh account).

## Sources

- Nextcloud: <https://github.com/nextcloud/server> (v35.0.3, 2026-11-12), license <https://github.com/nextcloud/server/blob/master/COPYING>
- OpenCloud: <https://github.com/opencloud-eu/opencloud> (v9.2.0, 2026-11-17), <https://opencloud.eu/>
- ownCloud Infinite Scale: <https://github.com/owncloud/ocis> (v8.2.4, 2026-11-26), Kiteworks OSPO announcement <https://www.kiteworks.com/kiteworks-news/ospo-launch-governance-dco-ai-policy/>, fork history <https://owncloud.com/blogs/what-happens-when-you-fork-twice-get-acquired-and-keep-shipping-anyway/>
- Seafile: <https://github.com/haiwen/seafile-server>, license <https://github.com/haiwen/seafile-server/blob/master/LICENSE.txt>, 13.0 announcement <https://forum.seafile.com/t/seafile-13-0-is-ready/24876>
- Pydio Cells: <https://github.com/pydio/cells> (v5.1.1, 2026-11-02)
