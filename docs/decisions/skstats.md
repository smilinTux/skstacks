# skstats: privacy-friendly web analytics

| | |
|---|---|
| **Status** | `built` |
| **Pick** | Umami `3.5.1` (MIT) |
| **Runner-up** | Plausible Community Edition |
| **Role** | [`v1/ansible/optional/skstats`](../../v1/ansible/optional/skstats/README.md) |
| **Last reviewed** | 2026-12-03 |

## What this slot is for

Pageview and event analytics for the public sites an estate runs (a company site, docs,
a blog, a shop front): who came from where, which pages and buttons matter, which devices
and countries, without cookies and without sending visitor data to a third-party vendor.
Operators and site owners read the dashboard; every visitor of every tracked site calls
the tracker script and the collect endpoint. It replaces Google Analytics or a hosted
privacy-analytics subscription.

## What we required

- **Cookies and consent**: no cookies and no persistent identifier by default, so the
  analytics itself does not drive a consent banner (careful wording: see the role README;
  not legal advice).
- **Swarm fit and footprint**: few containers, ordinary state (Postgres preferred, the
  framework already runs and dumps it), no ClickHouse or Kafka for a small estate.
- **License**: OSI open source, no feature paywall in the self-hosted edition for the
  basics.
- **SSO**: the tracker and collect paths must stay public with CORS; the dashboard may
  sit behind Authentik forward auth. Native OIDC is a plus.
- **Upstream health**: steady releases, more than one active maintainer, no license
  churn.
- **Backup and portability**: a database dump restores everything.
- **Migration**: Google Analytics import is a plus, not a requirement.

## Contenders

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| Umami 3.5.1 | MIT | 2 containers: Node app + PostgreSQL 12.14+ (Postgres only since v3.0). No ClickHouse. amd64 and arm64. | None native (issue #3163 open); forward auth on the dashboard works | Cookieless, simple, runs on the Postgres we already operate and dump. 13 stable releases in the last 12 months, 32 active authors, 40.5k stars. Custom events, funnels, retention, replays, error tracking, public share links, a full API. Tracker and collect path renameable at runtime. | No GA import. No OIDC. Visitor hash salt rotates monthly by default (daily is a setting). Seeded `admin` / `umami` login (the role replaces it before publishing). | **Pick** |
| Plausible CE 3.2.2 | AGPL-3.0 (CLA for contributors; MIT until 2020) | 3 containers: Elixir app, Postgres, ClickHouse. CPU needs SSE 4.2 or NEON, 2 GB RAM or more recommended. | None in CE (SSO is cloud-only) | Cookieless with a daily salt and no persistent ID; polished dashboard; GA4 import in CE (with your own Google OAuth client); 28 active authors. | ClickHouse to run and back up; CE is a long-term release twice a year; funnels, ecommerce revenue goals and SSO are cloud-only. | Runner-up |
| Matomo On-Premise 6.0.0 | GPL-3.0 | PHP 8.1+ with MySQL 8 or MariaDB 10.6+, 2 to 3 containers; 2 CPU and 2 GB RAM minimum for up to 100k pageviews a month. | LDAP plugin (free, Matomo 6 ready); SAML is paid and not yet listed for 6; the OIDC plugin was archived on 2026-11-11 | The most complete: GA4 importer (free plugin), tag manager, ecommerce, 108 active authors. | Sets first-party cookies by default (cookieless and CNIL-exemption modes exist but are configuration); heaviest stack; funnels, heatmaps, custom reports and more are paid plugins. | Considered: more than the slot needs, cookies by default |
| GoatCounter 2.7.0 | EUPL-1.2 with a trimmed appendix | One Go binary, SQLite or Postgres. | None (issue #845) | Smallest footprint, cookieless, honest about the law. | One release in the last 12 months, bus factor 1 (one author with 137 of the year's commits), no GA import, few event features. | Rejected: upstream health |
| Rybbit 2.10.0 | AGPL-3.0 | 5 containers: ClickHouse, Postgres, Redis, backend, client; 2 GB RAM or more. | None in self-hosted (OIDC PR open) | Modern UI, fast-moving (13 releases in a year), imports from Umami and Plausible. | Default visitor ID is a hash of IP and user agent without the daily salt (`saltUserIds` off by default), which its own docs say may be personal data; bus factor 1; ClickHouse; several pages cloud-only. | Rejected: privacy default, footprint |
| Swetrix CE 5.5.4 | AGPL-3.0 (CLA) | 5 containers: frontend, API, Redis, ClickHouse, nginx; 2 GB RAM or more. | **Native OIDC in CE** | Cookieless with a daily salt; GA4 import in CE; the only contender with OIDC. | Bus factor 1 (one author with 1,765 of the year's commits), 1.2k stars, ClickHouse. | Considered: watch for OIDC |

## Why the pick

1. **Footprint and Swarm fit.** Umami is one stateless app plus PostgreSQL. Every other
   cookieless contender except GoatCounter needs ClickHouse (Plausible, Rybbit, Swetrix),
   which is another database to size, back up and upgrade. The role reuses the framework's
   proven Postgres 18 shape (major guard, dump sidecar) from skflow and skgit.
2. **Cookieless by default.** No cookies, no localStorage identifier, the IP is only used
   inside a salted hash. Matomo needs configuration to get there; Rybbit's default keeps
   an unsalted IP and user-agent hash.
3. **Upstream health.** MIT since 2020 with no license change and no CLA, 13 stable
   releases in the last year, 32 active authors. GoatCounter, Rybbit and Swetrix each rest
   on one person.
4. **Public paths behave.** The tracker and the collect endpoint answer CORS themselves
   (checked on our test instance) and can be renamed at runtime (`TRACKER_SCRIPT_NAME`,
   `COLLECT_API_ENDPOINT`) to get past ad-block lists, so one public router with no SSO
   is all the edge needs.
5. **License.** MIT, and nothing the slot needs sits behind a paywall in the self-hosted
   build.

## When we would switch

- **To Plausible CE** if an estate must import years of Google Analytics history, or wants
  Plausible's daily-salt model without changing a setting, and accepts ClickHouse.
- **To Swetrix CE** if native OIDC into the analytics app becomes a requirement and its
  maintainer base grows past one person.
- **To Matomo** if a consumer needs ecommerce analytics, a tag manager or GA4 import with
  the cookie model configured deliberately.
- **Any time** Umami changes license, stops releasing for six months, or a Postgres-only
  install stops keeping up with an estate's traffic.

## Screenshots

![Umami overview of a sample site over seven days](./img/skstats/umami-overview.webp)

*Umami overview: visitors, views, top pages and referrers. Our local test instance,
`ghcr.io/umami-software/umami:3.5.1` on `postgres:18.7-alpine`, sample data generated by
loading a local test page with the tracker through Playwright, captured 2026-12-03.*

![Umami realtime view](./img/skstats/umami-realtime.webp)

*Umami realtime view with the activity feed (pageviews, new visitors, custom events). Our
local test instance, `ghcr.io/umami-software/umami:3.5.1`, sample data, captured
2026-12-03.*

![Matomo demo dashboard](./img/skstats/contender-matomo.webp)

*Matomo: public demo at https://demo.matomo.cloud/, captured 2026-12-03. This is Matomo's
hosted demo; the sidebar shows features that are paid plugins on-premise (Funnels, Forms,
Heatmaps, Session Recordings, Custom Reports and others).*

![Plausible public dashboard](./img/skstats/contender-plausible.webp)

*Plausible: Plausible's own public dashboard at https://plausible.io/plausible.io,
captured 2026-12-03. This is Plausible Cloud, not Community Edition.*

## Sources

Checked 2026-12-03.

- Umami: [repo](https://github.com/umami-software/umami),
  [LICENSE (MIT)](https://github.com/umami-software/umami/blob/master/LICENSE),
  [v3.5.1 release](https://github.com/umami-software/umami/releases/tag/v3.5.1),
  [v3.5.0 release (APP_SECRET required, seeded password change prompt)](https://github.com/umami-software/umami/releases/tag/v3.5.0),
  [v3.0.0 release (PostgreSQL only)](https://github.com/umami-software/umami/releases/tag/v3.0.0),
  [install](https://docs.umami.is/docs/install),
  [environment variables](https://docs.umami.is/docs/environment-variables),
  [FAQ (no cookies)](https://docs.umami.is/docs/faq),
  [session hashing](https://github.com/umami-software/umami/blob/master/src/lib/collection-session.ts),
  [Cloud data import (no GA)](https://docs.umami.is/docs/cloud/import-data),
  [OIDC request #3163](https://github.com/umami-software/umami/issues/3163),
  [SSO answer #454](https://github.com/umami-software/umami/issues/454),
  image `ghcr.io/umami-software/umami:3.5.1` index digest
  `sha256:3a7d6bc4a873db874c0674fd38cddb2507d416dc7beccacd19e2d196d02222a0`
  (`docker buildx imagetools inspect`).
- Plausible CE: [repo](https://github.com/plausible/analytics),
  [community-edition](https://github.com/plausible/community-edition),
  [self-hosted vs cloud](https://plausible.io/self-hosted-web-analytics),
  [data policy](https://plausible.io/data-policy),
  [GA4 import in CE](https://github.com/plausible/community-edition/wiki/google-integration),
  [CE announcement, CLA](https://plausible.io/blog/community-edition),
  [v3.2.2 release](https://github.com/plausible/analytics/releases/tag/v3.2.2).
- Matomo: [repo](https://github.com/matomo-org/matomo),
  [requirements](https://matomo.org/faq/on-premise/matomo-requirements/),
  [cookies](https://matomo.org/faq/general/faq_146/),
  [tracking without cookies](https://matomo.org/faq/how-do-i-enforce-tracking-without-cookies/),
  [CNIL exemption](https://matomo.org/faq/how-do-i-configure-matomo-without-tracking-consent-for-french-visitors-cnil-exemption/),
  [premium plugins](https://plugins.matomo.org/premium),
  [GoogleAnalyticsImporter](https://github.com/matomo-org/plugin-GoogleAnalyticsImporter),
  [LoginLdap](https://github.com/matomo-org/plugin-LoginLdap),
  [LoginSaml](https://plugins.matomo.org/LoginSaml),
  [LoginOIDC (archived)](https://github.com/dominik-th/matomo-plugin-LoginOIDC),
  [docker examples](https://github.com/matomo-org/docker/tree/master/.examples).
- GoatCounter: [repo](https://github.com/arp242/goatcounter),
  [LICENSE](https://github.com/arp242/goatcounter/blob/main/LICENSE),
  [sessions](https://www.goatcounter.com/help/sessions),
  [GDPR](https://www.goatcounter.com/gdpr),
  [SSO request #845](https://github.com/arp242/goatcounter/issues/845).
- Rybbit: [repo](https://github.com/rybbit-io/rybbit),
  [self-hosting](https://rybbit.com/docs/self-hosting),
  [user ID hashing](https://github.com/rybbit-io/rybbit/blob/master/server/src/services/userId/userIdService.ts),
  [site settings (saltUserIds)](https://github.com/rybbit-io/rybbit/blob/master/docs/content/docs/(docs)/site-settings.mdx),
  [OIDC PR #719](https://github.com/rybbit-io/rybbit/pull/719).
- Swetrix: [repo](https://github.com/Swetrix/swetrix),
  [self-hosting compose](https://github.com/Swetrix/selfhosting/blob/main/compose.yaml),
  [configuration (OIDC, GA4)](https://swetrix.com/docs/selfhosting/configuring),
  [visitor identification](https://swetrix.com/docs/visitor-identification).
- Release counts and active authors: `gh api repos/<repo>/releases` and the GitHub
  contributor statistics API for 2025-12-03 to 2026-12-03.
