# skstream: Plex + Real-Debrid (DUMB)

Plex media server whose library is a Real-Debrid account mounted as a
filesystem. Titles added to the Plex watchlist are found (Torrentio), added
to Real-Debrid and appear in Plex automatically.

## Architecture

| Piece | Runs as | Where |
|---|---|---|
| Plex (`plex`) | swarm service, stack `skstream-<env>` | pinned to the media node |
| Kometa (`kometa`, optional) | swarm service | pinned to the media node |
| DUMB: zurg (RD WebDAV) + rclone FUSE mount + cli_debrid + cli_battery | host-level `skstream-dumb[-<env>].service` (docker run) | the media node |

The media node is `skstream.MEDIA_NODE`: an inventory host whose swarm node
name is the same. The deploy labels it `skstream-media=true` and pins Plex
there (`skstream.placement_constraints`).

### Why DUMB is host-level, not a swarm service

An rclone FUSE mount inside a container needs `/dev/fuse`, `SYS_ADMIN` and
`apparmor=unconfined`. A swarm service on Docker 27 can take `--cap-add`, but
has no device, `--privileged` or `--security-opt` support, so the mount cannot
work there. The same reasoning as `skbackup`'s host-level pieces: run it as a
systemd unit on the node, and keep everything that can be swarm (Plex) in
swarm, pinned to that node. Plex sees the mount through an `rslave` bind of
`/var/data/skstream-<env>/zurg/mnt` at `/mnt/debrid`.

The unit is hardened against the boot race that once took a host container
down for weeks: `ExecStartPre=/usr/local/sbin/sk-wait-swarm-net` waits for
swarm before joining the overlay, `WantedBy=docker.service` brings it back
after a docker restart, `StartLimitIntervalSec=0` never gives up, and a stale
FUSE mount is cleaned on stop and start.

### Services reached from host-level containers: use dnsrr

Host-level containers on a shared attachable swarm overlay (skstream DUMB,
skfetch's *arr apps) get their IPs from the local docker daemon, which does
not know which addresses swarm holds as service VIPs. After a full-cluster
reboot one of them was handed the Plex service VIP: "plex" resolved to an
address owned by another container, calls were black-holed for hours, and
restarting the container left stale IPVS routing behind. Any swarm service
that host-level containers reach by name should therefore run with
`deploy.endpoint_mode: dnsrr` (the name resolves to task IPs, no VIP). It
needs no published ports; Traefik already targets task IPs. skstream does
this for Plex by default (`PLEX_ENDPOINT_MODE`).

### State and NFS

SQLite must not live on NFS (Plex logs "Waited over 10 seconds for a busy
database" and clients time out). So:

- Plex `Plug-in Support/Databases` binds `<LOCAL_ROOT>/plex-db` (local disk
  of the media node). Set Plex's own DB backup path to `/config/db-backups`
  (NFS) in Plex settings so a copy stays on shared storage.
- DUMB `/data` (cli_debrid DB, zurg state) and `/log` are local:
  `<LOCAL_ROOT>/dumb-data`, `<LOCAL_ROOT>/dumb-log`.
- DUMB `/config` (dumb_config.json) and Plex `/config` (metadata) are on NFS.

`LOCAL_ROOT` defaults to `/var/lib/skstream` (prod) or `/var/lib/skstream-<env>`.
Local state is not in NFS snapshots: back it up with the node.

### Seeds are written only if absent

`dumb_config.json` (NFS) and cli_debrid's `config.json` (local) are seeded on
first install only (`force: skstream.FORCE_SEED`, default false). After that
DUMB and cli_debrid own them (tokens refresh, UI edits). DUMB deep-merges its
own defaults into the seed on start. The seed enables zurg, rclone,
cli_debrid and cli_battery, and sets cli_debrid to: Plex watchlist in (every
`WATCHLIST_CHECK_MINUTES`), Torrentio, Real-Debrid, one 1080p version,
auto-run. The zurg `on_library_update` hook (`plex_update.sh`) asks Plex for
a partial scan of each changed folder; it reads the Plex token at runtime from
DUMB's config, so no secret is written into it.

## Vault keys

Namespace `skstream`. Required: `RD_API_KEY`, `PLEX_TOKEN`, `MEDIA_NODE`.

| Key | Default | Notes |
|---|---|---|
| `CLUSTERNAME`, `DOMAIN` | (required) | router host `skstream[-<env>].<CLUSTERNAME>.<DOMAIN>` |
| `INSTANCE` | `skstream-<env>` | |
| `MEDIA_NODE` | (required) | inventory host = swarm node running DUMB and Plex |
| `RD_API_KEY` | (required) | Real-Debrid API token (premium account) |
| `PLEX_TOKEN` | (required) | dedicated account token from the plex.tv/link PIN flow; never the server `PlexOnlineToken` (see below) |
| `PLEX_TOKEN_IS_SERVER_TOKEN` | `false` | guard: set `true` while the vault still holds the server token and the play refuses to run |
| `PLEX_CLAIM` | `''` | first install only; claims expire in minutes |
| `PLEX_ADVERTISE_URL` | `https://skstream[-<env>].<CLUSTERNAME>.<DOMAIN>:443` | |
| `TRAKT_CLIENT_ID`, `TRAKT_CLIENT_SECRET` | `''` | cli_debrid needs a Trakt app for metadata |
| `TMDB_API_KEY` | `''` | cli_debrid and Kometa |
| `CUTOFF_DATE` | `''` | watchlist cutoff: `YYYY-MM-DD` or days (e.g. `7`); `''` takes whole back catalogs of watchlisted shows |
| `WATCHLIST_CHECK_MINUTES` | `5` | |
| `CLI_DEBRID_HYBRID_MODE` | `true` | cli_debrid `Scraping.hybrid_mode`: take a cached release if any, else the best uncached one |
| `CLI_DEBRID_FILTER_OUT` | Russian-release filter | list of cli_debrid `filter_out` patterns added to each managed scraping version on every deploy (append only: patterns added in the UI stay, and removing one here does not remove it there). Unset uses `DEFAULT_FILTER_OUT` in `skstream-converge`, which rejects `Rus`/`Ru`/`Ukr` tags, Russian dub and tracker groups (LostFilm, ColdFilm, ViruseProject, Ultradox and others) and any Cyrillic letter in a release name, plus 3D Blu-ray disc images (`3D.BluRay`, SBS, BDMV, ISO, COMPLETE BLURAY, `RARBG.com`: cli_debrid does not count an `.iso` as video and "collected" the 0 MB `RARBG.com.mp4` promo instead). It also rejects RiffTrax releases (comedians talking over the episode, with the riff track as the English default audio, so no language check catches them). And it rejects `AUDIONEW` / `NEW AUDIO` cam rips, which cli_debrid's own trash filter (PTT) does not recognize as CAM, and the unambiguous cam tags (HDCAM, HQCAM, CAMRip, HDTS, TELESYNC, TELECINE, HDTC, DVDScr, SCREENER, PDVD, C1NEM4) so a cam never depends on PTT alone. `language_code: en` alone only lowers a foreign release's score, so a cached Russian pack can still win. `[]` adds nothing |
| `CLI_DEBRID_PREFERRED_FILTER_OUT` | multi-audio penalty | list of `[pattern, weight]` pairs for cli_debrid `preferred_filter_out` on each managed scraping version, upserted by pattern on every deploy (pairs added in the UI stay). Unset uses `DEFAULT_PREFERRED_FILTER_OUT`: `-400` for MULTi/DUAL, iTA/HINDI/LATINO/VF2/TRUEFRENCH tags and the dub groups behind them, which carry English but mark a foreign track as the default. A plain English release (~640) then wins, while a title that only exists as multi-audio (~240) is still found. `Multi.Sub` is not matched. `[]` adds nothing |
| `CLI_DEBRID_FOREIGN_LANGUAGE_PENALTY` | `1000` | cli_debrid `foreign_language_penalty` on each managed scraping version, set on every deploy. With `language_weight` 3 a release tagged with another audio language (cli_debrid's own detection; subtitle tags, MULTi/DUAL/DL and the title's original language are exempt) scores about -2350, so together with `CLI_DEBRID_MINIMUM_SCRAPE_SCORE` it is dropped, not just ranked down. That matters because the Adding queue takes any cached release before any uncached one whatever its score. cli_debrid's stock value is `30` |
| `CLI_DEBRID_MINIMUM_SCRAPE_SCORE` | `1.0` | cli_debrid `Scraping.minimum_scrape_score`, set on every deploy; global, drops every result scoring below it. Real releases scored 483-953 on one estate. `0.0` turns the filter off (and with it the drop above) |
| `CLI_DEBRID_REVERSE_PARSER_DEFAULT_VERSION` | first managed version (`1080p`) | cli_debrid `Reverse Parser.default_version`, set on every deploy. Rows cli_debrid makes for files it did not scrape get `<this>**`; with the seed's empty value they were a bare `**`, which a rescrape strips to no version at all, and cli_debrid scrapes a version-less item with no filters |
| `LANGGUARD_ENABLED` | `true` | install and run `skstream-langguard` (below) every `LANGGUARD_INTERVAL` (`30min`) |
| `LANGGUARD_APPLY` | `true` | `false` makes the guard report only (journal of `skstream-langguard.service`) |
| `LANGGUARD_MAX_RESETS` | `20` | most items one guard run resets |
| `RCLONE_MOUNT_NAME` | `rclone_RD` | directory under the mount; Plex libraries live below `/mnt/debrid/<name>/` |
| `PLEX_MOVIE_LIBRARIES`, `PLEX_SHOW_LIBRARIES` | `Movies`, `TV Shows` | comma lists, for cli_debrid |
| `KOMETA_ENABLED` | `false` | `KOMETA_TIME` (`03:00`) |
| `PLEX_IMAGE`, `KOMETA_IMAGE`, `DUMB_IMAGE` | digest-pinned | override with another `@sha256` pin |
| `PLEX_RESOURCES_LIMITS_CPUS`, `PLEX_RESOURCES_LIMITS_MEMORY` | `2.00`, `3G` | |
| `KOMETA_RESOURCES_LIMITS_CPUS`, `KOMETA_RESOURCES_LIMITS_MEMORY` | `1.00`, `768M` | |
| `DUMB_MEMORY_LIMIT` | `2g` | |
| `PLEX_ENDPOINT_MODE` | `dnsrr` | `vip` or `dnsrr`; keep dnsrr while host-level containers share the overlay (see above) |
| `PLEX_EXTRA_BINDS` | `[]` | list of `{source, target}` read-only binds into Plex, e.g. `{source: /var/data/skfetch-prod/media, target: /skfetch/media}` so libraries can include skfetch folders |
| `PLEX_MODE` | `swarm` | `swarm` (Plex in the stack) or `host` (Plex as `skstream-plex.service` on the media node, needed for hardware transcoding; see "Plex hardware transcoding") |
| `PLEX_HW_TRANSCODE` | `false` | `host` mode only: pass `/dev/dri` into Plex (needs Plex Pass and a GPU on the media node) |
| `PLEX_LAN_BIND_ADDRESS` | | `host` mode, required: the media node's LAN IPv4; Plex publishes 32400 there and the Traefik route points at it |
| `TRAEFIK_DYNAMIC_DIR` | | `host` mode: Traefik file-provider directory on the managers (as in skfetch); the play writes `skstream[-env].yml` there |
| `PLEX_TRANSCODE_DIR` | `/var/data/skstream-<env>/plex/transcode` | `host` mode: host path for Plex's transcode scratch; a local disk path keeps transcode writes off NFS |
| `PLEX_RENDER_GID` | from `/dev/dri/renderD128` | `host` mode: group Plex joins to open the render node; found automatically |
| `PLEX_AUTOHEAL` | `true` | `host` mode: install `skstream-plex-autoheal.timer`, which restarts a hung Plex (see "Plex hang watchdog") |
| `PLEX_AUTOHEAL_GRACE` | `600` | seconds after a Plex start before the watchdog may restart it (start-up and database upgrades) |
| `DUMB_EXTRA_BINDS` | `[]` | list of `{source, target, read_only}` binds into the DUMB container (`read_only` default `true`), rendered as `-v source:target[:ro]` after the `/data` bind. The source file is yours to place on `MEDIA_NODE`; absolute paths without spaces or colons (the play checks). The play refuses a bind over `/cli_debrid/content_checkers/plex_watchlist.py` while `CLI_DEBRID_VERSION` pins a release: the managed Plex Home fix it once carried is upstream now |
| `CLI_DEBRID_VERSION` | `67f0603d9202d82ee47cb7a8841adfde0b7bee12` (clyde `main`, v0.9.3) | full 40-hex commit of [godver3/clyde](https://github.com/godver3/clyde) (cli_debrid's new name) that DUMB installs, as a `commit_sha` pin with `repo_name: clyde` and release and branch mode off (set in `dumb_config.json` on every deploy; a change restarts `skstream-dumb`). `''` leaves DUMB's own selection alone. Release tags are refused: every clyde release ships only a Windows PyInstaller zip, DUMB installs that asset instead of the source, finds no `main.py` and never starts cli_debrid (one estate, 2026-11-28 to 11-30, on `v0.7.81`). To upgrade, take the head of clyde `main` (`gh api repos/godver3/clyde/commits/main --jq .sha`). DUMB images up to at least 2.23.0 bake cli_debrid 0.7.23, and the container runs with `--rm`, so the pinned source is downloaded from GitHub on each start of `skstream-dumb`. A pin also sets `cli_battery.enabled: false`: cli_debrid v0.7.29 and later run CLI Battery in-process and ship no `cli_battery/main.py`, so DUMB's standalone battery service crashes and holds cli_debrid back. It also points cli_debrid's data paths (`USER_CONFIG`, `USER_LOGS`, `USER_DB_CONTENT`, `config_file`, `log_file`) at `/data/cli_debrid` directly: DUMB reinstalls the pinned source into `/cli_debrid` on every start and its `/cli_debrid/data` symlink did not survive that |
| `PLEX_OTHER_WATCHLISTS` | `[]` | list of `{username, token, display_name}`: one "Other Plex Watchlist" source per viewer, each with that viewer's own plex.tv token. `username` is the plex.tv username, or the profile title for a managed Plex Home user. Tokens are secrets: vault only (see [Viewers](#viewers-and-their-watchlists)) |
| `PLEX_FRIENDS_WATCHLIST` | `false` | add one "My Friends Plex RSS Watchlist" source fed by the owner's friends RSS feed (needs Plex Pass on the `PLEX_TOKEN` account); the play fetches the feed URL |
| `placement_constraints` | `["node.labels.skstream-media == true"]` | list; `[]` for none |
| `router_middlewares_pre`, `router_middlewares`, `tls_options` | none | Traefik router hooks |
| `PUID`, `PGID`, `TZ` | `1000`, `1000`, `UTC` | |
| `LOCAL_ROOT` | see above | |
| `FORCE_SEED` | `false` | rewrite both seeds from the vault (overwrites runtime state) |
| `networks` | skstream-prod 172.16.162.0/24 (staging .161, dev .160) | |

### PLEX_TOKEN: never the server token

`PLEX_TOKEN` must be a dedicated account token, never the server `PlexOnlineToken`
(Preferences.xml). cli_debrid and Kometa use PlexAPI, which sends
`X-Plex-Provides: controller`. plex.tv binds a token to one device, so every
watchlist poll made with the server token rewrites the SERVER's plex.tv device
record into a "controller" (named after the DUMB container, versioned as
PlexAPI). Plex apps then stop listing the server and offer "Add your media /
download Plex Media Server". A server that got into that state recovers once
nothing uses its token any more and Plex Media Server is restarted (it
re-publishes its device record).

### Minting the PLEX_TOKEN

Run the plex.tv PIN (link) flow once, as its own device, and sign in with the
Plex account that owns the server:

```
CID=$(uuidgen)
H="-H X-Plex-Client-Identifier:$CID -H X-Plex-Product:SKStream-cli_debrid -H X-Plex-Device-Name:SKStream-cli_debrid -H Accept:application/json"
curl -s -X POST $H "https://plex.tv/api/v2/pins?strong=false"   # note "id" and 4-char "code"
# open https://plex.tv/link while signed in, enter the code
curl -s $H "https://plex.tv/api/v2/pins/<id>"                    # "authToken" is PLEX_TOKEN
```

Keep the same client identifier for that device; store the token in the vault
as `skstream.PLEX_TOKEN`. The new device shows in plex.tv account devices as
"SKStream-cli_debrid" and can be revoked there without touching the server.
The seeds are written only if absent, so on an existing install also replace
the token in `dumb_config.json` (`dumb.plex_token`) and cli_debrid
`config.json` (`Plex.token`, `File Management.plex_token_for_symlink`), or
redeploy once with `FORCE_SEED: true`.

### Real-Debrid limits worth knowing

- RD removed its instant-availability API, so cli_debrid cannot tell cached
  from uncached ahead of time. With uncached handling `None` and hybrid mode
  off, older shows are blacklisted wholesale because nothing is known to be
  cached. Hybrid mode (default on) takes a cached release if there is one and
  otherwise the best uncached release.
- A release RD reports as 100% downloaded can still be DMCA-blocked: unrestrict
  fails with HTTP 451 `infringing_file`. cli_debrid cannot see this before it
  adds the torrent; the item fails and is retried with another release.

## Deploy

```
ansible-playbook optional/skstream/deploy_skstream-prod.yml -l <managers> -e target_manager_group=<managers>
```

## Viewers and their watchlists

Every viewer's watchlist feeds cli_debrid the same way the owner's does, once it
is a content source. Which kind depends on the account:

- **Managed Plex Home profile** (a kid's profile, no plex.tv login of its own):
  an entry in `PLEX_OTHER_WATCHLISTS` with the profile title as `username` and
  the profile's own plex.tv token. The owner can mint it: cli_debrid's
  Settings, "Collect User Tokens", or plexapi
  `MyPlexAccount(token=OWNER).switchHomeUser(title).authenticationToken`.
- **Friend** (their own plex.tv account, the server shared with them): the
  owner cannot mint their token. `PLEX_FRIENDS_WATCHLIST: true` covers every
  friend at once through the owner's friends RSS feed, as long as the friend's
  watchlist privacy lets friends see it. A friend who hands over their own
  token can go in `PLEX_OTHER_WATCHLISTS` instead.

The seeds are written once, so these do not live in the seed: every deploy
runs `skstream-converge` on `MEDIA_NODE`, which upserts exactly these sources
(matched by type and username), their check period
(`WATCHLIST_CHECK_MINUTES`) and the `CLI_DEBRID_VERSION` pin. It never removes
or edits a source it did not create, and prints only what changed. When only
sources changed it restarts cli_debrid alone through DUMB's API, so the rclone
mount Plex reads stays up.

Library access is plex.tv account state, not deploy state: give a new viewer
the same libraries and Downloads as the others in Plex (Settings, Manage
Library Access) or with plexapi `updateFriend(user, server,
sections=server.library.sections())`.

## Audio language

Release names cannot show what is inside a file: an untagged Spanish dub
scores like an English release, and a MULTi or iTA-ENG release carries English
but marks a foreign track as its default. Plex plays the default for any
viewer without a preferred audio language, which includes every friend
account (their language settings live in their own plex.tv account). On one estate in
2026-11 that was ~1150 files, ~60 with no English audio at all.

`skstream-langguard` (a systemd timer on `MEDIA_NODE`, running inside
`skstream-dumb`) reads the tracks Plex indexed for items added since its last
run and enforces one rule: **English audio, unless the audio is the title's
original language and there are English subtitles** (Parasite in Korean is
fine, a Hebrew dub of Minions is not). It

- selects the English track (and drops a foreign forced subtitle) for the
  owner and every user the server is shared with, the per-user choice Plex
  stores on this server. A newly shared user gets every mixed-audio item once.
- resets a cli_debrid item that breaks the rule to Wanted (the rescrape
  route's SQL, so the old release is skipped), deletes its Real-Debrid torrent
  when no other collected item uses it, and removes the Plex media entry, so
  cli_debrid fetches another release. A blank or `**` version (rows cli_debrid's
  Plex sync made) is set to `1080p` on the way, since cli_debrid scrapes a
  version-less item with no filters at all.
- only reports untagged audio, titles whose original language cli_debrid does
  not know, files cli_debrid does not manage, and items it already reset three
  times.

Run it by hand on the media node: `systemctl start skstream-langguard` and
`journalctl -u skstream-langguard`, or for a report of the whole library
`skstream-langguard-run skstream-dumb 1000:1000 "<plex config>/Library/Application Support/Plex Media Server/Preferences.xml" --full`
(no `--apply`, changes nothing).

## Plex hardware transcoding

A swarm service cannot get a device, so swarm Plex cannot open `/dev/dri` and
transcodes on the CPU only. `PLEX_MODE: host` moves Plex out of the stack into
`skstream-plex.service` on the media node, the same pattern as
`skstream-dumb.service`:

- it joins the `skstream-<env>` overlay with the alias `plex`, so DUMB, Kometa
  and the zurg hook keep calling `http://plex:32400`;
- it publishes 32400 on `PLEX_LAN_BIND_ADDRESS` only, and Traefik reaches it
  through a file-provider route (`TRAEFIK_DYNAMIC_DIR`) with the same host,
  TLS options and middlewares as the swarm labels (middlewares must be `@file`);
- it never starts beside a swarm Plex task: the deploy removes the swarm
  service first (`--prune`), and the unit waits until no swarm Plex task runs
  on the node. Going back to `swarm` stops and disables the unit and removes
  the file route before the stack deploy.

With `PLEX_HW_TRANSCODE: true` the unit adds `--device /dev/dri` and the render
group. Turn on "Use hardware acceleration when available" in Plex
(Settings > Transcoder) once. On a Proxmox VM the GPU has to be passed through
first (`hostpci0`), and the VM CPU type should be `host` so software
transcodes get AVX2. Passthrough pins all of the VM's RAM on the host.

## Plex hang watchdog

Plex can hang with the process still running: every request stays open, nothing
answers, and clients show the server with no libraries (2026-12-19). Docker marks
the container unhealthy but never restarts it, and the unit's `Restart=always`
only fires when the process exits. In `host` mode `skstream-plex-autoheal.timer`
checks every minute and restarts `skstream-plex.service` only when the container
has been up longer than `PLEX_AUTOHEAL_GRACE`, Docker says `unhealthy` (about two
minutes of failed probes), and a 30 s `/identity` probe inside the container
fails too. Before it restarts it copies the Plex server log to
`/var/data/skstream-<env>/plex/hang-logs/` (newest 5 kept), since the hang is gone
after the restart. `journalctl -u skstream-plex-autoheal` shows each decision.
Swarm mode has no watchdog: a swarm Plex is handled by the swarm.

## Using it

Plex libraries: add `/mnt/debrid/<RCLONE_MOUNT_NAME>/...` folders for the
debrid side and, with `PLEX_EXTRA_BINDS`, the extra mount (for skfetch:
`/skfetch/media/tv`, `/movies`, `/music`). Create a Music library too
before wiring Lidarr: Lidarr refuses a Plex connection until one exists.

Add a movie or show to the Plex watchlist (Plex app or web: Discover, then
"+ Watchlist"). cli_debrid polls the watchlist, finds a cached 1080p release,
adds it to Real-Debrid, and the zurg hook makes Plex scan it in. Cached titles
usually appear within minutes. A whole show pulls every episode unless
`CUTOFF_DATE` limits it.

## API router (raw status codes for machine traffic)

The router chain usually ends in `error-pages@file`, which replaces any backend 4xx/5xx with an HTML page and
replays the original method there, so API clients never see the app's own status or JSON error. `skstream[-env]-api` carries the
machine paths (every path except the Plex web UI `/web` (rendered when `router_middlewares` is set)) through the same chain with each error-pages-bearing chain swapped for its
no-error-pages form; anything else in the chain (CrowdSec, SSO, custom middlewares) is kept. Vault key
`API_MIDDLEWARES` replaces the derived chain whole. `default-no-error-pages@file` carries CrowdSec (when the edge has
`CROWDSEC_ENABLED`) but not `default@file`'s optional IP allowlist: set `API_MIDDLEWARES` if the main chain relies on it. See "API routers" in
`docs/v1-service-catalog.md`.
