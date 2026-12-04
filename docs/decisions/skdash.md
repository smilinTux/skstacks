# skdash: start page for every service in the estate

| | |
|---|---|
| **Status** | `built` |
| **Pick** | Dashy `4.9.19` (MIT) |
| **Runner-up** | Homepage |
| **Role** | [`v1/ansible/optional/skdash`](../../v1/ansible/optional/skdash/) (design in [`v1/docs/skdash-discovery.md`](../../v1/docs/skdash-discovery.md)) |
| **Last reviewed** | 2026-12-03 |

## What this slot is for

One page that links to every web service the estate runs, grouped and
searchable, so operators and family do not keep a bookmark list. The role
fills it from the live Traefik router list, so a new service shows up without
anyone editing the dashboard.

## What we required

- **Config from a file**: a YAML config the deploy can generate (from
  Traefik discovery or a vault list) and overwrite on every run. A dashboard
  edited only in its own UI cannot be driven by Ansible.
- **License**: OSI open source.
- **SSO**: works behind Authentik forward auth; native OIDC is a bonus.
- **Footprint**: one container, no database.
- **Upstream health**: maintained, regular releases.

## Contenders

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| Dashy | MIT | 1 container (Node), no DB | Native OIDC or Keycloak, plus forward auth | YAML config the role generates, many themes and layouts, status checks, widgets, in-browser editor | Single maintainer; heavier image and build than Homepage; the in-UI editor can write changes the next deploy overwrites | **Pick** |
| Homepage | GPL-3.0 | 1 container, no DB | Optional password or OIDC gate since v2; docs still recommend a proxy with auth | Fast static page, YAML config, Docker-label discovery, a large set of service widgets (live stats from the apps' APIs) | Discovery reads Docker labels, not Traefik routers, so it needs labels on every service; no in-UI editing | Runner-up |
| Homarr | Apache-2.0 (rewrite; the old MIT repo is archived) | 1 container plus its own SQLite | OIDC and LDAP, free, with group-to-role sync | Drag-and-drop board, users and permissions, many integrations, v2.0 (2026-10) | State lives in its database and is edited in the UI, so it cannot be regenerated from Traefik on each deploy | Considered: the best choice when people edit the board by hand |
| Heimdall | MIT | 1 container, SQLite | None native | Very simple app tiles, enhanced apps show stats | Config is UI-only, no file to generate | Rejected: no config as code |
| Glance | AGPL-3.0 | 1 binary under 20 MB | Username and password only | Tiny, fast, feeds and widgets (RSS, weather, markets) | A feed reader first, not a service directory; long release gap in 2025 | Rejected: different job |

## Why the pick

1. **Config as code**: Dashy's whole page is one YAML file. The role
   generates it from the Traefik API (`/api/http/routers`), groups routers
   with `group_map` patterns, and falls back to a static `sections` list, so
   the dashboard always matches what is actually routed.
2. **SSO either way**: forward auth through Authentik in front, or Dashy's
   own OIDC.
3. **Footprint**: one container, no database, nothing to back up beyond the
   generated config.
4. **License**: MIT.

Weaknesses we accept: a single-maintainer project (bus factor of one,
although releases stay roughly monthly), and a larger image than a static
page needs. Our pin `4.9.19` trails the current `4.10.0` (2026-11-22).

## When we would switch

- To **Homepage** if Dashy stops releasing for six months, or if live
  service widgets (queue sizes, disk use, uptime) become the main reason
  people open the page. The discovery code would emit Homepage's
  `services.yaml` instead of Dashy's `conf.yml`.
- To **Homarr** if a consumer needs per-user boards edited by
  non-operators, accepting that discovery then becomes a one-time import.

## Screenshots

![Dashy demo page with service tiles in sections](img/skdash/dashy-demo.webp)

*Dashy with sectioned service tiles. Public demo at https://demo.dashy.to,
captured 2026-12-03.*

## Sources

- Dashy: https://github.com/lissy93/dashy, releases
  https://github.com/lissy93/dashy/releases (4.10.0, 2026-11-22), demo
  https://demo.dashy.to
- Homepage: https://github.com/gethomepage/homepage (v2.9.1, 2026-12-02),
  docs https://github.com/gethomepage/homepage/blob/main/docs/installation/index.md
- Homarr: https://github.com/homarr-labs/homarr, v2.0.0
  https://github.com/homarr-labs/homarr/releases/tag/v2.0.0, SSO
  https://homarr.dev/docs/advanced/single-sign-on
- Heimdall: https://github.com/linuxserver/Heimdall (v2.8.5, 2026-12-01)
- Glance: https://github.com/glanceapp/glance/releases (v0.8.8, 2026-11-07)
