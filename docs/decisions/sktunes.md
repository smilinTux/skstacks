# sktunes: stream your own music library to browsers and phone apps

| | |
|---|---|
| **Status** | `built` |
| **Pick** | Navidrome `0.65.0` (GPL-3.0) |
| **Runner-up** | gonic |
| **Role** | [`v1/ansible/optional/sktunes`](../../v1/ansible/optional/sktunes/README.md) |
| **Last reviewed** | 2026-12-03 |

## What this slot is for

A music server for the people of an estate: it indexes a music folder (the one
skfetch's Lidarr fills, or any other) and plays it in a browser and in the
Subsonic apps people already use on phones, desktops and cars. It replaces a
streaming subscription for music you own, and the habit of copying files to
every device.

## What we required

- **Subsonic and OpenSubsonic API**: the deciding criterion. It is what dozens
  of mature clients speak (Symfonium, DSub, Amperfy, Feishin, Supersonic,
  Tempus and more), so one server serves every device without a bespoke app.
- **License**: OSI open source.
- **SSO**: the web UI can sit behind Authentik; the Subsonic API must stay
  outside forward auth, because apps cannot follow a browser login.
- **Swarm fit**: one container, local state, no host networking, no devices.
- **Footprint**: small enough to run beside everything else on a modest node.
- **Upstream health**: frequent releases, active security handling.
- **Backup**: a consistent backup of the database with a documented restore.
- **Clients**: a usable web player, not only an admin page.

## Contenders

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| [Navidrome](https://www.navidrome.org/) | GPL-3.0 | One Go binary plus SQLite; about 95 MiB RAM measured idle after a scan | External auth from a trusted reverse proxy header (Authentik forward auth); per-user Subsonic passwords and API keys for apps | OpenSubsonic, polished web player, built-in consistent backups, very active upstream, published security advisories | Single SQLite database, so one replica | **Pick** |
| [gonic](https://github.com/sentriz/gonic) | GPL-3.0 | One Go binary plus SQLite, lighter still | None; local users only | OpenSubsonic, tiny, folder-based browsing, podcasts and internet radio | Web UI is admin only with no player, default `admin`/`admin` login, a much smaller project | Runner-up |
| [Jellyfin](https://jellyfin.org/) (our skcinema) | GPL-2.0 | .NET server, sized for video transcoding | Third-party SSO plugin, archived 2026-05-12, web UI and Quick Connect only | Already running for video; music libraries and its own music apps work | No Subsonic API, so none of the Subsonic apps; heavy for audio only | Considered: use skcinema if you only want Jellyfin's apps |
| [Ampache](https://ampache.org/) | AGPL-3.0 | PHP plus a MySQL or MariaDB database | LDAP, external auth, native OIDC in 8.5.0 | OpenSubsonic, long history, rich features, native OIDC | PHP stack plus a database server, two major lines (7.x and 8.x) to track | Considered |
| [Funkwhale](https://www.funkwhale.audio/) | AGPL-3.0 | Django, Postgres, Redis, Celery workers: several containers | LDAP only; no OIDC client | Federation (ActivityPub), channels and podcasts | Only a subset of the Subsonic API with a separate Subsonic password; heaviest stack here | Rejected: weight for features an estate does not need |
| [Airsonic-Advanced](https://github.com/kagemomiji/airsonic-advanced) | GPL-3.0 | Java 17 JVM, HSQLDB or Postgres | None documented | The classic Subsonic lineage | Original repo has no stable release and was last pushed 2024-04; the live fork's last stable is 11.1.4 (2024-09-19) | Rejected: stalled releases |
| [Lyrion Music Server](https://lyrion.org/) | GPL-2.0 for its Perl code, mixed for bundled parts | Perl server | None | The Squeezebox ecosystem, multi-room sync | No Subsonic API: a different job (driving players), not streaming to phones | Rejected: wrong slot |

## Why the pick

1. **Subsonic plus a real web player.** Navidrome is the only contender with
   both a full OpenSubsonic API and a player people actually like using in the
   browser. gonic has the API but no player; Jellyfin has the player but no
   Subsonic API.
2. **SSO that fits the split we need.** Navidrome trusts a user header from a
   configured reverse proxy only (`ExtAuth.TrustedSources`), so the web UI can
   sit behind Authentik while `/rest/` stays on the apps' own credentials. The
   role also strips that header on both routers, and we checked locally that a
   forged header is removed (README "Verified locally").
3. **Consistent backups without a sidecar.** Navidrome's scheduler runs the
   SQLite online backup inside the process that owns the database and prunes
   to a count. Restore is a documented CLI command, which we tested.
4. **Footprint.** One container, about 95 MiB idle in our test, no database
   server.
5. **Upstream health.** Frequent releases (0.65.0 is current), about 25 thousand
   GitHub stars, published security advisories (0.65.0 fixed the cross-site
   external-auth issue, GHSA-3hm7-69hm-4hf2).

## When we would switch

- **To gonic** if Navidrome's license or maintenance changed, or if an estate
  wanted only the API and the smallest possible footprint. The vault shape
  (music path, data path, `/rest/` outside SSO) carries over almost unchanged.
- **To Ampache** if native OIDC for the apps themselves (not just the web UI)
  became a requirement, since its 8.x line has an OIDC client.
- **Back to nothing new** if an estate only uses Jellyfin's own apps: skcinema
  already serves music.

## Screenshots

![Album grid in the Navidrome web UI](./img/sktunes/album-grid.webp)
*Our local test instance, `deluan/navidrome:0.65.0`, sample data: the album grid.*

![Navidrome player playing a track](./img/sktunes/player.webp)
*Our local test instance, `deluan/navidrome:0.65.0`, sample data: the player.*

![Navidrome personal settings](./img/sktunes/settings.webp)
*Our local test instance, `deluan/navidrome:0.65.0`, sample data: personal settings.*

No contender screenshots: the Ampache public demo refused its published login
on the review date, the Funkwhale demo pod had no music, and the Navidrome
public demo shows third-party album art and visitors' playlist names.

## Sources

Checked 2026-12-03.

- Navidrome: [home](https://www.navidrome.org/),
  [repo](https://github.com/navidrome/navidrome),
  [v0.65.0 release](https://github.com/navidrome/navidrome/releases/tag/v0.65.0),
  [external authentication](https://www.navidrome.org/docs/usage/integration/authentication/),
  [backup](https://www.navidrome.org/docs/usage/admin/backup/),
  [security considerations](https://www.navidrome.org/docs/usage/admin/security/),
  [demo](https://www.navidrome.org/demo/),
  [advisory GHSA-3hm7-69hm-4hf2](https://github.com/navidrome/navidrome/security/advisories/GHSA-3hm7-69hm-4hf2).
- OpenSubsonic: [docs and participating servers and clients](https://opensubsonic.github.io/docs/).
- gonic: [repo and README](https://github.com/sentriz/gonic).
- Jellyfin: [home](https://jellyfin.org/), [SSO plugin (archived)](https://github.com/9p4/jellyfin-plugin-sso).
- Ampache: [demo](https://ampache.org/demo/),
  [config with OIDC settings, 8.5.0](https://github.com/ampache/ampache/blob/8.5.0/config/ampache.cfg.php.dist).
- Funkwhale: [changelog](https://docs.funkwhale.audio/changelog.html),
  [LDAP](https://docs.funkwhale.audio/administrator/configuration/ldap.html),
  [Subsonic](https://docs.funkwhale.audio/user/subsonic/index.html).
- Airsonic-Advanced: [live fork](https://github.com/kagemomiji/airsonic-advanced),
  [original repo](https://github.com/airsonic-advanced/airsonic-advanced).
- Lyrion: [getting started](https://lyrion.org/getting-started/),
  [license](https://github.com/LMS-Community/slimserver/blob/public/9.1/License.txt).
