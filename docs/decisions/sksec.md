# sksec: intrusion prevention at the edge

| | |
|---|---|
| **Status** | `built` |
| **Pick** | CrowdSec Security Engine `v1.6.11` (MIT) with the CrowdSec bouncer Traefik plugin `v1.8.2` (Apache-2.0); web UI crowdsec-web-ui `2026.11.12` (AGPL-3.0) |
| **Runner-up** | fail2ban |
| **Role** | [`v1/ansible/core/sksec`](../../v1/ansible/core/sksec/README.md) and [`v1/ansible/optional/sksec-web`](../../v1/ansible/optional/sksec-web/README.md) |
| **Last reviewed** | 2026-12-03 |

## What this slot is for

The Defend step of the security suite: read the edge's access logs, spot
scanners, credential stuffing and exploit probes, and block the source address
at Traefik before it reaches an app. It also pulls a shared blocklist of
addresses other installs have already seen attacking. Operators look at it
through sksec-web when investigating; nobody else sees it except as a 403.
It replaces fail2ban jails on each host and manual IP bans.

## What we required

- **Blocks at Traefik**, so one decision protects every service on every node,
  not one host's firewall.
- **Fails open by default**: an outage of the detector must not take every site
  down (fail closed stays an explicit choice).
- **Swarm fit**: reads logs from the edge containers, one engine per cluster,
  no host agent required.
- **License**: OSI open source for everything we run; paid extras optional.
- **Shared intelligence** is a bonus, not a requirement.
- **Upstream health**: frequent releases, maintained Traefik integration.

## Contenders

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| CrowdSec | MIT (engine); Console and premium blocklists are SaaS | One engine container; bouncer runs inside Traefik as a plugin | Web UI behind Authentik forward auth | Parsers and scenarios from a hub; decisions served by a local API to any bouncer; community blocklist; Traefik plugin in stream mode needs no extra hop; optional AppSec WAF (OWASP CRS through Coraza) | Community blocklist works best when you share signals back; Console nudges toward paid plans; the framework default `v1.6.11` (2025-07-22) is two minor lines behind and predates the 1.7.8 fixes for a LAPI gzip DoS and an AppSec body bypass | **Pick** |
| fail2ban | GPL-2.0 | Tiny Python daemon per host | n/a | Simple, everywhere, decades of jails for SSH and mail | Bans in each host's firewall only; regex per log format; no shared intelligence; awkward with container logs and Swarm's routing mesh, where the client address is often lost before the host firewall | Runner-up |
| Wazuh active response | GPL-2.0 (4.x) | Agent per host plus a heavy manager and indexer | OIDC on the dashboard | Correlates host and log events; scripted responses (firewall drop) | Detection platform first; responses are per host and coarse; far heavier than a blocker needs | Considered: we run Wazuh for CVE detection ([skaegis](./skaegis.md)), not as the edge blocker |
| ModSecurity / Coraza with OWASP CRS | Apache-2.0 | In the proxy | n/a | Real request inspection (SQLi, XSS) with the CRS rule set; Coraza is the maintained Go engine | A WAF, not a reputation blocker; tuning false positives takes time; ModSecurity v2/v3 moved from Trustwave to OWASP in 2024 and the nginx connector is the main path, not Traefik | Considered: complementary layer, available later through CrowdSec AppSec |

## Why the pick

1. **One decision, every router.** The bouncer is a Traefik middleware
   (`crowdsec-bouncer@file`) that any router or the `default@file` chain can
   carry, so blocking happens where the client address is still known.
2. **Fail open by default.** The plugin keeps the last decision list in memory
   and `BOUNCER_UPDATE_MAX_FAILURE: -1` never 403s because the API is down.
3. **Shared intelligence for free.** The community blocklist adds addresses
   seen elsewhere, with an operator allowlist so our own ranges never get
   banned.
4. **MIT engine, active upstream.** 1.7 (2025-09) and 1.8 (2026-08) both
   shipped, the Traefik plugin is listed on the CrowdSec hub.
5. **A path to a WAF.** AppSec plugs into the same bouncer when we want it.

Honest weaknesses: the pinned engine is stale (upgrade to 1.8.x is overdue,
and 1.7 requires a data volume at `/var/lib/crowdsec/data/`); AppSec is not
wired yet; and the web UI is a single-maintainer project.

## When we would switch

fail2ban, plus Coraza in the proxy for HTTP, if CrowdSec relicenses the engine
or the local API away from MIT, or if the community blocklist starts requiring
a paid plan to stay useful. A dedicated WAF moves up the list if a consumer
needs request inspection that AppSec cannot give.

## Screenshots

Left out: a CrowdSec console full of real attacker addresses is exactly what
must not be published, and a sample instance has nothing to show.

## Sources

- CrowdSec: <https://github.com/crowdsecurity/crowdsec>, releases <https://github.com/crowdsecurity/crowdsec/releases> (v1.8.2, 2026-10-26; v1.6.11, 2025-07-22), 1.7.8 security release <https://crowdsec.net/blog/crowdsec-1-7-8-security-release-fixes-high-severity-waf-bypass-and-lapi-dos-vulnerabilities>, 1.8 <https://helpnetsecurity.com/2026/09/01/crowdsec-1-8-0-bot-detection/>, AppSec <https://docs.crowdsec.net/docs/appsec/intro>
- Traefik plugin: <https://github.com/maxlerebourg/crowdsec-bouncer-traefik-plugin> (v1.8.2, 2026-11-14)
- crowdsec-web-ui: <https://github.com/TheDuffman85/crowdsec-web-ui> (2026.12.1, 2026-12-01)
- fail2ban: <https://github.com/fail2ban/fail2ban> (1.1.1, 2026-08-15)
- Wazuh active response: <https://documentation.wazuh.com/current/user-manual/capabilities/active-response/index.html>
- Coraza: <https://github.com/corazawaf/coraza> (v3.8.1, 2026-10-02); ModSecurity: <https://github.com/owasp-modsecurity/ModSecurity> (v3.0.17, 2026-09-29)
