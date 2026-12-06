# <service>: <one-line capability>

| | |
|---|---|
| **Status** | `built` · `chosen, role pending` · `evaluated, not built` · `retired` |
| **Pick** | <Project> `<pinned version>` (<license, SPDX id>) |
| **Runner-up** | <Project> |
| **Role** | [`v1/ansible/<tier>/<service>`](../../v1/ansible/<tier>/<service>/README.md) (or "none yet") |
| **Last reviewed** | YYYY-MM-DD |

## What this slot is for

One short paragraph: the job this slot does in a self-hosted estate, who uses it
(operators, family, staff, clients, other services), and what it replaces
(a SaaS, a manual process, nothing).

## What we required

The criteria every contender was judged on, in priority order. Keep the ones that
matter for this slot and say why when it is not obvious:

- **License**: OSI open source preferred; source-available or open core is
  called out with what sits behind the paywall.
- **SSO**: native OIDC, or works behind Authentik forward auth; which paths
  must stay public (mobile apps, APIs, trackers, client portals).
- **Swarm fit**: container count, state (DB, files), whether it needs host
  networking, devices or privileged mode.
- **Footprint**: RAM and CPU at idle for a small estate.
- **Upstream health**: release cadence, last release, maintainers, bus factor,
  license changes in its history.
- **Backup and portability**: how its data is backed up, restored and
  exported.
- **Clients**: browser, mobile and desktop apps, open APIs.

## Contenders

2 to 5 real alternatives, closest first. Verdict is one of **Pick**,
**Runner-up**, **Considered**, **Rejected**.

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| A | | | | | | **Pick** |
| B | | | | | | Runner-up |
| C | | | | | | Rejected: <reason> |

## Why the pick

Numbered reasons, most important first. Tie each one to a criterion above.

## When we would switch

The runner-up, and the concrete triggers that would make us revisit (a
license change, an abandoned upstream, a feature a consumer needs, a
footprint limit).

## Screenshots

Captioned images under `img/<service>/` (WebP, at most 1280 px wide, a
few hundred KB at most). Every caption says where the image came from:

- "Our local test instance, `<image@version>`, sample data" for the pick, or
- "Public demo at <url>, captured YYYY-MM-DD" for a contender.

Never screenshot a production instance: no real hostnames, users or data.
Leave this section out when no screenshot adds anything (a database, a CLI).

## Sources

Links checked on the review date: project home, repo, license file, release
page, and any benchmark or issue cited above.
