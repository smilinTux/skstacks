# skboard: task board and to-do lists

| | |
|---|---|
| **Status** | `built` |
| **Pick** | Vikunja `2.8.0` (AGPL-3.0; optional "Pro" features behind a license key) |
| **Runner-up** | Nextcloud Deck (inside [skhub](./skhub.md)) |
| **Role** | [`v1/ansible/optional/skboard`](../../v1/ansible/optional/skboard/README.md) |
| **Last reviewed** | 2026-12-03 |

## What this slot is for

Shared to-do lists and boards for a household or a small team: projects with
list, Kanban, Gantt and table views, due dates, labels, reminders and
assignees, on the web and through an API that agents and apps use. It
replaces Trello, Todoist and Asana for people who want their task data at
home.

## What we required

- **Several views of one list**: list, Kanban and calendar or Gantt, so the
  same tasks suit both the person who likes boards and the one who likes
  lists.
- **Open API and CalDAV**, so phones, scripts and agents can read and write
  tasks.
- **SSO**: native OIDC or forward auth against sksso.
- **License**: OSI open source.
- **Footprint**: one container, SQLite acceptable for a household.
- **Upstream health**: active, security fixes shipped quickly.

## Contenders

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| Vikunja | AGPL-3.0 (Pro features in the same repo, gated by a key) | One Go container with SQLite (or Postgres/MySQL); light | OIDC and LDAP, free | List, Kanban, Gantt and table views; CalDAV; REST API (v2 API since 2.4); reminders; Todoist, Trello and Planka importers | One main developer; 2.x shipped many security fixes in a row (four CVEs in 2.0.0, eighteen fixes in 2.6.0); admin panel, time tracking and audit logs went into the paid Pro set in 2.4 | **Pick** |
| Nextcloud Deck | AGPL-3.0 | None extra if Nextcloud runs already | Whatever Nextcloud uses | Boards inside the files and calendar suite we already run; cards link to files and Talk | Kanban only (no list or Gantt views), tied to Nextcloud's upgrade cycle and performance | Runner-up |
| Planka | PLANKA Community License (not OSI) since v2 (2025-05); commercial license for some uses | Node.js plus Postgres | OIDC | Polished Trello-like boards, real-time updates | Relicensed away from open source in 2025; Kanban only | Rejected: license |
| Wekan | MIT | Meteor app plus MongoDB; heavy | OIDC, LDAP, CAS | Feature-rich Kanban, very frequent releases (v13.43, 2026-12-03) | MongoDB and Meteor are heavy for a board; one main maintainer; dated UI | Considered |
| Focalboard (standalone) | AGPL-3.0 / MIT-compiled mix | Go plus a DB | Built-in users | Notion-like boards from Mattermost | The standalone repository says it is not maintained; last release v8.0.0 in 2024-06 | Rejected: abandoned |

## Why the pick

1. **More than a Kanban board.** The same project as a list, board, Gantt or
   table fits more people than a Trello clone.
2. **API and CalDAV** let phones and agents use it without scraping.
3. **Small.** One container and a SQLite file; the backup is one directory.
4. **SSO is free.** OIDC and LDAP stayed in the open source feature set when
   Pro arrived.

Honest weaknesses: a single main developer, a recent run of security fixes
(which is also a sign of active care, but means upgrades must be prompt), and
the new Pro split shows the business model can move features behind a key.
The role relies on the domain-wide forward-auth catch-all and does not yet
wire Vikunja's own OIDC; and Vikunja 2.8.0 logs that `service.jwtsecret`, the
variable the role sets, is deprecated in favour of `service.secret`.

## When we would switch

Nextcloud Deck, if Vikunja moves core task features (views, API, CalDAV, SSO)
behind Pro, relicenses, or development stops. Deck costs nothing extra on an
estate that runs skhub; it only loses the list and Gantt views.

## Screenshots

![Vikunja Kanban view of a sample project](img/skboard/vikunja-kanban.webp)

Our local test instance, `vikunja/vikunja:2.8.0` with SQLite, sample data.

## Sources

- Vikunja: <https://github.com/go-vikunja/vikunja> (v2.8.0, 2026-11-05), license <https://github.com/go-vikunja/vikunja/blob/main/LICENSE>, Pro announcement <https://vikunja.io/changelog/vikunja-2.4.0-pro-and-a-new-api>, 2.0.0 security fixes <https://vikunja.io/changelog/vikunja-v2.0.0-was-released>, 2.6.0 <https://vikunja.io/changelog/vikunja-2.6.0-was-released/>, OIDC <https://vikunja.io/docs/openid/>
- Nextcloud Deck: <https://github.com/nextcloud/deck> (v1.19.3, 2026-11-30), <https://apps.nextcloud.com/apps/deck>
- Planka: <https://github.com/plankanban/planka> (v2.3.1, 2026-11-05), license <https://github.com/plankanban/planka/blob/master/LICENSE.md>
- Wekan: <https://github.com/wekan/wekan> (v13.43, 2026-12-03)
- Focalboard: <https://github.com/mattermost-community/focalboard> (v8.0.0, 2024-06-13; README marks it unmaintained)
