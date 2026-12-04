# skstream: media server over a Real-Debrid library

| | |
|---|---|
| **Status** | `built` |
| **Pick** | Plex Media Server `1.43.5` (proprietary, freemium) with DUMB (GPL-3.0) for the Real-Debrid mount |
| **Runner-up** | Jellyfin (being added beside it as `skcinema`) |
| **Role** | [`v1/ansible/optional/skstream`](../../v1/ansible/optional/skstream/README.md) |
| **Last reviewed** | 2026-12-03 |

## What this slot is for

Stream films and series to TVs, phones and browsers from a library that is
mostly not on local disk: a Real-Debrid account mounted as a filesystem
(zurg plus rclone, orchestrated by DUMB), filled automatically from the Plex
watchlist. Users are household members and invited friends on their own
devices. It replaces a stack of streaming subscriptions.

Two records cover media servers. This one is the debrid-backed library, where
the client apps and watchlist integration decide the choice. The open source
server for local files is [`skcinema`](./skcinema.md) (Jellyfin), a separate
role that runs beside skstream, not instead of it.

## What we required

- **Clients**: apps on every TV platform, phone and console people already
  own, with a sign-in flow non-technical users manage alone.
- **Watchlist as the request queue**: adding a title anywhere should be
  enough to fetch it (cli_debrid reads the Plex watchlist).
- **Debrid integration**: the DUMB toolchain targets Plex first.
- **License**: open source preferred; here the clients outweighed it.
- **Swarm fit**: the server in Swarm; the FUSE mount is host-level (it needs
  `/dev/fuse` and `SYS_ADMIN`, which a Swarm service cannot get).

## Contenders

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| Plex Media Server | Proprietary; Plex Pass for remote video since 2025-04-29 | 1 container; SQLite on local disk | plex.tv accounts only, no OIDC | Best client coverage, managed friend sharing, watchlist used as the request queue, the DUMB and cli_debrid path targets it | Closed source; remote video playback needs Plex Pass on the server owner (or a per-viewer Remote Watch Pass); account sign-in depends on plex.tv being up; telemetry | **Pick** |
| Jellyfin | GPL-2.0 | 1 container; 4 to 8 GB RAM for transcoding | No native OIDC; the community SSO plugin was archived in 2025 | Fully open, no account server, free hardware transcoding | Fewer and less polished TV clients; no watchlist feed for cli_debrid; version scheme changed (12.x since 2026) | Runner-up (runs beside it as skcinema) |
| Emby | Proprietary; Premiere ($4.99 a month or $119 lifetime) | 1 container | Not documented | Polished, local accounts | Hardware transcoding, DVR, offline and backups behind Premiere; closed source, so no gain over Plex | Rejected |

## Why the pick

1. **Clients**: Plex has an app on effectively every TV and streaming stick,
   and friends sign in with their own Plex accounts without an operator
   creating users.
2. **Watchlist-driven fetching**: cli_debrid polls the Plex watchlist (and,
   with Plex Pass, friends' watchlists), so "add to watchlist" is the whole
   request flow.
3. **Debrid tooling**: DUMB (GPL-3.0, active, 2.25.0 on 2026-12-01) wires
   zurg, rclone and cli_debrid for Plex out of the box.

Weaknesses we accept, stated plainly:

- Plex is **closed source** and sign-in goes through plex.tv; a plex.tv
  outage blocks new sessions.
- Since 2025-04-29 **remote video playback needs Plex Pass** on the server
  owner's account (or a per-viewer Remote Watch Pass); hardware transcoding
  also needs Plex Pass.
- Parts of the debrid chain are not open: **zurg**'s public repo ships
  binaries only (sponsor builds for non-Real-Debrid providers), and
  **cli_debrid** (renamed Clyde in 2026-12) has no license file, so all
  rights are reserved by default. The framework references these images and
  vendors none of their code.
- Our pin `1.43.5` trails the current `1.43.6.11212` (2026-11-23).

## When we would switch

- To **Jellyfin** for this slot if Plex moves more local or remote playback
  behind a paywall, ends Plex Pass lifetime licenses for existing owners,
  or if the debrid tooling grows a Jellyfin watchlist path.
- Re-evaluate the debrid chain if zurg or cli_debrid stops publishing builds;
  DUMB itself is open and could carry an alternative.
- Estates with no debrid account should run `skcinema` alone.

## Sources

- Plex releases: https://plex.tv/api/downloads/5.json (1.43.6.11212, 2026-11-23)
- Plex remote playback change:
  https://support.plex.tv/articles/requirements-for-remote-playback-of-personal-media/,
  https://support.plex.tv/articles/remote-watch-pass-overview/
- Jellyfin: https://github.com/jellyfin/jellyfin/releases (12.4, 2026-10-26),
  hardware https://jellyfin.org/docs/general/administration/hardware-selection/,
  archived SSO plugin https://github.com/9p4/jellyfin-plugin-sso
- Emby Premiere: https://emby.media/premiere.html
- DUMB: https://github.com/I-am-PUID-0/DUMB (GPL-3.0)
- zurg: https://github.com/debridmediamanager/zurg-public
- cli_debrid, now Clyde: https://github.com/godver3/clyde
