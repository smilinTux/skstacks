# skinsight: business intelligence dashboards over your own databases

| | |
|---|---|
| **Status** | `evaluated, not built` |
| **Pick** | Metabase Open Source `v0.65.7` (AGPL-3.0; the `enterprise/` tree is under a commercial licence and not used) |
| **Runner-up** | Apache Superset |
| **Role** | none yet |
| **Last reviewed** | 2026-12-03 |

## What this slot is for

Sales, operations and finance dashboards for a small service business, built
on the databases it already has (the invoicing app, the CRM, a booking
system, a shop). The likely users are owners and office staff who are not
SQL writers: they want to click "orders by month by region", get a chart and
a weekly email, and share a dashboard with a client. It replaces exporting
CSVs into spreadsheets, or a per-seat SaaS BI tool.

## What we required

- **Non-SQL users first**: a point-and-click query builder, automatic
  dashboards, saved questions, alerts and subscriptions by email.
- **SQL too**: a native editor for the person who does write SQL.
- **License**: OSI open source, with what sits behind the paywall named.
- **SSO**: OIDC with Authentik, or a clean forward-auth story.
- **Swarm fit and footprint**: few containers, Postgres for app state.
- **Sharing**: public links and embeds for clients, without giving them an
  account.

## Contenders

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| Metabase OSS | AGPL-3.0 (OSS build) | 1 JVM container + Postgres app DB; 1 CPU and 2 GB RAM per 20 concurrent users | Google Sign-In and basic LDAP only; SAML, JWT, OIDC and SCIM are Pro or Enterprise | Best query builder for non-SQL users, X-ray auto dashboards, alerts and subscriptions, public links and static embeds in OSS, active (v0.65.7, 2026-11-29) | No OIDC in OSS; Pro is 575 USD a month for 10 users; static embeds carry a badge; JVM memory | **Pick** |
| Apache Superset | Apache-2.0 | Web, Celery worker and beat, Redis, Postgres; Kubernetes or Helm recommended | Free OIDC via Flask-AppBuilder with role mapping, LDAP, REMOTE_USER | Fully open, rich charts, SQL Lab, strong governance and row-level security, Apache Software Foundation | Harder for non-SQL users; docs call the Compose setup not production-ready; 7.0 still in release candidates (6.1.0 stable, 2026-05-13) | Runner-up |
| Grafana | AGPL-3.0 | 1 container (already in skmon) | Generic OAuth and OIDC free; SAML Enterprise | Already deployed in most estates, free OIDC, SQL data sources, alerting | Built for time series and ops; weak for ad hoc business questions, no query builder for joins, no drill-through | Considered: good enough for a few fixed KPIs |
| Redash | BSD-2-Clause | Server, workers, Redis, Postgres | Google and SAML (free) | Simple SQL-first dashboards, many data sources | SQL-only for users; about two releases a year (v26.9.0, 2026-09-24) after Databricks stepped back | Rejected: SQL-only and slow cadence |
| Lightdash | MIT core; `ee/` commercial | Kubernetes or Helm, Postgres, S3 storage | Google in open source; Okta, Azure, SAML in Enterprise | Semantic layer (dbt or its own YAML), metrics as code | Kubernetes-first self-hosting; needs a modelling layer before users get value | Rejected: wrong fit for small teams on Swarm |

## Why the pick

1. **The users decide it**: Metabase's query builder and X-rays let a
   business owner answer questions without SQL. Superset is stronger for
   analysts but harder for everyone else.
2. **Sharing for clients**: public links and static (guest) embedding are in
   the open source edition, and guest viewers need no account.
3. **Footprint**: one container plus Postgres, simpler than Superset's
   web, worker, beat and Redis.
4. **License**: AGPL-3.0 for the build we would run.

## The SSO gap behind Authentik

Metabase OSS has **no OIDC, SAML or JWT**; those are Pro features. Behind
Authentik that leaves three paths, and the role should offer the first two:

- **Forward auth in front, Metabase login behind** (default): Authentik
  gates the whole host, then users sign in to Metabase again. Two logins, but
  nobody without an Authentik account reaches the login page. `/public/`
  and `/embed/` must bypass forward auth for client links, and `/api/health`
  for health checks.
- **LDAP through an Authentik LDAP outpost**: one set of credentials, typed
  into Metabase (basic LDAP is in OSS; attribute sync is not).
- **Pay for Pro** for real OIDC SSO, group mapping and SCIM. That is the
  honest answer for a business with more than a handful of users.

If OIDC is a hard requirement and budget is zero, choose Superset.

## Ready-to-build sketch

- **Images**: `metabase/metabase:v0.65.7` (pin by digest; the `metabase/metabase-enterprise`
  image is the commercial build), `postgres:17` for the app database.
- **Env**: `MB_DB_TYPE=postgres`, `MB_DB_HOST`, `MB_DB_DBNAME`, `MB_DB_USER`,
  `MB_DB_PASS`, `MB_ENCRYPTION_SECRET_KEY` (encrypts stored data source
  credentials; required, rotate only with Metabase's `rotate-encryption-key` command), `MB_SITE_URL`,
  `JAVA_OPTS=-Xmx1g` or more.
- **Footprint**: about 1.5 to 2 GB RAM for Metabase at small scale, a few
  hundred MB for Postgres; one replica (the app DB is the state).
- **Data**: Postgres bind-mounted under `/var/data/runtime/skinsight-<env>/`,
  a dump sidecar like skgit's. Connect source databases with **read-only**
  users over their own overlay networks.
- **Routers**: `skinsight[-env]` with forward auth; a bypass router for
  `/public/`, `/embed/` and `/api/health`.
- **First run**: the setup wizard creates the first admin; the role should
  fail closed on a missing `DB_PASSWORD` or `ENCRYPTION_SECRET_KEY`.

## When we would switch

- To **Superset** when free OIDC with role mapping is required, or when the
  users are analysts who live in SQL.
- To **Grafana** (skmon) when the need is a handful of fixed KPIs and nobody
  explores.
- Any Metabase move of public links, static embedding or the query builder
  out of the open source edition reopens this record.

## Screenshots

![Metabase X-ray dashboard generated from an orders table](img/skinsight/metabase-local-xray.webp)

*Metabase X-ray: an automatic dashboard from one click on the Orders table.
Our local test instance, `metabase/metabase:v0.65.7`, built-in Sample
Database, captured 2026-12-03.*

![Metabase table view of sample orders](img/skinsight/metabase-local-orders.webp)

*Browsing a table with filter and summarize buttons, no SQL. Our local test
instance, `metabase/metabase:v0.65.7`, built-in Sample Database, captured
2026-12-03.*

## Sources

- Metabase: https://github.com/metabase/metabase/releases (v0.65.7,
  2026-11-29), licence https://github.com/metabase/metabase/blob/master/LICENSE.txt,
  editions and SSO https://www.metabase.com/pricing/, auth docs
  https://www.metabase.com/docs/latest/people-and-groups/start, sizing
  https://www.metabase.com/learn/metabase-basics/administration/administration-and-operation/metabase-in-production,
  app database https://www.metabase.com/docs/latest/installation-and-operation/migrating-from-h2
- Superset: https://github.com/apache/superset/releases,
  https://dist.apache.org/repos/dist/release/superset/, auth
  https://superset.apache.org/admin-docs/configuration/configuring-superset/,
  Compose caveat https://superset.apache.org/admin-docs/installation/docker-compose/
- Grafana auth: https://grafana.com/docs/grafana/latest/setup-grafana/configure-access/configure-authentication/
- Redash: https://github.com/getredash/redash/releases
- Lightdash: https://github.com/lightdash/lightdash/blob/main/LICENSE,
  https://docs.lightdash.com/self-host/self-host-lightdash, https://www.lightdash.com/pricing
