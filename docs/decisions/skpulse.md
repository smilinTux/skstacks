# skpulse: uptime monitoring, heartbeats and public status pages

| | |
|---|---|
| **Status** | `built` |
| **Pick** | Uptime Kuma `2.5.12` (MIT) |
| **Runner-up** | Gatus |
| **Role** | [`v1/ansible/optional/skpulse`](../../v1/ansible/optional/skpulse/README.md) |
| **Last reviewed** | 2026-12-03 |

## What this slot is for

An outside-in view of whether services answer: HTTP, TCP, DNS, ping and
keyword probes, push heartbeats from cron jobs and backups, a public status
page for users, and badges to embed elsewhere. Operators use the dashboard;
family, staff or clients read the status page. It replaces hosted uptime
SaaS (UptimeRobot, Better Stack, Statuspage). It is deliberately separate
from [skmon](./skmon.md), which answers "why" from metrics and logs.

## What we required

- **Clients**: a usable web UI to add a probe in seconds, plus public status
  pages and badges that work without any login.
- **Push monitors**: cron jobs and backups report in, so silence alerts.
- **SSO**: the dashboard behind Authentik; status pages, push and badges
  must stay public (the role splits them onto separate routers).
- **Swarm fit and footprint**: one container, one data directory.
- **License**: OSI open source.
- **Upstream health**: active releases, a large user base.

## Contenders

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| Uptime Kuma | MIT | 1 container, SQLite (MariaDB optional) | none native; 2FA; forward auth works | Fastest UI to set up, 90+ notification types, push monitors, status pages, badges, 95k stars | No OIDC or multi-user (issue #1050 still open); config lives in a database, not in git; no NFS for its SQLite | **Pick** |
| Gatus | Apache-2.0 | 1 binary, memory, SQLite or Postgres | native OIDC | Config as code (YAML in git), conditions on status, body and latency, native OIDC | No UI for adding checks; no push heartbeats in the Kuma sense (external endpoints exist but are less central) | Runner-up |
| Healthchecks | BSD-3-Clause | Django app, Postgres or MySQL, separate `sendalerts` process | `REMOTE_USER_HEADER` only | Best in class for cron and heartbeat monitoring (schedules, grace periods) | Does not probe anything itself: covers push only | Considered: complements, does not replace |
| Statping-ng | GPL-3.0 | 1 container | none | Status pages with nice graphs | Last release v0.93.0 on 2025-06-04, no commits since: dormant | Rejected: stale upstream |

## Why the pick

1. **Speed of use.** Operators add a probe from the UI in seconds and see the
   result at once; for a self-hosted estate that is what keeps monitors
   current. Gatus needs an edit and a redeploy for each check.
2. **One app for probes, push heartbeats, status pages and badges.**
   Healthchecks covers only push; Gatus covers probes and pages.
3. **Footprint and Swarm fit.** One container and one bind-mounted data
   directory, no database service.
4. **SSO gap closed at the edge.** Kuma has no OIDC, so the role puts
   Authentik forward auth on the dashboard router and turns Kuma's own login
   off only when that is in place; public paths go through a second router
   that never carries SSO.

Weaknesses we accept: one shared admin account (no per-user roles), state
in SQLite that is backed up as a file rather than kept in git, and a
database write (`disableAuth`) the play has to make directly because Kuma
has no setting for it.

## When we would switch

To **Gatus** if monitors should be reviewed as code (one YAML per instance in
the private instance repo), if per-user access with OIDC becomes a
requirement, or if Uptime Kuma's upstream stalls. Add **Healthchecks** beside
the pick if cron monitoring outgrows Kuma's push monitors (schedules with
grace periods, per-job history).

Our pin (`2.5.12`) is one patch behind upstream `2.5.13` (2026-12-01).

## Screenshots

![Uptime Kuma dashboard with four sample HTTP monitors, one failing](./img/skpulse/dashboard.webp)

Our local test instance, `louislam/uptime-kuma:2.5.12`, sample monitors
against `example.com`-style placeholders, captured 2026-12-03.

![Public status page built from the same monitors](./img/skpulse/status-page.webp)

The public status page of the same local test instance (the path the role
keeps outside SSO), captured 2026-12-03.

## Sources

- Uptime Kuma repo and license: https://github.com/louislam/uptime-kuma
- Uptime Kuma releases (2.5.13, 2026-12-01): https://github.com/louislam/uptime-kuma/releases
- Uptime Kuma SSO request, still open: https://github.com/louislam/uptime-kuma/issues/1050
- Gatus (license, OIDC, storage): https://github.com/TwiN/gatus
- Gatus releases (v5.38.0, 2026-10-28): https://github.com/TwiN/gatus/releases
- Healthchecks self-hosting: https://healthchecks.io/docs/self_hosted/ and https://healthchecks.io/docs/self_hosted_configuration/
- Healthchecks releases (v5.0.3, 2026-10-27): https://github.com/healthchecks/healthchecks/releases
- Statping-ng (last release v0.93.0, 2025-06-04): https://github.com/statping-ng/statping-ng
