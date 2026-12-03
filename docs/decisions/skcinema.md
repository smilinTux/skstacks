# skcinema: open source media server

| | |
|---|---|
| **Status** | `built` |
| **Pick** | Jellyfin `12.4` (GPL-2.0) |
| **Runner-up** | Emby |
| **Role** | [`v1/ansible/optional/skcinema`](../../v1/ansible/optional/skcinema/README.md) |
| **Last reviewed** | 2026-12-03 |

## What this slot is for

Stream an estate's own films, series, music and home videos to the people who
live with it: TVs, phones, tablets, desktops and browsers, at home and away.
It replaces a streaming subscription for media the household already owns, and
it reads the libraries other roles fill (skfetch's dataset, skstream's
Real-Debrid mount) without touching them. skstream already runs Plex for the
Real-Debrid workflow; this slot is the fully open server that needs no outside
account, so an estate can run both on the same files and keep working if
plex.tv changes its terms, goes down, or is cut off.

## What we required

- **License**: OSI open source, server and official clients. This is the
  reason the slot exists next to skstream's Plex.
- **No outside account**: sign-in, sharing and remote playback must work with
  no vendor account and no internet connection.
- **Clients**: native apps for the TVs and phones people already own (Android
  TV, Fire TV, Roku, Apple TV, iOS, Android) plus a web UI, speaking an open
  API.
- **SSO**: the native apps cannot follow a forward-auth redirect, so the API
  must stay outside Authentik; a way to reuse Authentik accounts (LDAP or
  OIDC) is a plus.
- **Swarm fit**: one container, plain bind mounts, no host networking; media
  mounted read-only. GPU transcoding is a known gap on swarm for every
  contender (no `devices` on swarm services).
- **Upstream health**: release cadence, contributors, license history.
- **Backup and portability**: config and database in one directory, media
  untouched; metadata in open formats (NFO) where possible.
- **Footprint**: image size and what a small estate needs to run it.

## Contenders

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| [Jellyfin](https://jellyfin.org/) 12.4 (2026-10-26) | GPL-2.0, server and web; official clients GPL-2.0 (Android, Android TV, Roku, desktop) and MPL-2.0 (Swiftfin, iOS and Apple TV) | one container; image 751 MB (amd64, compressed, bundles jellyfin-ffmpeg); upstream suggests 4 to 8 GB host RAM, more for CPU transcoding | Jellyfin accounts; official LDAP plugin (MIT, v24 for 12.0) against an Authentik LDAP outpost; community OIDC plugin archived 2026 | no account, no paywall (hardware transcoding, downloads, live TV all free); official apps for every major platform; open API; 60k GitHub stars, about 370 contributors; steady releases (12.0 to 12.4 in seven weeks) | 12.0 breaks very old third-party clients (legacy `/emby` routes and header removed); hardware transcoding needs devices swarm cannot give; app polish uneven by platform | **Pick** |
| [Emby](https://emby.media/) 4.10.2.0 (2026-10-20) | proprietary since 3.5.3 (2018); Jellyfin was forked from the last open source code | one container; image 140 MB (compressed) | Emby accounts, optional Emby Connect; LDAP via plugin; no native OIDC | mature apps, the same server shape Jellyfin started from | closed source; Emby Premiere (USD 4.99 a month, 54 a year, 119 lifetime) gates hardware transcoding, full mobile and TV app playback, DVR and offline downloads | Runner-up |
| [Plex Media Server](https://www.plex.tv/) (what skstream runs) | proprietary | one container; image 153 MB (compressed) | plex.tv accounts only; no self-hosted identity, no LDAP or OIDC | the best client polish and reach, Real-Debrid tooling (DUMB, cli_debrid) built around it | every server and viewer tied to a plex.tv account; remote playback of personal media needs a Plex Pass or Remote Watch Pass since 2025; lifetime pass USD 749.99 since 2026-07-01 (was 249.99) | Considered: kept in skstream for the Real-Debrid workflow, not the open slot |
| [Kodi](https://kodi.tv/) 21.3 Omega (2025-10-31; 22 Piers in RC) | GPL-2.0-or-later | a client, installed per device; no server container | none (local profiles) | excellent local player, skins, add-ons; can play Jellyfin libraries through the official Jellyfin for Kodi add-on (GPL-3.0, v2.2.0) | not a server: no multi-user streaming, no transcoding service, no web or phone access; shares only over UPnP or SMB | Rejected: a client, not a server; recommended as a Jellyfin client on HTPCs |

## Why the pick

1. **License and no outside account.** Jellyfin is open source end to end (GPL-2.0 server, GPL-2.0 or MPL-2.0 apps) and
   needs no vendor account for anything. Emby and Plex are closed and gate
   core features (hardware transcoding, phone playback, remote streaming)
   behind payment or a cloud account. That is exactly the gap next to
   skstream.
2. **Clients.** Official apps for the platforms households use, plus Kodi,
   Infuse and others over the open API. Apps sign in with Jellyfin accounts or
   Quick Connect, which works behind our Traefik edge as long as the API stays
   outside forward auth (the role enforces that and tests it).
3. **SSO without breaking apps.** The official LDAP plugin lets people use
   their Authentik username and password in every app. Forward auth can guard
   the browser UI only (`WEB_SSO`). Neither Plex nor Emby can use Authentik
   accounts in their apps at all.
4. **Upstream health.** Active, large contributor base, a release every few
   weeks, a clear upgrade path (10.10.7 and 10.11 straight to 12.0), and no
   license change in its history.
5. **Swarm fit and backup.** One container, `/config` and `/cache`, media
   read-only. Backup is one directory; Jellyfin 10.11+ also has its own
   backup feature. Software transcoding is the same limitation every
   contender has on swarm.

## When we would switch

The runner-up is Emby. We would revisit if Jellyfin changed its license,
stalled (no release for six months, maintainers leaving), or dropped the
official apps a household relies on. We would not switch to Plex for this
slot under any of those triggers, because an account-bound server cannot fill
it. Hardware transcoding (a host-level mode like skstream's `PLEX_MODE: host`)
is planned work in this role, not a reason to switch.

## Screenshots

![Jellyfin home screen](./img/skcinema/home.webp)

*Our local test instance, `jellyfin/jellyfin:12.4`, sample data: Blender
Foundation open movies (CC BY); artwork as fetched by Jellyfin. Home screen.*

![Jellyfin movie library](./img/skcinema/library.webp)

*Our local test instance, `jellyfin/jellyfin:12.4`, sample data. Movies library.*

![Jellyfin item detail](./img/skcinema/detail.webp)

*Our local test instance, `jellyfin/jellyfin:12.4`, sample data. Item detail
(the Sintel trailer, CC BY, Blender Foundation).*

No contender screenshots: Plex and Emby have no public demo server, and Kodi
is a local client. Jellyfin's own public demo is at
<https://demo.jellyfin.org/stable/> (running 12.4.0 on 2026-12-03).

## Sources

Checked 2026-12-03.

- Jellyfin: [home](https://jellyfin.org/), [repo](https://github.com/jellyfin/jellyfin),
  [LICENSE (GPL-2.0)](https://github.com/jellyfin/jellyfin/blob/master/LICENSE),
  [12.4 release](https://github.com/jellyfin/jellyfin/releases/tag/v12.4),
  [12.0 release notes](https://github.com/jellyfin/jellyfin/releases/tag/v12.0) (upgrade path, removed legacy routes and authorization, `--mode`),
  [Docker Hub tag 12.4](https://hub.docker.com/r/jellyfin/jellyfin/tags?name=12.4) (digest `sha256:fea863d0...`, sizes),
  [container docs](https://jellyfin.org/docs/general/installation/container/),
  [reverse proxy and known proxies](https://jellyfin.org/docs/general/post-install/networking/reverse-proxy/),
  [hardware selection](https://jellyfin.org/docs/general/administration/hardware-selection/),
  [hardware acceleration](https://jellyfin.org/docs/general/post-install/transcoding/hardware-acceleration/),
  [backup and restore](https://jellyfin.org/docs/general/administration/backup-and-restore/),
  [clients](https://jellyfin.org/docs/general/clients/),
  [public demo](https://demo.jellyfin.org/stable/).
- Jellyfin SSO: [LDAP plugin (MIT, v24, targetAbi 12.0)](https://github.com/jellyfin/jellyfin-plugin-ldapauth),
  [9p4/jellyfin-plugin-sso (archived)](https://github.com/9p4/jellyfin-plugin-sso).
- Emby: [Emby.Releases (4.10.2.0 stable, 2026-10-20)](https://github.com/MediaBrowser/Emby.Releases/releases),
  [Emby Premiere prices and features](https://emby.media/premiere.html),
  [Docker Hub emby/embyserver](https://hub.docker.com/r/emby/embyserver),
  [Wikipedia: Emby (closed source from 3.5.3, Jellyfin fork)](https://en.wikipedia.org/wiki/Emby).
- Plex: [New Lifetime Plex Pass pricing (USD 749.99 from 2026-07-01)](https://www.plex.tv/blog/new-lifetime-plex-pass-pricing/),
  [remote playback paywall, 2025 (TechCrunch)](https://techcrunch.com/?p=2983439),
  [Docker Hub plexinc/pms-docker](https://hub.docker.com/r/plexinc/pms-docker).
- Kodi: [releases (21.3 Omega stable, 22.0 Piers RC)](https://github.com/xbmc/xbmc/releases),
  [LICENSE.md (GPL-2.0-or-later)](https://github.com/xbmc/xbmc/blob/master/LICENSE.md),
  [Jellyfin for Kodi add-on](https://github.com/jellyfin/jellyfin-kodi).
- Swarm devices: [Docker docs, `docker service create` (no `--device`)](https://docs.docker.com/reference/cli/docker/service/create/),
  skstream's README "Plex hardware transcoding" in this repo.
