# skfetch: automated TV, film and music acquisition

| | |
|---|---|
| **Status** | `built` |
| **Pick** | Sonarr, Radarr, Lidarr and Prowlarr (all GPL-3.0), linuxserver images pinned by digest, with qBittorrent behind gluetun |
| **Runner-up** | Medusa for TV; Jackett for indexers |
| **Role** | [`v1/ansible/optional/skfetch`](../../v1/ansible/optional/skfetch/README.md) |
| **Last reviewed** | 2026-12-03 |

## What this slot is for

Watch for wanted series, films and albums, find releases through indexers,
download them through a VPN with a kill switch, then rename and import them
into a media library that Plex ([`skstream`](./skstream.md)) or Jellyfin
([`skcinema`](./skcinema.md)) reads. Operators manage it; household members
only see the result. A VPN hides traffic from an ISP; it does not make
fetching copyrighted material legal, so use it for content you have the
right to fetch.

## What we required

- **Coverage**: TV, films and music with one indexer manager feeding all of
  them, so an indexer is configured once.
- **Wiring by API**: root folders, download client, Plex notification and
  indexer sync created by the deploy, not clicked in by hand.
- **License** and **upstream health**: open source, active releases.
- **SSO**: the apps support `AuthenticationMethod: External`, so Authentik
  forward auth is the only login.
- **Host fit**: qBittorrent must share the VPN container's network namespace
  (`network_mode: service:gluetun`), which Swarm cannot do, so this is a
  host-level compose project, not a Swarm stack.

## Contenders

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| Sonarr, Radarr, Lidarr + Prowlarr | GPL-3.0 | 4 .NET containers, SQLite each | External auth for a forward-auth proxy; no OIDC | One shared design and API across TV, film and music; Prowlarr pushes indexers to all apps; very active (Radarr 7.0.3 on 2026-11-16, Prowlarr 3.1.0 on 2026-11-23) | Four apps and four SQLite databases to back up; SQLite must stay off NFS; Lidarr depends on a metadata service run by the project | **Pick** |
| Medusa (TV only) | GPL-3.0 | 1 Python container | Basic auth; forward auth works | Active (v1.0.27, 2026-10-18), older SickBeard lineage | TV only; no indexer manager integration like Prowlarr's sync | Runner-up for TV |
| Jackett (indexer proxy) | GPL-2.0 | 1 container | Forward auth | Still released almost daily, very wide tracker coverage | Each indexer is added to each app by hand (Torznab URLs); Prowlarr syncs them | Runner-up for indexers |
| Readarr (books) | GPL-3.0 | 1 container | External auth | Same design as the others | **Archived** in 2025 (read-only repo, metadata source unusable) | Rejected: retired upstream |

## Why the pick

1. **One design for three media types**: the same API, settings model and
   `config.xml` across Sonarr, Radarr and Lidarr, so the role seeds all three
   the same way and `wire.py` creates root folders, the qBittorrent client and
   the Plex notification idempotently.
2. **Prowlarr's full sync**: indexers are defined once and pushed to every
   app, including the FlareSolverr-tagged ones.
3. **Upstream health**: the most active projects in this space, with large
   user bases and regular releases.
4. **SSO**: External authentication leaves login to Authentik, one
   `forward_single` provider per app host bound to an admins group.

Weaknesses we accept: four databases and four UIs instead of one; no native
OIDC (an app reachable without the proxy has no login, so the role binds
them to `127.0.0.1` by default); version pins are image digests only, which
the operator must bump deliberately. Books are not covered: Readarr is
retired and no successor is in the framework.

## When we would switch

- **Jackett** instead of Prowlarr if Prowlarr stalls or drops a tracker an
  instance depends on (the *arr apps accept Torznab feeds from either).
- **Medusa** for TV only if Sonarr's v5 line (in prerelease) breaks the
  seeded config in a way we cannot follow.
- Add a books app only when a maintained successor to Readarr appears.

## Sources

- Sonarr https://github.com/Sonarr/Sonarr/releases (4.0.20.3014, 2026-09-16),
  Radarr https://github.com/Radarr/Radarr/releases (7.0.3.10918, 2026-11-16),
  Lidarr https://github.com/Lidarr/Lidarr/releases (3.1.6.5079, 2026-10-26),
  Prowlarr https://github.com/Prowlarr/Prowlarr/releases (3.1.0.5799, 2026-11-23)
- Readarr (archived): https://github.com/Readarr/Readarr
- Medusa: https://github.com/pymedusa/Medusa/releases
- Jackett: https://github.com/Jackett/Jackett/releases
- Forward auth for the *arr apps: https://integrations.goauthentik.io/media/sonarr/
- gluetun: https://github.com/qdm12/gluetun
