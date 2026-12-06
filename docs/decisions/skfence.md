# skfence: reverse proxy and TLS edge

| | |
|---|---|
| **Status** | `built` |
| **Pick** | Traefik Proxy `v3.7.19` (MIT) |
| **Runner-up** | Caddy |
| **Role** | [`v1/ansible/core/skfence`](../../v1/ansible/core/skfence/README.md) (single node) and [`v1/ansible/core/skfenceha`](../../v1/ansible/core/skfenceha/README.md) (multi-manager) |
| **Last reviewed** | 2026-12-03 |

## What this slot is for

Every web service in an estate sits behind one edge that terminates TLS, gets
and renews certificates, routes a hostname to the right Swarm service, and
applies shared middleware (SSO forward auth, the CrowdSec bouncer, rate limits,
error pages). Operators never touch it day to day; every other role depends on
it through Docker labels. It replaces hand-written nginx vhosts and a manual
certbot cron. skfenceha is the same proxy split into an ACME master plus a
global worker tier behind the skha floating IP.

## What we required

- **Swarm-native discovery**: a service's own deploy labels define its route,
  so a role ships its routing with its compose file and no central config
  needs editing.
- **ACME** with DNS-01 (wildcards) and HTTP-01, renewed without restarts.
- **Middleware chains** that every role can reference by name
  (`authentik@file`, `crowdsec-bouncer@file`, `default@file`).
- **License**: OSI open source, no feature we rely on behind a paywall.
- **HA**: a way to run more than one instance on several managers.
- **Footprint**: one small container per node, no database.
- **Upstream health**: frequent security releases, a large user base.

## Contenders

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| Traefik Proxy | MIT | One Go binary, no DB | ForwardAuth middleware (Authentik, Authelia) | Native Swarm provider reads service labels; ACME built in; file plus label config; plugin system (CrowdSec bouncer runs in process) | Config model (routers, services, middlewares, entrypoints) is verbose; label typos fail silently as a missing router; v2 to v3 migration was real work; certificate store is single-writer, so HA needs our ACME-master split | **Pick** |
| Caddy | Apache-2.0 | One Go binary, no DB | `forward_auth` directive | Best default TLS story (automatic HTTPS, on-demand TLS), short readable Caddyfile, clustered cert storage | Swarm label discovery only through the third-party caddy-docker-proxy plugin and a custom build; middleware ecosystem smaller | Runner-up |
| nginx / Nginx Proxy Manager | BSD-2-Clause / MIT | Small; NPM adds a DB | `auth_request`; NPM via custom config | Fastest, most documented proxy; NPM gives a friendly web UI | No label discovery: every route is a file or a UI click; ACME via certbot or the NPM UI; NPM has no config-as-code | Rejected: routes cannot ship with each role |
| HAProxy | GPL-2.0 (headers LGPL) | Very small, no DB | Lua or SPOE, no built-in forward auth | Best raw load balancing and health checks; 3.4 LTS supported to 2031 | No Docker label provider; ACME needs an external client; per-route config is hand-maintained | Rejected: same reason as nginx |
| Pangolin | AGPL-3.0 plus Fossorial Commercial License for some files | Server plus Traefik plus Gerbil; Newt connectors on sites | Built-in identity-aware access | Tunnel model: sites need no inbound ports; per-resource identity checks | Uses Traefik itself underneath; open core; a different job (remote access to many sites) more than a cluster edge | Considered: fits a "many sites, no public IP" estate, not a Swarm edge |

## Why the pick

1. **Labels are the contract.** Traefik's Swarm provider is first party, so
   every role in this repo routes itself with `traefik.http.routers.*` labels
   and the edge config never changes when a service is added. No other
   contender does this without a third-party build.
2. **Middleware by name.** Forward auth, the CrowdSec plugin, rate limits and
   error pages are named file-provider middlewares that roles reference, which
   is how sksso, sksec and the API-router rules in the service catalog work.
3. **License and health.** MIT, very active (v3.8.0 and v3.7.20 both shipped
   2026-11-23), large user base.
4. **HA is solvable.** skfenceha runs one ACME-master Traefik for renewals and
   a global worker tier, with skha moving the VIP.

Honest weaknesses: the framework default `v3.7.19` is already one patch and one
minor behind upstream; Traefik's open source edition has no shared certificate
store, which is why skfenceha needs the ACME-master pattern; and a wrong label
produces a 404, not an error, so the render tests carry most of the safety.

## When we would switch

Caddy, if any of these happen: Traefik Proxy's license changes away from MIT or
a feature we use moves to Traefik Hub; Swarm label discovery lands in Caddy
upstream (not a plugin); or a consumer needs on-demand TLS for customer
domains at a scale Traefik's ACME handles badly. Pangolin becomes interesting
if an estate is many small sites behind CGNAT rather than one cluster.

## Screenshots

![Traefik dashboard, HTTP routers](img/skfence/traefik-dashboard.webp)

Our local test instance, `traefik:v3.7.19`, sample routers only.

## Sources

- Traefik: <https://github.com/traefik/traefik>, license <https://github.com/traefik/traefik/blob/master/LICENSE.md>, releases <https://github.com/traefik/traefik/releases> (v3.8.0, 2026-11-23), Swarm provider <https://doc.traefik.io/traefik/providers/swarm/>
- Caddy: <https://github.com/caddyserver/caddy> (v2.11.9, 2026-11-05), <https://github.com/lucaslorentz/caddy-docker-proxy>
- nginx: <https://github.com/nginx/nginx>; Nginx Proxy Manager: <https://github.com/NginxProxyManager/nginx-proxy-manager> (v2.17.1, 2026-11-19)
- HAProxy: <https://www.haproxy.org/> (3.4 LTS, 3.4.9 on 2026-11-26), license <https://github.com/haproxy/haproxy/blob/master/LICENSE>
- Pangolin: <https://github.com/fosrl/pangolin> (1.27.2, 2026-11-30), license <https://github.com/fosrl/pangolin/blob/main/LICENSE>, <https://pangolin.net/>
