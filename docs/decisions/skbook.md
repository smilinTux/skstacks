# skbook: wiki and documentation

| | |
|---|---|
| **Status** | `built` |
| **Pick** | BookStack, LinuxServer.io image `v26.09-ls285` (BookStack v26.09.x) (MIT) |
| **Runner-up** | Wiki.js |
| **Role** | [`v1/ansible/optional/skbook`](../../v1/ansible/optional/skbook/README.md) |
| **Last reviewed** | 2026-12-03 |

## What this slot is for

The place where an estate writes things down: runbooks, how-tos, onboarding
checklists, household manuals, client documentation. Operators, staff and
family read and edit it in a browser with a WYSIWYG or Markdown editor. It
replaces Confluence, Notion, Google Docs folders and scattered text files.

## What we required

- **Non-technical editors**: a WYSIWYG editor and an obvious structure, so
  people who are not developers actually use it.
- **Permissions** per shelf, book and page, with roles.
- **SSO**: native OIDC (or SAML, LDAP) against sksso, in the open source
  edition.
- **License**: OSI open source.
- **Backup and portability**: a SQL dump plus an uploads folder; export to
  HTML, PDF, Markdown.
- **Footprint**: one app plus a common database.
- **Upstream health**: steady releases, security fixes, a track record.

## Contenders

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| BookStack | MIT | PHP app plus MariaDB; light | OIDC, SAML2, LDAP, all built in | Shelves, books, chapters and pages are easy to grasp; WYSIWYG and Markdown editors; revisions, fine-grained permissions, REST API, exports; very stable with a long release history | One main developer (Dan Brown writes almost all commits); the structure is fixed (no arbitrary nesting); no real-time co-editing | **Pick** |
| Wiki.js | AGPL-3.0 | Node.js plus Postgres | OIDC, SAML, LDAP and many more modules | Flexible page tree, many editors, Git storage sync; 3.x went stable in November 2026 (3.0.1 on 2026-11-01, 3.8.0 on 2026-12-03) after years in beta | 3.x is weeks old and moving fast; 2.5 still gets fixes but is the old line; also essentially one developer | Runner-up |
| Outline | BSL 1.1 (source-available, not OSI) | Node.js, Postgres, Redis, S3 storage | Needs an external auth provider (OIDC, Slack, Google) | Fast, Notion-like, real-time collaboration | Not open source; the license forbids offering it as a document service; heavier stack | Rejected: license |
| DokuWiki | GPL-2.0 | PHP, flat files, no DB | LDAP and OIDC via plugins | No database, trivially backed up; decades of plugins | Wiki markup first; dated editing experience for non-technical users | Considered: for a tech-only team |
| Docmost | AGPL-3.0 core; Enterprise edition key | Node.js, Postgres, Redis | OIDC, SAML and LDAP only in the paid Enterprise edition | Modern editor with real-time collaboration, spaces, diagrams | SSO behind a license key; still pre-1.0 (v0.98.1, 2026-12-02) | Rejected: SSO paywall |

## Why the pick

1. **People actually use it.** The shelf, book and page model and the
   WYSIWYG editor work for family and staff, not only for engineers.
2. **SSO in the free product.** OIDC, SAML and LDAP are built in, so sksso
   works with no paid edition (the role exposes it as `ENABLE_SSO`).
3. **MIT and boring.** A long track record of steady releases and quick
   security fixes; data is a MariaDB dump plus uploads.

Honest weaknesses: the bus factor is one developer; the fixed hierarchy does
not suit every documentation set; there is no live co-editing; and we pin
the LinuxServer.io repackaging, so a fix reaches us only after both upstream
and LinuxServer release.

## When we would switch

Wiki.js once 3.x has settled (a few months of point releases without data
migrations), if BookStack's development stops or the developer steps away
without a successor. Docmost would move up if its SSO came into the open
source edition, since real-time co-editing is the one thing BookStack lacks.

## Screenshots

![BookStack shelf with three books](img/skbook/bookstack-shelf.webp)

![BookStack page with a numbered list, callout and table](img/skbook/bookstack-page.webp)

Our local test instance, `lscr.io/linuxserver/bookstack:v26.09-ls285` with MariaDB, sample data.

## Sources

- BookStack: <https://github.com/BookStackApp/BookStack> (v26.09.3, 2026-11-11), license <https://github.com/BookStackApp/BookStack/blob/development/LICENSE>, auth docs <https://www.bookstackapp.com/docs/admin/oidc-auth/>, LinuxServer image <https://docs.linuxserver.io/images/docker-bookstack/>
- Wiki.js: <https://github.com/requarks/wiki>, releases <https://github.com/requarks/wiki/releases> (3.8.0, 2026-12-03; v2.5.315, 2026-09-21)
- Outline: <https://github.com/outline/outline> (v1.13.0, 2026-11-15), license <https://github.com/outline/outline/blob/main/LICENSE>
- DokuWiki: <https://github.com/dokuwiki/dokuwiki> (release-2026-07-14c)
- Docmost: <https://github.com/docmost/docmost> (v0.98.1, 2026-12-02), editions <https://docmost.com/docs/editions>, OIDC is Enterprise <https://docmost.com/docs/user-guide/authentication/oidc>
