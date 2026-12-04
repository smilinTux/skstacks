# skpods: Solid pods (WebID plus personal storage per user)

| | |
|---|---|
| **Status** | `built` |
| **Pick** | Nextcloud Solid engine: official Nextcloud `35` image plus the pdsinterop Solid app (`v0.11.0` at review), built and pinned by the instance (Nextcloud AGPL-3.0; Solid app MIT in its LICENSE file) |
| **Runner-up** | Community Solid Server |
| **Role** | [`v1/ansible/optional/skpods`](../../v1/ansible/optional/skpods/README.md) |
| **Last reviewed** | 2026-12-03 |

## What this slot is for

Give each user a [Solid](https://solidproject.org/) pod: a WebID that apps can
log in with (Solid-OIDC with DPoP) and personal storage those apps read and
write with the user's consent. Consumers are third-party Solid apps, agents
acting for a user, and the users themselves. It replaces a hosted pod provider
(solidcommunity.net, a commercial ESS tenant) or no pod at all.

## What we required

- **Spec conformance**: Solid Protocol, Solid-OIDC, DPoP, WAC access control,
  CORS answered by the server itself.
- **License**: OSI open source; the pod server is the identity provider, so
  it must not be a black box.
- **Operability**: a real database, user management an operator already
  knows, antivirus on upload, backups the estate already runs.
- **SSO**: Solid clients call cross-origin without an SSO cookie, so no
  forward auth on any path (the role sets none). The pod is its own IdP.
- **Swarm fit**: plain containers, state on shared storage, no host networking.
- **Upstream health**: maintained, with a release that supports a current
  Nextcloud or Node line.

## Contenders

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| Nextcloud + Solid app | AGPL-3.0 (Nextcloud), MIT (app) | Nextcloud, Postgres, Redis, cron, optional ClamAV (about 1 GB RAM) | Solid-OIDC issuer built in; Nextcloud users are the pod owners | Users get Nextcloud's file UI and sync clients over the same storage; Postgres, `occ` user admin, antivirus; operators already know Nextcloud | Small upstream (a handful of maintainers, 17 months between v0.10.0 and v0.11.0); conformance trails CSS; a full Nextcloud is heavy for "just pods"; no public engine image, the instance builds it | **Pick** |
| Community Solid Server (CSS) | MIT | One Node.js process; file or memory backend, no database | Solid-OIDC issuer built in | Reference-grade spec conformance, fast releases (v7.3.1, 2026-12-03; v8 in alpha), runs the public solidcommunity.net (via the Pivot remix) | No admin UI or file UI for users; file backend only for persistence; config is JSON component wiring that takes time to learn | Runner-up |
| Node Solid Server (NSS) | MIT | One Node.js process, file backend | Solid-OIDC | Long history; v6.0.0 (2026-01-07) moved to ESM and updated Solid-OIDC | Slow maintenance (last commit 2026-08-08), manual 5.x to 6 migration | Rejected: CSS is its successor in practice |
| Inrupt Enterprise Solid Server (ESS) | Proprietary | Kubernetes, several services | Enterprise IdP integration | Commercial support, scale | Closed source, enquiry-only pricing; not self-hostable on a small Swarm | Rejected: license |

## Why the pick

1. **Operability first**: Nextcloud brings Postgres, Redis, a user model, an
   admin CLI and an antivirus app that operators of this framework already run
   in skhub. A pod server with no admin tooling is hard to support for a
   household or a client.
2. **Users can see their data**: the pod is ordinary Nextcloud storage, so a
   user browses, uploads and syncs pod files with the Nextcloud web UI and
   desktop or mobile clients, not only through Solid apps.
3. **Swappable by design**: the role keys everything on `skpods.ENGINE`, so the
   seeding and routing contract stays the same if a lighter engine replaces
   Nextcloud later.
4. **License**: both parts are open source and the instance controls exactly
   which Solid app revision ships in its image.

Weaknesses we accept: a whole Nextcloud for one app (most default apps are
disabled), dependence on a small upstream for the Solid app, and spec gaps
that CSS does not have. The app's LICENSE file says MIT while its
`appinfo/info.xml` says AGPL; treat it as AGPL if in doubt.

## When we would switch

- To **Community Solid Server** if the Solid app stops supporting the
  current Nextcloud major, if conformance gaps break a consumer app, or if
  CSS gains a database backend and basic user administration.
- To the planned in-house engine (`ENGINE: rust`) once it serves the same
  contract with a smaller footprint.
- ESS only if a consumer needs a vendor support contract more than source.

## Sources

- Solid Nextcloud app: https://github.com/pdsinterop/solid-nextcloud, releases
  https://github.com/pdsinterop/solid-nextcloud/releases (v0.11.0, 2026-11-03)
- Community Solid Server: https://github.com/CommunitySolidServer/CommunitySolidServer,
  releases https://github.com/CommunitySolidServer/CommunitySolidServer/releases
- Pivot (CSS remix behind solidcommunity.net): https://github.com/solid-contrib/pivot
- Node Solid Server: https://github.com/nodeSolidServer/node-solid-server,
  v6.0.0 https://github.com/nodeSolidServer/node-solid-server/releases/tag/v6.0.0
- Inrupt ESS: https://docs.inrupt.com/ess/
- Solid project: https://solidproject.org/
