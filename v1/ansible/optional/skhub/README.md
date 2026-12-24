# skhub (Nextcloud)

Nextcloud plus its supporting services (MariaDB, Redis, ClamAV, cron,
notify_push, whiteboard, imaginary, and optional Collabora / Talk HPB) on
Docker Swarm.

## Storage backend

`skhub.storage_backend` controls where Nextcloud's file data lives:

| Value | Behaviour |
|---|---|
| unset / `local` (default) | Files live on `/var/data/skhub-<env>/data`, this instance's shared filesystem (NFS), matching production. No extra vault keys needed. |
| `s3` | Nextcloud's primary storage is an external S3-compatible object store you point at yourself: `skhub.s3_host`, `skhub.s3_access_key`, `skhub.s3_secret_key`, plus optional `skhub.s3_bucket_name` / `s3_port` / `s3_ssl` / `s3_usepath_style` / `s3_autocreate`. |
| `skstor` | A shortcut for `s3` against this cluster's own in-cluster [skstor](../skstor/README.md) (Garage) service. Host/port/region default to the in-cluster service (`skstor-<env>-garage`, port `3900`, no TLS, region `garage`) and this stack joins the `skstor-<env>` overlay network automatically. You still need `skhub.s3_access_key` / `skhub.s3_secret_key` from skstor's own one-time `garage key create` / `garage bucket allow` bootstrap (see skstor's README). |

**skstor must already be deployed** before you deploy skhub with
`storage_backend: skstor` -- its overlay network and Garage service have to
exist for skhub's compose to join them and reach it.

**Switching an existing instance is not supported by this playbook.**
Nextcloud reads `OBJECTSTORE_S3_*` only on first install (`occ` bootstrap);
changing `skhub.storage_backend` on a running instance does not migrate
already-uploaded files and will not be picked up without Nextcloud's own
`occ files:transfer-ownership`-style S3 migration tooling, which this
framework does not run. Set the backend before the first deploy of a new
instance.

## Minimal example: skhub with skstor as primary storage

```yaml
# skhub vault, in addition to the usual nextcloud_admin_*/mysql_* keys
skhub:
  storage_backend: skstor
  s3_access_key: "<from garage key create>"
  s3_secret_key: "<from garage key create>"
  # s3_bucket_name, s3_host, s3_port, s3_ssl, s3_usepath_style, s3_region
  # all default correctly for the in-cluster skstor service; override only
  # if you renamed the bucket or moved skstor off its defaults.
```

## Nextcloud image

### Optional PHP-FPM mode and performance tuning

`PHP_MODE` defaults to `apache`. FPM requires the official `-fpm` image and a
separate web server with access to the same `/var/www/html` tree. It adds a
container and shared read-only webroot mounts, so it is a measured option, not
a promised speedup. Reports vary by workload and configuration. PHP-FPM can
improve concurrency when Apache prefork workers otherwise tie up memory, but
PROPFIND latency can instead be dominated by storage, database queries, or the
PHP work itself.

References: [Nextcloud server tuning](https://docs.nextcloud.com/server/stable/admin_manual/installation/server_tuning.html),
[PHP-FPM pool guidance](https://docs.nextcloud.com/server/stable/admin_manual/installation/source_installation.html#php-fpm-configuration),
[Nextcloud nginx configuration](https://docs.nextcloud.com/server/stable/admin_manual/installation/nginx.html),
[Nextcloud caching](https://docs.nextcloud.com/server/stable/admin_manual/configuration_server/caching_configuration.html),
[official Docker image FPM instructions](https://github.com/nextcloud/docker/blob/master/README.md#using-the-fpm-image).

The default FPM image is `nextcloud:35.0.2-fpm@sha256:a04e3bb8df30769a5edbb01434893d3873a11e6e42a53b984c06e27944a014c2`, the Docker Hub multi-platform index for the same 35.0.2 release as the Apache default. Nginx is pinned to `nginx:1.31.11-alpine@sha256:25a0ee122bb000ec1286aa01f6dd34c8e01fb1a2c730e723398c513093cdc2c8`. Verify current metadata at the [Nextcloud 35.0.2 FPM tag](https://hub.docker.com/layers/library/nextcloud/35.0.2-fpm/images/sha256-630f9f587d2127c2046ad436c794668d1e83617eabdb5b8e593aa4e434ad141a) and [nginx 1.31.11 Alpine tag](https://hub.docker.com/_/nginx/tags?name=1.31.11-alpine).

The upstream nginx example must be adapted to the deployment: match unlimited
uploads (`client_max_body_size 0`) and the existing 7200 second timeout, keep
the `.well-known` DAV redirects, and serve `.mjs` as JavaScript. The web server
and PHP container need the same code and custom apps. Keep notify_push on the
application network and preserve `/push` routing; Talk HPB uses its own
`/standalone-signaling` route. Both require end-to-end checks after changing
the frontend.

The FPM pool should use `pm = dynamic`; set `pm.max_children` from the PHP
container memory budget divided by measured peak worker RSS, then choose
`pm.start_servers`, `pm.min_spare_servers` and `pm.max_spare_servers` to fit
traffic. `pm.max_requests` can recycle workers. `clear_env = no` is needed when
the application expects environment variables. OPcache caches compiled PHP;
size `memory_consumption` and `interned_strings_buffer` against actual use and
choose `revalidate_freq` with awareness that larger values delay code changes.
JIT is not recommended for production by Nextcloud's tuning guidance.

For either mode, APCu is the local cache, Redis is the distributed cache and
transactional file-locking backend, and OPcache is important for PHP bytecode.
In Apache mode, tune prefork `MaxRequestWorkers` to available memory and worker
RSS so Apache does not exhaust its container limit. Compare modes with the
same authenticated WebDAV request and load. Keep auth in a local curl config
file outside the repo, then loop a PROPFIND and record its response start time:

```sh
for i in $(seq 1 10); do
  curl --config "$CURL_CONFIG" --silent --output /dev/null \
    --write-out '%{time_starttransfer}\n' --request PROPFIND \
    --header 'Depth: 1' \
    'https://cloud.example.com/remote.php/dav/files/USER/'
done
```

Compare a median over repeated requests after warm-up, along with CPU, memory,
and error rates. Roll back by setting `PHP_MODE: apache` and redeploying.

Community performance reports are mixed: some Nextcloud users report gains
after moving to FPM, while others report no improvement. These are workload
reports, not controlled results for this stack, so compare the same request
before and after the switch. See [a Nextcloud FPM migration discussion](https://www.reddit.com/r/NextCloud/comments/1pkpvwv/migrate_nextcould_from_apache_to_phpfpm_container/)
and [a report with no improvement](https://www.reddit.com/r/NextCloud/comments/1sxa2ca/trying_to_improve_my_transfer_rates/).

| Key | Default | Meaning |
|---|---|---|
| `NEXTCLOUD_IMAGE` | `nextcloud:35.0.2@sha256:786c102155d2717ba0f53a62b3fdd7a1354edc48e800b94dbe32294d9a5752a2` | Image shared by `nextcloud`, `cron`, `webhook-worker` and `notify_push` in Apache mode. Pin a digest (`nextcloud:<ver>@sha256:...`). Nextcloud upgrades are one-way and one major at a time (the deploy refuses a skipped major or a downgrade before touching the stack, see "Upgrading Nextcloud"): once an instance runs a newer Nextcloud, keep this set, because deploying an older image makes the entrypoint refuse to start (downgrade) and the service crash-loops. |
| `NEXTCLOUD_MEMORY_LIMIT` / `NEXTCLOUD_MEMORY_RESERVATION` | `2G` / `512M` | Nextcloud container memory limit and reservation. `CRON_MEMORY_LIMIT` / `CRON_MEMORY_RESERVATION` default to `1G` / `256M` for cron. Override these in the instance vault as needed. |
| `PHP_MODE` | `apache` | Select `apache` or `fpm`. FPM moves the Traefik routes to nginx and keeps cron, webhook worker and notify_push on the matching FPM image. The web and PHP services share the same code tree. |
| `NEXTCLOUD_FPM_IMAGE` | `nextcloud:35.0.2-fpm@sha256:a04e3bb8df30769a5edbb01434893d3873a11e6e42a53b984c06e27944a014c2` | Version-matched FPM variant, used for Nextcloud, cron, webhook worker and notify_push when `PHP_MODE: fpm`. Pin a matching `-fpm` tag and digest for upgrades. |
| `NGINX_IMAGE` | `nginx:1.31.11-alpine@sha256:25a0ee122bb000ec1286aa01f6dd34c8e01fb1a2c730e723398c513093cdc2c8` | Digest-pinned frontend image used only in FPM mode. |
| `FPM_MEMORY_LIMIT_MB` | `2048` | FPM service memory limit in MiB. The default pool leaves 512 MiB for overhead and divides the rest by `FPM_WORKER_MEMORY_MB` to derive `pm.max_children`. Measure worker RSS and tune accordingly. |
| `FPM_WORKER_MEMORY_MB` | `160` | Estimated per-child memory used to derive default `pm.max_children`. |
| `FPM_MAX_CHILDREN` | derived | Explicitly override pool `pm.max_children`. The default is derived from the PHP memory limit and worker estimate. |
| `FPM_START_SERVERS` | `2` | Initial dynamic FPM children, capped at `pm.max_children`. |
| `FPM_MIN_SPARE_SERVERS` | `1` | Minimum idle dynamic FPM children, capped at `pm.max_children`. |
| `FPM_MAX_SPARE_SERVERS` | `4` | Maximum idle dynamic FPM children, capped at `pm.max_children`. |
| `FPM_MAX_REQUESTS` | `500` | Requests handled per FPM child before it is recycled. |
| `PHP_OPCACHE_MEMORY_CONSUMPTION` | `256` | OPcache shared memory in MiB, also set in the generated environment file. |
| `PHP_OPCACHE_INTERNED_STRINGS_BUFFER` | `64` | OPcache interned strings memory in MiB. |
| `PHP_OPCACHE_REVALIDATE_FREQ` | `2` | Seconds between timestamp checks for PHP code changes. Larger values can delay code/config changes from taking effect. |
| `PHP_APCU_SHM_SIZE` | `32M` | APCu local cache shared memory. |
| `APACHE_MPM_SERVER_LIMIT` | `256` | Apache prefork `ServerLimit`, used only when any Apache MPM tuning key is explicitly set. |
| `APACHE_MPM_MAX_REQUEST_WORKERS` | `150` | Apache prefork `MaxRequestWorkers`, the upstream default. |
| `APACHE_MPM_MAX_CONNECTIONS_PER_CHILD` | `0` | Apache prefork `MaxConnectionsPerChild`, the upstream default meaning no limit. |
| `TALK_HPB_IMAGE` | `ghcr.io/nextcloud-releases/aio-talk:latest@sha256:831a08f9772d188e65aee2fb59ef3785d3567a1fe2fb65f0e6fd2c17a16ffc87` (v2.26.3; before: `aio-talk:20260122_105751`, whose `start.sh` ignores `TURN_DOMAIN` and writes no TURN server into `janus.jcfg`, so Janus offered only its container address and calls outside the LAN failed ICE) | Image for `talk-hpb` (with `enable_talk_hpb`). Pin a digest (`ghcr.io/nextcloud-releases/aio-talk:<tag>@sha256:...`). Set it to keep a newer aio-talk (newer signaling server) an instance already runs: unset, the next deploy puts talk-hpb back on the default. With `TALK_TURN_RELAY_IPV4` set, the relay command runs `TALK_HPB_CMD` (default `supervisord -c /supervisord.conf`, the default image's CMD); a newer aio-talk that runs dinit needs `TALK_HPB_CMD` set to its own CMD. |
| `TALK_HPB_CMD` | follows the image: `[dinit, --system, --container, nats-server, eturnal, janus, signaling]` for the default digest (unset, or `TALK_HPB_IMAGE` pinned to it); `[supervisord, -c, /supervisord.conf]` (the pre-v2.26.3 default) for any other pinned image | A list: the command the TURN relay wrapper execs after rewriting `relay_ipv4_addr` (only with `TALK_TURN_RELAY_IPV4`). Set it to the `TALK_HPB_IMAGE`'s own CMD (`docker image inspect -f '{{json .Config.Cmd}}'`), e.g. `[dinit, --system, --container, nats-server, eturnal, janus, signaling]` for aio-talk images that dropped supervisord. If its first word is not in the image the container exits 127 with a message naming this knob. |
| `MARIADB_IMAGE` | `mariadb:12.3.4@sha256:b34e1f2b9d369e43e98f3345357ad009bbbe05ccba97c83f1ee616b6f614d021` | Image for `db` and `db-backup`. Tracks the newest MariaDB LTS that Nextcloud supports (12.3; Nextcloud 35 supports 10.11, 11.4, 11.8 and 12.3). Do NOT use a rolling release such as 13.x: Nextcloud does not support it. The env file sets `MARIADB_AUTO_UPGRADE=1`, so an older datadir is upgraded in place on first start (a system-tables backup is written to the datadir first); there is no downgrade. To keep an older major, pin this to a build of it (for example a `mariadb:10.11.x` or `mariadb:11.8.x` reference). |

### Upgrading Nextcloud

The default is Nextcloud 35.0.2 (PHP 8.5.12, which carries the PHP2Shell fixes
CVE-2026-109618 and CVE-2026-109619 that 31.0.14 with PHP 8.3.30 lacks). An
instance that relied on the old default is on 31 (or whatever it pinned) and
**cannot jump to 35**: the image entrypoint, and the Nextcloud updater, upgrade
one major at a time (35 accepts an upgrade from 34 only) and refuse a downgrade.
The deploy therefore runs `tasks/major_upgrade_guard.yml` before the stack
deploy: it reads the installed major from `html/version.php` and fails the play
with a message when the image to deploy is more than one major ahead or behind.
The running stack is left alone. A fresh install (no `version.php`) and an
image tag without a leading major (`latest`) are not checked.

With Apache's prefork MPM and mod_php, each worker can use 30 to 100 MB of
resident memory. Size `NEXTCLOUD_MEMORY_LIMIT` to cover at least
`MaxRequestWorkers * per-worker RSS`, plus Apache and other process overhead.
If the cgroup limit is too low, workers thrash at the limit: `memory.events`
`max` rises, PSI stalls, the healthcheck can fail, and Swarm can kill the task
with exit 137. Check worker RSS under representative load before changing the
limit.

To move an instance from 31 to 35, deploy each step with `NEXTCLOUD_IMAGE` in
the instance vault, checking the admin overview between steps:

| Step | `NEXTCLOUD_IMAGE` |
|---|---|
| 31 to 32 | `nextcloud:32.0.15@sha256:68feaa8992524ac26b4c00194b81c1ae6dc8e9f412ac82de0c5f4d4a2ee4bbcd` |
| 32 to 33 | `nextcloud:33.0.10@sha256:81cb09055a20142521a267cea2bc27e6a81a065871c70850d209f08803567dbc` |
| 33 to 34 | `nextcloud:34.0.5@sha256:d8ad0b77c863611b9fab6e72a82a5d35fbcb218b660f9f20fec9941a50806281` |
| 34 to 35 | the framework default (unset `NEXTCLOUD_IMAGE`), or the digest in the table above |

An instance already on 34 only needs the last step. Back up the database and the
code tree (`html`, `custom_apps`, `config`) first; a failed upgrade cannot be
rolled back by redeploying the old image (downgrade is refused), only by
restoring those backups. Expect the site to be down for the upgrade (maintenance
mode while the entrypoint copies the new code and runs `occ upgrade`): a few
minutes, longer on a large database or slow NFS.

After the stack is up, `tasks/post_upgrade.yml` runs: `occ upgrade` only if
`occ status` still reports `needsDbUpgrade` (a safety net, the entrypoint
normally did it), `occ app:update --all` on a run that crossed a major, and
`occ db:add-missing-columns` plus `db:add-missing-primary-keys`; the existing
`db:add-missing-indices` and `maintenance:repair --include-expensive` steps
follow. All of them are no-ops on a converged instance.

Compatibility checked for 35 (app store and image, 2026-11): MariaDB 10.11 is
still supported (10.11, 11.4, 11.8, 12.3), so `MARIADB_IMAGE` stays; PHP is
bundled in the image (8.3 to 8.5 supported, the image ships 8.5.12). The
Nextcloud apps the deploy enables all have 35 releases: `notify_push` 1.4.2,
`whiteboard` 2.1.3 (matches the default `WHITEBOARD_IMAGE` v2.1.3),
`spreed` 25.0.7, `richdocuments` 12.0.1, `recognize` 13.2.0,
`files_antivirus` 6.5.0. `aio-imaginary` is a stateless image-preview service
with no Nextcloud version coupling. Keep `WHITEBOARD_IMAGE` in step with the
installed `whiteboard` app, and keep the notify_push binary in
`custom_apps/notify_push/bin` matching the app version (the deploy re-fetches it
when missing or not an ELF executable).

| `backup_time` | unset | `db-backup` fixed daily run time, 24-hour `HH:MM` (e.g. `03:00`). Unset: today's behavior (2m startup delay, then dump/prune/sleep `backup_frequency` forever), byte-identical render. Set: `db-backup` instead sleeps until the next occurrence of this wall-clock time in `backup_tz`, dumps, repeats (DST-correct, recomputed every loop); `backup_frequency` is then unused. Rejected at render time if not `HH:MM`. |
| `backup_tz` | `UTC` | IANA time zone (e.g. `America/New_York`) `backup_time` is interpreted in. Only used with `backup_time` set. Rejected at render time if not a zone the control node's `/usr/share/zoneinfo` knows. |
| `first_install_wait_seconds` | `1800` | Seconds the ansible deploy waits for a slow first Nextcloud install (entrypoint copy + first DB install), and ALSO the Docker healthcheck's `start_period` for `nextcloud` (same budget, same knob): without this tie-in, Swarm's health-triggered `restart_policy` could kill and restart the container before it finishes, resetting progress every time and potentially never converging on a slow/busy host. Raise it for a known-slow environment (NFS, a loaded hypervisor); the ansible wait announces the budget before waiting so a long wait is not mistaken for a hang. |
| `notify_push_selftest_fatal` | `true` | The deploy runs `occ notify_push:self-test` after setting the push endpoint and stops when it fails (a push server that cannot reach Nextcloud, or is not a trusted proxy, leaves every client without live updates while the site looks fine). The test needs the Nextcloud container to reach `https://<public host>/push`; if the public name resolves to a node without Traefik, set `INTERNAL_INGRESS_IP` rather than this. `false` runs the test and only prints a warning, for a hub that cannot reach its own public name yet. |
| `REDIS_IMAGE` | `redis:8.10.2-alpine@sha256:3811787313eba226a2ef38658c6ccb91cd5e110edc89c37767de373120a0e5a0` | Image for `redis`. Stays on the 8.x line for the same reason as `MARIADB_IMAGE`. |
| `CLAMAV_IMAGE` | `clamav/clamav:latest@sha256:ebec5bc138401b36ae987caa1a3fa3c3b2a21ed3d51f0bfa5852825e663e67b0` | Image for `clamav`. Stateless (signature database only), so tracking upstream `latest` and re-pinning the digest here is fine. |
| `COLLABORA_IMAGE` | `collabora/code:26.04.5.1.1@sha256:bb8f3c9c5c9016045f25fccb5f0649be94469ebc7c7cc379f3576e470cccf33d` | Image for `collabora` (with `enable_collabora`). Stateless; tracking upstream `latest` is fine. |
| `WHITEBOARD_IMAGE` | `ghcr.io/nextcloud-releases/whiteboard:v2.1.3@sha256:7707215ccdec3e6ec9868e6fa8ecbc60512542fac50e716848ab347d5f440d30` | Image for `whiteboard`. Keep this in step with the installed `whiteboard` Nextcloud app version (`occ app:list`): the v2.0.0 backend speaks a different protocol/auth handshake than v1.x and an instance whose app is already on 2.x will not work correctly against an older backend. |
| `IMAGINARY_IMAGE` | `nextcloud/aio-imaginary:latest@sha256:15d3b439849a675d7b646db6796654ae238dd9c84ea089258d19c2fa69999cdf` | Image for `imaginary`. Stateless; tracking upstream `latest` is fine. |

## ClamAV tuning

The `clamav/clamav` image has no env var for `clamd.conf`'s `MaxThreads`,
`StreamMaxLength`, `MaxScanSize` or `ConcurrentDatabaseReload` (only
`CLAMAV_NO_CLAMD`/`CLAMAV_NO_FRESHCLAMD`/`CLAMAV_NO_MILTERD`/
`CLAMD_STARTUP_TIMEOUT`/`FRESHCLAM_CHECKS` are env vars); the documented way to
change them is a full bind-mount over `/etc/clamav/clamd.conf`, which is what
`clamd.conf.j2` does.

Measured on a throwaway local `clamav/clamav:latest` container (not a cluster):
with the stock config (`MaxThreads` 10, `ConcurrentDatabaseReload` yes, both
compiled-in defaults), idle RSS was ~961 MiB and a forced `clamdscan --reload`
spiked to ~1.86 GiB (+94%) before settling back, because the old and new
signature database are both resident during the reload. With
`ConcurrentDatabaseReload no` (the old database is freed before the new one
loads), idle RSS was ~956 MiB (unchanged: that is mostly the resident
signature database) and the same reload never exceeded the idle baseline (it
dipped to ~240 MiB then climbed back to ~954 MiB). `MaxThreads` bounds
worst-case *concurrent*-scan memory, which an idle+reload test does not
exercise.

| Key | Default | Meaning |
|---|---|---|
| `CLAMD_MAX_THREADS` | `2` | `clamd.conf` `MaxThreads`. The image default is 10; most skhub instances only ever have Nextcloud's own `files_antivirus` app talking to this one daemon. |
| `CLAMD_STREAM_MAX_LENGTH_MB` | `25` | `clamd.conf` `StreamMaxLength` (megabytes). Also drives `files_antivirus`'s `av_stream_max_length` (see below), so the two cannot drift apart. |
| `CLAMD_MAX_SCAN_SIZE_MB` | `100` | `clamd.conf` `MaxScanSize` (megabytes). |
| `CLAMD_CONCURRENT_DATABASE_RELOAD` | `false` (renders `no`) | `clamd.conf` `ConcurrentDatabaseReload`. `true` restores the image's compiled-in default (~94% RSS spike during a database reload, measured above). |
| `CLAMAV_RESOURCES_RESERVATIONS_MEMORY` | `512M` | `clamav` service `deploy.resources.reservations.memory`. |
| `CLAMAV_RESOURCES_LIMITS_MEMORY` | `2G` | `clamav` service `deploy.resources.limits.memory`. Comfortably above the ~1.86 GiB untuned-reload peak measured above; with the tuned defaults actual usage should not exceed the ~960 MiB idle baseline. |
| `enable_files_antivirus` | `false` | When `true`, the deploy additionally sets the `files_antivirus` app's `av_max_file_size` (`FILES_ANTIVIRUS_MAX_FILE_SIZE`, default `-1` unlimited) and `av_stream_max_length` (bytes, computed from `CLAMD_STREAM_MAX_LENGTH_MB`) via `occ`. Unset/false on an instance that never installed `files_antivirus` (e.g. the clamav container is unused), so the deploy does not write appconfig rows for an app that is not there. This is in addition to the existing unconditional `av_host`/`av_port`/`av_mode` task, which always runs. |
| `FILES_ANTIVIRUS_MAX_FILE_SIZE` | `-1` | `files_antivirus` app's `av_max_file_size` (bytes, `-1` = unlimited), only applied with `enable_files_antivirus`. |

## Local code tree on a pinned node

By default the Nextcloud code tree, `/var/www/html` (about 30k files) and
`custom_apps` (about 60k files, several GB with Recognize's models), is bind
mounted from `/var/data/skhub-<env>/`, which is NFS on a typical instance.
Every request and every `occ` command stats thousands of those small files: on
one production instance `occ integrity:check-core` took 340 s and the admin
Overview setup checks timed out. Worse, **a Nextcloud image bump makes the
entrypoint rsync the whole code tree onto that mount** (`rsync --delete` of
about 700 MB of small files), which over NFS took 35 to 75 minutes per hop
while the service sat unhealthy. A `docker service update` of anything on the
service during that time recreates the task and restarts the copy. Keep the
code tree on local disk before the next upgrade.

| Key | Default | Meaning |
|---|---|---|
| `WEBROOT_LOCAL_PATH` | empty | A local directory on `APP_NODE` holding `html/` and `custom_apps/`. `nextcloud` and `cron` mount `<path>/html` and `<path>/custom_apps`, `notify_push` mounts `<path>/custom_apps` read-only. `config`, `data` and `themes` stay on `/var/data`. Empty renders exactly as before. Must be absolute, outside `/var/data`, no trailing slash. |
| `APP_NODE` | empty | Node hostname: adds `node.hostname == <APP_NODE>` to `nextcloud`, `cron` and `notify_push` only (after `placement_constraints`). Required with `WEBROOT_LOCAL_PATH`: the play stops without it, because a local tree on a floating service is an empty directory after the next reschedule, which the entrypoint treats as a fresh install. |
| `WEBROOT_NFS_SYNC` | `true` | With a local path: a systemd timer on `APP_NODE` (`skhub-<env>-webroot-sync.timer`) copies the local tree back to `/var/data/skhub-<env>/{html,custom_apps}` (`rsync --delete`, `ionice -c3`, bandwidth limited), so the shared copy stays a usable failover source and rollback path. It refuses to run when the local tree has no `html/version.php` or an empty `custom_apps`, or when the shared directories are missing (storage not mounted). `false` installs nothing (an existing timer is left alone: `systemctl disable --now` it by hand). |
| `WEBROOT_NFS_SYNC_ON_CALENDAR` | `*-*-* 03:17:00 UTC` | systemd `OnCalendar` for the sync (with up to 10 minutes of random delay, `Persistent=true`). |
| `WEBROOT_NFS_SYNC_BWLIMIT` | `20000` | rsync `--bwlimit` in KiB/s. After an image bump the first sync writes the whole new code tree to NFS. |

The deploy creates `<path>`, `<path>/html` and `<path>/custom_apps` on
`APP_NODE` (not recursive), and stops if `<path>/html/version.php` is missing
there while `/var/data/skhub-<env>/html` holds an installed Nextcloud (an
unseeded local tree). A new instance with nothing on `/var/data` deploys
straight onto local disk.

Trade-off: the three services can no longer move to another node on their
own. If `APP_NODE` dies, point `APP_NODE` at another node, seed that node from
the shared copy (step 3 below) and redeploy, or follow the rollback.

### Migrating a running instance

Plan a short maintenance window (minutes; the copy is done beforehand). Take
your usual pre-change backup (a database dump and a storage snapshot) first.

1. Pick `APP_NODE` (normally the node already running `nextcloud`) and check
   its local free space against `du -sh /var/data/skhub-<env>/{html,custom_apps}`.
2. Pre-seed while the site is up (heavy reads on shared storage: throttle it):
   ```
   install -d -m 0755 <path> && install -d -o www-data -g www-data -m 0755 <path>/html <path>/custom_apps
   ionice -c3 rsync -aHAX --numeric-ids --delete --bwlimit=40000 \
     --exclude='/data/**' --exclude='/config/**' --exclude='/custom_apps/**' --exclude='/themes/**' \
     /var/data/skhub-<env>/html/ <path>/html/
   ionice -c3 rsync -aHAX --numeric-ids --delete --bwlimit=40000 \
     /var/data/skhub-<env>/custom_apps/ <path>/custom_apps/
   ```
3. `occ maintenance:mode --on`, then scale `skhub-<env>_nextcloud`, `_cron`
   and `_notify_push` to 0 so nothing writes the tree, and run the same two
   rsyncs again (only the delta). Compare file counts and byte totals of both
   sides before going on.
4. Set `WEBROOT_LOCAL_PATH` and `APP_NODE` in the vault and deploy skhub, or,
   to change only the live services, update each one with its replicas still
   at 0. **Never `--mount-rm X` and `--mount-add ...target=X` in one
   `docker service update`**: docker drops both and the task starts on the
   image's anonymous `/var/www/html` volume. Remove in one update, add (plus
   `--constraint-add node.hostname==<APP_NODE>`) in a second.
5. Scale `nextcloud` to 1 and wait until it is healthy (`occ status`
   reports the same version: no upgrade copy runs, the tree is already in
   place), then `cron` and `notify_push`, then `occ maintenance:mode --off`.
6. Verify `status.php`, a login, WebDAV, a cron run and
   `occ notify_push:self-test`, and run the sync once by hand:
   `systemctl start skhub-<env>-webroot-sync.service`.

Rollback: `occ maintenance:mode --on`, scale the three services to 0, make
sure the shared copy is current (run the sync service if the local disk is
still readable), swap the mounts back to `/var/data/skhub-<env>/{html,custom_apps}`
and drop the hostname constraint (again in separate updates, or clear the two
keys and redeploy), scale back up and turn maintenance off.

## Client address (real IP)

Brute-force throttling, rate limits and the audit log key on the address
Nextcloud resolves for each request. Two settings decide it, both rendered
into `config/notify-push.config.php`:

| Key | Default | Purpose |
|-----|---------|---------|
| `notify_push_trusted_proxies` | the edge overlay /24s plus the hub's own overlay (`skhub-<env>`, where notify_push calls Nextcloud from) | The only sources allowed to name a client in a forwarded header. Also the default for the env `TRUSTED_PROXIES` (`trusted_proxies` overrides that one alone). Never put a whole private range here: any host in it could then make its failed logins count against someone else's address. |
| `notify_push_forwarded_for_headers` | `HTTP_X_FORWARDED_FOR`; `HTTP_CF_CONNECTING_IP` first when `CLOUDFLARED` | Headers read, in order. CF-Connecting-IP is only honest when every request comes through Cloudflare. On a directly exposed estate leave it out (and drop it at the edge with skfence `DROP_FORWARDED_HEADERS`), or any client can pick its own address. |
| `APACHE_REMOTEIP` | `false` | Apache mode only. Turns on mod_remoteip trusting X-Forwarded-For from `notify_push_trusted_proxies` only, so Apache's access log and `REMOTE_ADDR` show the client too. Every hop between client and Apache must be in that list. |
| `PHP_REDIS_SESSION_LOCK_EXPIRE` | `60` | Seconds an orphaned session lock lives. The image leaves it at 0, which means `max_execution_time` (7200 here). |
| `PHP_REDIS_SESSION_LOCK_RETRIES` / `PHP_REDIS_SESSION_LOCK_WAIT_TIME` | `750` / `20000` (µs) | A request waiting on a session lock gives up after about 15 s and goes on read-only (`lock_failure_readonly = 1`, phpredis 6.3.0+): still logged in, its own session writes dropped with a log warning. The image's `-1` spins forever, holding an Apache worker, and enough of those stop the site. |

Clients on the LAN reaching the public name through the router's hairpin NAT
all arrive as the router's address and share one brute-force budget. Resolve
the public names to the edge's LAN address (split-horizon DNS) instead; never
bypass-list the router or turn brute-force protection off.

### Check it

From a host outside the estate and from one on the LAN, send a few failed
logins, one with forged headers:

```bash
URL=https://skhub.example.com/remote.php/dav/files/realip-check/
AUTH=realip-check:not-a-password   # an account that does not exist
curl -s -o /dev/null -w '%{http_code}\n' -u "$AUTH" "$URL"
curl -s -o /dev/null -w '%{http_code}\n' -u "$AUTH" \
  -H 'X-Forwarded-For: 203.0.113.88' -H 'CF-Connecting-IP: 203.0.113.77' "$URL"
```

Then on the node running Nextcloud:

```bash
occ() { docker exec -u www-data "$(docker ps -q -f name=skhub-prod_nextcloud | head -1)" php occ "$@"; }
occ security:bruteforce:attempts <each probe host's own address>   # attempts > 0
occ security:bruteforce:attempts 203.0.113.88                       # attempts: 0
occ security:bruteforce:attempts 203.0.113.77                       # attempts: 0
occ security:bruteforce:reset <each probe host's own address>
```

Each probe must count against its own address (the LAN one too, not the
router's), and the forged ones must stay at 0.

## Public hostnames

Two keys set the public names Nextcloud and Collabora answer on:

```yaml
skhub:
  SKHUB_HOSTNAME: cloud.example.com        # the Nextcloud host users open
  COLLABORA_HOSTNAME: office.example.com   # with enable_collabora
```

| Key | Default | Used for |
|---|---|---|
| `SKHUB_HOSTNAME` | `skhub[-dev\|-staging].<base domain>` | The Traefik routers (Nextcloud, notify_push, whiteboard, Talk HPB), `OVERWRITEHOST`/`TRUSTED_DOMAINS`, notify_push's `overwritehost`, and the post-deploy settings `notify_push:setup` and notify_push `base_endpoint` (`https://<host>/push`), whiteboard `collabBackendUrl` (`wss://<host>/whiteboard`) and Talk `spreed` `signaling_servers` (`https://<host>/standalone-signaling/`). |
| `COLLABORA_HOSTNAME` | `collabora.<base domain>` | The Collabora routers, `NEXTCLOUD_RICHODOCUMENTS_CODE_URL` and the post-deploy richdocuments `wopi_url` (`https://<host>`). |

`<base domain>` is `<DOMAIN>` with `CLOUDFLARED: true` and
`<CLUSTERNAME>.<DOMAIN>` without. Before v2.26.3 the five post-deploy settings
were hardcoded to `skhub.`/`collabora.<CLUSTERNAME>.<DOMAIN>`, so on any
instance where that differed from the routers' host (`CLOUDFLARED`, a dev or
staging env, or a set key) every deploy rewrote them to names the routers do
not answer on: Talk reported the HPB as "Unknown error", and push,
whiteboard and Collabora stopped working. They now always match the routers.
The `talk-hpb` env (`NC_DOMAIN`, `TALK_HOST`) and the Collabora/whiteboard env
files still build the host from `<base domain>` only and do not read these
two keys.

## Internal routing to the public hostname

Nextcloud, its cron, `talk-hpb` and `talk-recording` call each other by the
public hostname: the HPB sends its backend requests and room pings to
`https://<host>/ocs/v2.php/apps/spreed/api/v3/signaling/backend`, Nextcloud
calls the HPB at `https://<host>/standalone-signaling/`, and the recording
server calls both. On an instance published through a CDN or a tunnel
(Cloudflare + cloudflared, for example) that name resolves to the CDN, so
each of those calls leaves the cluster and comes back through the tunnel:
extra latency, the CDN's limits, and a tunnel replica in the path of every
backend request (resets there show up as HPB "connection reset by peer" /
"incomplete OCS response" ping failures).

```yaml
skhub:
  INTERNAL_INGRESS_IP: 10.20.30.40   # the cluster's own Traefik, reachable from containers
```

| Key | Default | Meaning |
|---|---|---|
| `INTERNAL_INGRESS_IP` | unset (rendered unchanged) | An IPv4 address the containers reach the cluster's own Traefik on (443). The public skhub hostname (`SKHUB_HOSTNAME`, and also `skhub[-env].<base domain>` when that differs, the name `talk-hpb.env` builds `NC_DOMAIN`/`TALK_HOST` from) is pinned to it with `extra_hosts` in `nextcloud`, `cron`, `talk-hpb` and `talk-recording`. Nothing else changes: same URLs, same TLS name, the same certificate Traefik serves to the public. Not `0.x`, `127.x` (inside a container that is the container) or broadcast; the play refuses those. |

Pick an address that does not tie the stack to one node: a keepalived
virtual IP that follows a healthy Traefik (Traefik published in host mode
on every manager) is the intended target, or a Traefik published through
the Swarm ingress (then any node address works). Check it first from a
node: `curl --resolve <host>:443:<ip> https://<host>/status.php` must answer
200 without `-k`, or the HPB (`verify: true`) and Nextcloud will refuse the
certificate. Browsers and phones still use the public DNS name; only the
containers' own lookups change.

## Local database on a pinned node

By default `db` (MariaDB) and `redis` keep their data under
`/var/data/runtime` (shared storage, NFS on a typical instance) and float
across workers. NFS write latency there (seen as high as ~124 ms RTT on one
instance) shows up as slow `occ` capability checks and Talk HPB backend
timeouts. To keep them on local disk on one node:

```yaml
skhub:
  DATA_NODE: <node hostname>               # also an inventory host
  DB_DATA_PATH: /var/lib/skhub-<env>/db
  REDIS_DATA_PATH: /var/lib/skhub-<env>/redis
```

| Key | Default | Meaning |
|---|---|---|
| `DATA_NODE` | empty | Node hostname: adds `node.hostname == <DATA_NODE>` to `db` and `redis` only (after `placement_constraints`). Required with a local `DB_DATA_PATH`/`REDIS_DATA_PATH`: the play stops without it, because local data on a floating service is an empty database after the next reschedule. `db-backup`, `clamav`, `imaginary`, `collabora` and the app services keep floating. |
| `DB_DATA_PATH` | `/var/data/runtime/skhub-<env>/db` | MariaDB datadir (`/var/lib/mysql`). A path outside `/var/data` is local disk on `DATA_NODE`. |
| `REDIS_DATA_PATH` | `/var/data/runtime/skhub-<env>/redis` | Redis `/data`. Same rule. |

A path outside `/var/data` is created on `DATA_NODE` (not recursive, same
owner/mode as the shared-storage copy: `db` root:root 0755, `redis`
root:root 0777, since redis runs as root in the container and forks
background-save children) and the old `/var/data/runtime` path is no longer
created. Local data is not on shared storage: back it up with the node, and
keep the nightly `database-dump/` dump on shared storage as it is.

### Migrating a running instance

1. Pick `DATA_NODE` (normally the node already running `db`/`redis`) and
   check its local free space against `du -sh /var/data/runtime/skhub-<env>/{db,redis}`.
2. `occ maintenance:mode --on`, scale `db` and `redis` to 0, and wait until
   no task is running.
3. On `DATA_NODE`: `rsync -aHAX --numeric-ids /var/data/runtime/skhub-<env>/db/
   <path>/db/` (same for redis). Verify: file counts and total sizes match on
   both sides (`find <dir> | wc -l`, `du -s --apparent-size`).
4. Swap the mounts to `<path>/db` and `<path>/redis` (a `docker service
   update --mount-rm ... --mount-add ...` per service, plus `--constraint-add
   node.hostname==<DATA_NODE>`), scale back to 1, verify a db ping and
   `occ maintenance:mode --off`.
5. Rename the old NFS dirs (for example `db.STALE-moved-to-<node>-local-<date>`)
   so a future deploy from a template that still hardcodes the old path fails
   loudly (no directory to bind-mount) instead of starting on stale data, and
   leave them in place as the rollback copy. Never delete them.
6. Set the three vault keys (`DATA_NODE`, `DB_DATA_PATH`, `REDIS_DATA_PATH`)
   and deploy skhub so the next redeploy renders the same mounts instead of
   reverting them.

**WARNING:** do not switch a mount by hand with one
`docker service update --mount-rm <target> --mount-add type=bind,src=...,target=<target>`.
`--mount-rm` is applied last, so it removes BOTH the old and the new mount
for that target, and the container starts on an empty anonymous volume. Do
the `--mount-rm` and `--mount-add` in separate updates, or (better) redeploy
the stack from the template.

## Database tuning for a large hub

The defaults suit a small hub. On a large one the DB is the bottleneck:
oc_filecache grows with every file Nextcloud knows about, external mounts
included, and every PROPFIND reads it. One estate with an 8 GB DB (7.5 GB of
it oc_filecache) at the defaults spent 7 h of 45 h CPU throttled, spilled half
its temp tables to disk and returned gateway timeouts under load.

| Key | Default | Large hub example | What it does |
|---|---|---|---|
| `DB_CPU_LIMIT` | `1.0` | `4` | Swarm CPU limit for the db service |
| `DB_MEMORY_LIMIT` | `2G` | `8G` | Swarm memory limit for the db service |
| `DB_INNODB_BUFFER_POOL_SIZE` | MariaDB default | `6G` | InnoDB cache; aim for the hot part of oc_filecache. Keep 2G or more below `DB_MEMORY_LIMIT` |
| `DB_MAX_CONNECTIONS` | `500` | `200` | Size to the observed peak (`Max_used_connections`) with headroom |
| `DB_TMP_TABLE_SIZE` | `64M` | `64M` | `tmp_table_size` and `max_heap_table_size` |
| `DB_TRANSACTION_ISOLATION` | `READ-COMMITTED` | | Nextcloud's documented level |
| `DB_INNODB_LOG_FILE_SIZE` | unset | `512M` | Redo log; larger smooths write bursts |
| `DB_SLOW_QUERY_LOG` | `false` | `true` | Logs queries over `DB_LONG_QUERY_TIME` (2 s) to the datadir |

Changing any of these restarts the db task: about a minute of downtime, so
take the usual backup first and pick a quiet window.

How to tell you need it: buffer pool hit rate under 99 percent
(`1 - Innodb_buffer_pool_reads / Innodb_buffer_pool_read_requests`),
`Created_tmp_disk_tables` near `Created_tmp_tables`, `nr_throttled` climbing
in the db container's `cpu.stat`, or the db container sitting at its memory
limit.

### Large external mounts

An external mount with "check for changes" on (`filesystem_check_changes 1`,
the default) makes Nextcloud stat the backing share on every access, so one
PROPFIND on a big NFS tree turns into thousands of stat calls and DB writes.
Set it to never and rescan on a timer instead:

```bash
occ files_external:list --all
occ files_external:option <mount id> filesystem_check_changes 0
```

```yaml
skhub:
  EXTERNAL_SCAN_PATHS:
    - /<user>/files/<mount point>
  EXTERNAL_SCAN_ON_CALENDAR: "*-*-* 02:30:00 UTC"   # default
```

The deploy installs `<app>-<env>-external-scan.timer` on the app node; it runs
`occ files:scan --path=...` for each path at low I/O priority. One path per
storage is enough even when the mount is shared with several users. Files
written to the share outside Nextcloud appear after the next scan. The mount
option itself is not managed by the deploy (mounts are created by hand), so
set it once with `occ` as above.

`ACTIVITY_EXPIRE_DAYS` (for example `90`) sets `activity_expire_days`;
Nextcloud keeps 365 days by default.

## Demo files for new accounts

Nextcloud copies its demo files (the manual, sample photos, a `Templates`
folder) into every new account. To have new accounts start empty:

```yaml
skhub:
  DEMO_FILES: false
```

| Key | Default | Meaning |
|---|---|---|
| `DEMO_FILES` | `true` | `false`: the deploy sets `skeletondirectory` and `templatedirectory` to an empty string, only when they are not already empty (reports `ok` otherwise). `true`: the deploy does not touch either setting, so upstream behaviour or any value set by hand stays. |

Only accounts created after the change are affected: nothing is removed from
existing accounts, and setting it back to `true` does not restore the old
values (run `occ config:system:delete skeletondirectory` and
`occ config:system:delete templatedirectory` for that).

When the `skhub` dict lives in an encrypted vault, a plain group_vars `skhub:`
dict would replace the vault's instead of merging with it. Set the
inventory-level fallback instead, for example in the instance's
`envs/prod/group_vars/all.yml`:

```yaml
skhub_demo_files: false
```

`skhub.DEMO_FILES` wins when both are set.

## Extra bind mounts

Host directories for Nextcloud "Local" external storages (an NFS export, a
bindfs view, a cloud-drive FUSE mount on the nodes) go in the vault, never in
a `docker service update --mount-add` or a hand edit of the rendered
`skhub.yml`: every deploy re-renders the compose file from the template and
replaces the stack, so a mount that only exists on the running service is
gone after the next redeploy, and the storages that point at it break.

```yaml
skhub:
  EXTRA_MOUNTS:
    - { source: /mnt/nfs-nc/cloud, target: /mnt/cloud, propagation: rslave }
    - { source: /srv/archive, target: /mnt/archive, readonly: true }
```

| Key | Default | Meaning |
|---|---|---|
| `EXTRA_MOUNTS` | empty | List of bind mounts added to **both** `nextcloud` and `cron` (cron runs the background jobs and file scans on the same storages: a path only `nextcloud` sees makes those jobs fail). Each item: `source` (host path), `target` (path in the container, the external storage's `datadir`), optional `readonly` (boolean, default `false`), optional `propagation` (`rprivate`, `private`, `rshared`, `shared`, `rslave`, `slave`; use `rslave` when the source is itself a mount point that may be remounted, such as a FUSE or NFS mount). Empty renders exactly as before. |
| `ALLOW_MOUNT_DROP` | `false` | Lets ONE deploy drop live bind mounts the new render no longer has (see the guard below). Set it for that deploy only, then remove it. |

The play checks the list before it writes anything and stops on: a value that
is not a list of mappings, an unknown key (`read_only` instead of `readonly`
would otherwise be ignored), a relative path, whitespace, a colon or a comma
in a path, a trailing slash, a duplicate `target`, or a `target` on, under or
above `/var/www/html`, `/docker-entrypoint-hooks.d`, `/usr/local/etc/php`,
`/etc/apache2` or `/etc/localtime`. The source must exist on every node that
can run `nextcloud` or `cron` (swarm never creates a bind source: a missing
one keeps the task at 0 replicas, which is the safe failure); the role does
not create it, because an empty directory in place of an unmounted share
would hide the problem.

**Mount drift guard.** Before the compose file is rewritten, the play reads
the bind mounts of the running `skhub-<env>` services (mount fields only,
never the spec environment) and compares them with the new render. A live
bind mount whose target the new render of that service does not have stops
the play, naming each `service: target (source ...)`, before the stack is
touched. Add the mount to `EXTRA_MOUNTS`, or set `ALLOW_MOUNT_DROP: true` for
the one deploy that should drop it. The guard also runs under `--check`, so a
dry run shows it. A changed source for the same target (for example the code
tree moving to `WEBROOT_LOCAL_PATH`) is not a drop; services the render no
longer has are not judged (`docker stack deploy` does not remove them).

## Talk HPB TURN

With `skhub.enable_talk_hpb: true`, the `talk-hpb` service (aio-talk) runs
Janus, the signaling server and an eturnal TURN/STUN server on 3478 tcp+udp,
using the shared secret `skhub.turn_secret`. By default 3478 is published
through the Swarm ingress. That is enough for Talk itself (Janus, the only
peer it relays to, is in the same container), but not for callers or other
clients that need a real TURN server from outside the LAN:

- through the ingress eturnal sees the ingress SNAT address, so a STUN binding
  answers an internal `10.0.0.x` address, and a TURN client's permission for
  its own public address is refused as a private peer;
- eturnal advertises the container IP as its relay address, and the relay
  ports are not published.

Optional keys (all unset = the ingress behaviour above, rendered unchanged):

| Key | Default | Meaning |
|---|---|---|
| `TALK_TURN_PUBLISH_MODE` | `ingress` | `host` publishes 3478 tcp+udp in host mode, so eturnal sees real client addresses. |
| `TALK_HPB_PLACEMENT_CONSTRAINTS` | `placement_constraints` | talk-hpb's own placement. Required with `host`: host-mode ports open only on the node running the task, and that node is where the router must forward (for example `["node.hostname == <node>"]`). |
| `TALK_TURN_RELAY_MIN_PORT`, `TALK_TURN_RELAY_MAX_PORT` | unset | A bounded relay port range, `host` mode only, at most 200 ports, 1024-65535. Passed to eturnal as `ETURNAL_RELAY_MIN_PORT`/`ETURNAL_RELAY_MAX_PORT` and published udp in host mode. Pick it outside the node's ephemeral range (`/proc/sys/net/ipv4/ip_local_port_range`, usually 32768-60999), since every port is bound on the host. |
| `TALK_TURN_RELAY_IPV4` | unset | The address eturnal advertises for relays: the public address the router forwards to the pinned node. Needs `host` mode and a relay range. aio-talk's `start.sh` always writes the container IP, so the service command rewrites that one line of `/conf/eturnal.yml` after `start.sh` and then runs `TALK_HPB_CMD` (the image's own CMD); if the line is missing (a changed aio-talk image) the container exits with a message instead of running a TURN server that advertises the wrong address. |
| `TURN_DOMAIN` | unset (renders `{{ CLUSTERNAME }}.{{ DOMAIN }}`, same as before this knob existed) | The TURN hostname Nextcloud's `turn_servers` config advertises to clients, and `TURN_DOMAIN` in `talk-hpb.env` (the TURN host Janus hands out). To use this cluster's own eturnal from outside the LAN, set it to a DNS name that resolves to the public address the router forwards to the pinned node (not proxied by a CDN: TURN is not HTTP). For an instance whose own ingress cannot serve TURN (inbound 3478 blocked at the ISP, for example) and that instead relays Talk's TURN/STUN through another cluster's TURN server: set `TURN_DOMAIN` to that cluster's TURN hostname and `turn_secret` to its secret; `talk-hpb`'s own eturnal then runs unused. The port (3478) and `turn_secret` are unaffected by this knob. |
| `TALK_TURN_TLS_443` | `false` | `true` adds a Traefik TCP router (`HostSNI(TURN_DOMAIN)`, entrypoint `websecure`, certresolver `main`) that terminates TLS on 443 and passes plain TCP to eturnal's 3478, and appends a second `turn_servers` entry `turns:<TURN_DOMAIN>:443` (tcp), for clients whose network only allows 443. Needs `enable_talk_hpb` and `TURN_DOMAIN` set to a DNS name that reaches this cluster's Traefik on 443 (so not one proxied by a CDN). Relayed media still uses the udp relay range. |
| `TALK_STUN_SERVERS` | unset (Talk's `stun_servers` left as they are) | A list of `host:port` strings (at most 10, no scheme) the post-deploy task writes to Talk's `stun_servers`, for example `[turn.example.com:3478]` to use this cluster's own eturnal (it answers STUN on 3478) instead of a public STUN server or another cluster's. Needs `enable_talk_hpb` or `TALK_SIGNALING: internal`. |
| `TALK_FEDERATION_ENABLED` | `false` | `true` turns on Talk (spreed) federation to other Nextcloud instances over OCM (`/ocm-provider`, needs `cloud_federation_api`/`federatedfilesharing` enabled, on by default) by setting `occ config:app:set spreed federation_enabled yes`. Chat, reactions and calls (via each side's own HPB, signaling 2.0+) federate; files do not. Needs `enable_talk_hpb`. Unset/false never touches `federation_enabled` (same as before this knob existed). |
| `TALK_FEDERATION_ALLOWED_GROUPS` | `[]` (federation open to every local user, upstream's own default) | With `TALK_FEDERATION_ENABLED` true, a list of local group ids allowed to use federated Talk features (`occ config:app:set spreed federation_allowed_groups`), for example `[federation]`. Empty list is never written (upstream default applies). |

The deploy playbooks refuse an inconsistent combination before rendering.

Sizing the range: every TURN allocation holds one relay port for its
lifetime. A browser allocates per peer connection and per TURN URL (Talk
lists udp and tcp), and with the HPB each client holds one connection to
publish plus one per other participant, so a call of N clients all outside
the LAN needs up to about 2 x N x N ports: 100 ports covers about 7, 200 about
10. Each port is a host-mode mapping (iptables rules plus a `docker-proxy`
process of about 1 MB with the default userland proxy).

Router forwards (all to the pinned node's LAN address): 3478 tcp and udp, and
the relay range udp. Talk's own TURN settings (`turn` at
`skhub.<base>:3478`, set by the post-deploy task) do not change. Other
clients may use the same server with credentials minted from
`skhub.turn_secret` (TURN REST scheme: user `<expiry>:<name>`, password
base64 HMAC-SHA1).

Example:

```yaml
skhub:
  enable_talk_hpb: true
  TALK_TURN_PUBLISH_MODE: host
  TALK_HPB_PLACEMENT_CONSTRAINTS: ["node.hostname == worker3"]
  TALK_TURN_RELAY_MIN_PORT: 62000
  TALK_TURN_RELAY_MAX_PORT: 62099
  TALK_TURN_RELAY_IPV4: 203.0.113.10
```

## Talk HPB self-heal (stale capabilities)

The HPB's signaling server fetches Nextcloud's capabilities once and then
revalidates them with an ETag. If it starts while Nextcloud is not ready (the
same deploy restarted both, the Talk app was not loaded yet, maintenance
mode), it can cache an empty map and keep it: every refresh gets 304 Not
Modified. It then never sees `signaling-v3`, calls the removed
`/ocs/v2.php/apps/spreed/api/v1/signaling/backend` (404 every time), and Talk
calls fail to connect or drop. The talk-hpb log shows it:

```
capabilities.go:184: Capabilities map[] from https://<host>/ocs/v2.php/cloud/capabilities have not changed
backend_client.go:266: Could not decode OCS response body [] from https://<host>/ocs/v2.php/apps/spreed/api/v1/signaling/backend: ...
```

It does not recover by itself; restarting talk-hpb (`docker service update
--force <stack>_talk-hpb`) fixes it. With `enable_talk_hpb` the deploy does
that for you in two places:

- **At deploy time** (`tasks/talk_hpb_refresh.yml`, tag `talk-hpb-selfheal`):
  after the Talk settings are written, it waits until Nextcloud serves the
  Talk capabilities, then restarts talk-hpb unless its log already shows
  loaded capabilities (a healthy HPB with live calls is left alone). It
  checks the new task's log and retries up to three times. A failure is a
  warning, not a failed deploy.
- **Between deploys** (`tasks/talk_hpb_watchdog.yml`, script
  `src/talk-hpb-watchdog/`): a timer on the deploy's manager node runs every
  3 minutes. It restarts a talk-hpb task whose newest capabilities line in
  the last 5 minutes is a bad one, with at least 3 bad lines. It waits
  instead while Nextcloud answers 5xx or has no Talk capabilities yet, since
  a restart cannot help then. At most one restart per 15 minutes. Each
  restart goes to the journal (`journalctl -t skhub-talk-hpb-watchdog`).

| Var | Default | Meaning |
|---|---|---|
| `TALK_HPB_WATCHDOG` | `true` | `false` removes the watchdog from the manager |
| `TALK_HPB_WATCHDOG_COOLDOWN_S` | `900` | minimum seconds between two restarts of one service |
| `TALK_HPB_WATCHDOG_ALERT_CMD` | empty | executable on the manager, called with one message argument per restart (for example a wrapper around your alert sender) |

## Talk without the HPB

`TALK_SIGNALING: internal` (with `enable_talk_hpb` false) runs Talk on its
built-in signaling and points its TURN/STUN at an external server, typically
the cluster's skmesh coturn (skmesh README "Bundled coturn"). The post-deploy
task removes `signaling_servers` (a stale entry from an earlier or a removed
HPB makes every call and room event fail with "Failed to send message to
signaling server") and writes `turn_servers` and, when set, `stun_servers`.

| Key | Default | Meaning |
|---|---|---|
| `TALK_SIGNALING` | unset (nothing written, as before) | `internal`: the mode above. |
| `TURN_DOMAIN` | required here | The TURN server's DNS name, e.g. `turn.<base>`. |
| `turn_secret` | required here (32+ characters) | The TURN server's shared secret (skmesh `TURN_SECRET` for the bundled coturn). |
| `TALK_TURNS_PORT` | unset | Adds `turns:<TURN_DOMAIN>:<port>` (tcp), e.g. `5349`, for networks that allow only TLS. |
| `TALK_STUN_SERVERS` | unset | `host:port` list for `stun_servers`, e.g. `[turn.<base>:3478]`. |

Internal signaling suits small calls (every participant sends to every
other); for larger ones, use the HPB.

## Talk HPB with an external TURN

`TALK_TURN_EXTERNAL: true` (with `enable_talk_hpb` true) keeps the HPB
(signaling, Janus) and leaves TURN to the server at `TURN_DOMAIN`, typically
the cluster's skmesh coturn (skmesh README "Bundled coturn"). That coturn runs
on the host network and binds 3478 itself, so talk-hpb then:

- publishes no 3478 (in ingress mode the routing mesh would open it on every
  node, in host mode on talk-hpb's node: either way the bind would clash);
- runs without eturnal: the default image's command becomes
  `dinit --system --container nats-server janus signaling` (signaling needs
  only nats-server and Janus). A pinned supervisord image keeps its own
  command; its eturnal then listens only inside the container.
- gets its own healthcheck: aio-talk's `/healthcheck.sh` also probes eturnal
  (`TALK_PORT`, `eturnalctl status`), which would fail forever and make Swarm
  restart a healthy HPB about once a minute. The replacement probes the
  signaling server (port 8081 and `/api/v1/stats`) and Janus (8188) only.
  A pinned supervisord image, or a `TALK_HPB_CMD` that still starts eturnal,
  keeps the image's own check.

Janus and Talk use `TURN_DOMAIN:3478` with TURN REST credentials made from
`turn_secret`, so `turn_secret` must be the external server's shared secret
(skmesh `TURN_SECRET` for the bundled coturn).

| Key | Default | Meaning |
|---|---|---|
| `TALK_TURN_EXTERNAL` | `false` | `true`: the mode above. Needs `enable_talk_hpb`. |
| `TURN_DOMAIN` | required here | The external TURN server's DNS name, e.g. `turn.<base>`. |
| `turn_secret` | required here (32+ characters) | That server's shared secret. |
| `TALK_TURNS_PORT` | unset | Adds `turns:<TURN_DOMAIN>:<port>` (tcp), e.g. `5349` for the bundled coturn's TLS. |
| `TALK_STUN_SERVERS` | unset | `host:port` list for `stun_servers`, e.g. `[turn.<base>:3478]`. |
| `TALK_HPB_HEALTHCHECK_TEST` | unset | Replaces talk-hpb's healthcheck `test` (Docker list form) in any mode. |

Refused with it (they only shape talk-hpb's own eturnal): `TALK_TURN_TLS_443`,
`TALK_TURN_PUBLISH_MODE: host`, `TALK_TURN_RELAY_MIN_PORT`/`MAX_PORT` and
`TALK_TURN_RELAY_IPV4`.

## Webhook worker

The `webhook-worker` service runs `occ background-job:worker` for
`OCA\WebhookListeners\BackgroundJobs\WebhookCall` in a loop (same image, mounts, `extra_hosts`, placement
and user as `cron`; one replica, 128M reserved, 512M limit). Nextcloud's `webhook_listeners` app queues every
webhook delivery (for example a Windmill native trigger on `NodeWrittenEvent`) as a background job, and
without this service the delivery waits for the next `cron.php` run (5 minutes). With it the delay measured
about 4 seconds on a live instance. `cron` keeps running every 5 minutes for everything else; the worker
only picks up webhook jobs. It needs no new variables: it follows `NEXTCLOUD_IMAGE`, `APP_NODE` and the
placement constraints of the other app services. Check it with
`docker service logs skhub-<env>_webhook-worker` and the healthcheck (`background-job:worker` in
`/proc/1/cmdline`). Related: skflow README "SSO and Nextcloud integration".

## Single sign-on and user management

skhub does not ship an SSO middleware, and must not get one. Nextcloud is a token and app-password API as
much as a web app (WebDAV, CalDAV, OCS, notify_push, Talk signaling, public shares), so fronting it with
Authentik forward auth breaks every client. Sign-in goes through Nextcloud's own `user_oidc` app against
Authentik (sksso) instead. Nothing here is configured by the role yet (the `occ` steps are in
[`v1/docs/sso-nextcloud-oidc.md`](../../../docs/sso-nextcloud-oidc.md)); the Authentik side is described in the
sksso README, "SSO for skhub and skflow".

How people and passwords work once it is on (full runbook:
[`v1/docs/sso-user-management.md`](../../../docs/sso-user-management.md)):

- Passwords, MFA and active/inactive state live in Authentik only. Access to Nextcloud is membership of the
  Authentik group `app-skhub-users`.
- The ID token carries `nextcloud_uid` (attribute of that name, else the Authentik username, pinned on first
  login) and `nextcloud_groups` (Authentik groups named `nc-<name>` become Nextcloud group `<name>`). Set
  the attribute first when an existing Nextcloud account has a different uid than the person's Authentik
  username, so the login adopts the old account instead of creating a second one.
- Accounts are created or adopted at first login (`user_oidc.auto_provision` and `soft_auto_provision` true).
  Household groups follow the convention `hh-<household>` / `nc-hh-<household>`. Only groups matching the
  provider's `group-whitelist-regex` are added or removed by SSO.
- Desktop, mobile, DAV and OCS clients use Nextcloud app passwords (Settings, Security). Service accounts
  (automation, the Windmill integration) are local accounts with an app password, not SSO identities.
  Do not enable `check-bearer`.
- Removing a person: deactivate them in Authentik, then run the deprovision job
  (`v1/scripts/sso-nextcloud-deprovision.py`, dry run by default) to disable the Nextcloud account and end
  existing sessions and app passwords. Until it is scheduled, run it by hand.
- Password reset and recovery links come from Authentik. Self-service email needs Authentik SMTP (not
  configured on every instance); otherwise an admin issues a one-time link.
- Break-glass: `https://<skhub host>/login?direct=1` shows the local login form, and `occ` on the node always
  works. Keep one local admin with a vault password.
- With `user_oidc.allow_multiple_user_backends = 0`, `/login` redirects to Authentik; `1` keeps the password
  form next to the SSO button.

## Mail (SMTP)

Nextcloud only reads the image's `SMTP_*` variables (rendered into
`skhub.env`) on its FIRST install. An existing install keeps whatever
`config.php` has, so before v2.26.6 a vault change, or an instance installed
without them, never reached Nextcloud and it sent no mail. With
`skhub.smtp_enabled: true` every deploy now applies the vault values to
Nextcloud's system config after the stack is up (`tasks/mail_config.yml`):

| Vault key | Nextcloud key | Notes |
|---|---|---|
| `smtp_enabled` | | `false` or unset (default): nothing runs, nothing renders differently |
| `smtp_host` | `mail_smtphost` | required when enabled |
| `smtp_port` | `mail_smtpport` (integer) | required, 1-65535 |
| `smtp_secure` | `mail_smtpsecure` | `ssl` (implicit TLS), `tls`, or empty |
| `smtp_authtype` | `mail_smtpauthtype` | default `LOGIN` |
| `smtp_name` | `mail_smtpname` | required |
| `smtp_password` | `mail_smtppassword` | required, secret |
| `mail_from_address` | `mail_from_address` | the local part, required |
| `mail_domain` | `mail_domain` | required |

Fixed: `mail_smtpmode` and `mail_sendmailmode` = `smtp`, `mail_smtpauth` =
`true`. The settings travel to the container on stdin, never on a command
line; `files/nextcloud-mail-config.php` (run with `php -r` as
`www-data`) compares them with what `config.php` holds (the password by
sha256; a value only in the image's env-driven `smtp.config.php` does not
count, so it is written into `config.php` too) and writes only on a real
difference, through `occ config:import` on a 0600 temp file that it then
overwrites and removes. The task is `no_log` and prints key names only
(`CHANGED: ...` or `UNCHANGED`); a redeploy with matching values reports
no change. Before the first deploy on a running instance whose mail already
works, make the vault values match the live `config.php` (otherwise the
deploy replaces them). Test with **Settings > Basic settings > Send email**.

## Talk recording and local AI

Both default OFF: an instance that does not set these keys renders and
deploys exactly as before.

### Talk recording

With `skhub.TALK_RECORDING_ENABLED: true` a `talk-recording` service (the
official `ghcr.io/nextcloud-releases/aio-talk-recording` image: ffmpeg plus a
headless Firefox, about 1-2 CPU cores per active recording) joins the stack
and is registered with Talk (`occ config:app:set spreed recording_servers`).
Recordings land in the call starter's Talk folder (Talk's own default).

| Key | Default | Meaning |
|---|---|---|
| `TALK_RECORDING_ENABLED` | `false` | Adds the `talk-recording` service and registers it with Talk. |
| `TALK_RECORDING_IMAGE` | `ghcr.io/nextcloud-releases/aio-talk-recording:20261218_164617@sha256:7b9337e9834e3c926bd476e39d2845a2e271cd6981c86b0ad00c983bafb6ff3d` | Pin a digest (`docker buildx imagetools inspect ghcr.io/nextcloud-releases/aio-talk-recording:<tag>`, or the registry API). |
| `TALK_RECORDING_NODE` | none, required when enabled | Pins `talk-recording` (`node.hostname == <node>`). **Must differ from `APP_NODE`**: recording CPU must not compete with Nextcloud's own node; the deploy refuses the combination. |
| `TALK_RECORDING_SECRET` | none, required when enabled | Shared secret (vault, 32+ characters) between Nextcloud and the recording backend (`RECORDING_SECRET` on the container, `secret` in Talk's `recording_servers`). Generate with `openssl rand -base64 32`. |
| `TALK_RECORDING_CPUS_LIMIT`, `TALK_RECORDING_CPUS_RESERVATION`, `TALK_RECORDING_MEMORY_LIMIT`, `TALK_RECORDING_MEMORY_RESERVATION` | `2.0`, `1.0`, `4G`, `1G` | Swarm resources of `talk-recording` (limits and reservations; CPUs as a decimal string, memory as a Docker size such as `4G`). The recorder encodes with software ffmpeg, so the CPU limit sets the recorded frame rate: on an older-generation Xeon without AVX2 a 1080p recording at the default 2.0 CPUs records at about 2 fps. Raise `TALK_RECORDING_CPUS_LIMIT` (about 4-6 on such CPUs) on a `TALK_RECORDING_NODE` that has the cores. |
| `TALK_RECORDING_MAX_CONCURRENT` | ignored | Before v2.26.3 this set the `talk-recording` replica count (default 2). It is ignored now (the deploy prints a warning when it is set): `talk-recording` runs exactly one replica. Talk reaches the recording server through the service VIP, so with several replicas the start and the stop of one recording round-robin to different replicas, the stop fails with "Trying to stop unknown recording" and an orphaned recorder stays in the call. One recording server runs concurrent recordings itself; the image has no concurrency setting. Remove the key. |

The recording browser gets a locked Firefox policy,
`talk-recording-firefox-policies.json` (rendered into
`/var/data/config/skhub-<env>/`, bind-mounted read-only at
`/usr/lib/firefox/distribution/policies.json`), that sets
`network.dns.echconfig.enabled`, `network.dns.http3_echconfig.enabled` and
`network.dns.native_https_query` to false. When the public skhub host is
Cloudflare-proxied with an HTTPS DNS record carrying `ech=`, Firefox otherwise
intermittently sends the ECH outer SNI (`cloudflare-ech.com`) to the
instance's own Traefik, gets the default certificate, and the recording fails
with `InsecureCertificate`. It is always on: harmless where no ECH record
exists.

`talk-recording` is not published externally: Nextcloud reaches it over the
`skhub-<env>` overlay network at `http://<app>-<env>_talk-recording:1234`
(the service name Swarm resolves internally, same pattern as `av_host` for
ClamAV). It also joins `cloud-public-<env>` (like `talk-hpb`), because the
container calls back out to Nextcloud and the signaling server at their
public hostname.

### Local AI (integration_openai + assistant)

With `skhub.AI_ENABLED: true` the deploy installs and enables the
`integration_openai` and `assistant` apps and points `integration_openai` at
an OpenAI-compatible gateway (built for [skgateway](https://github.com/smilinTux/skgateway),
but any compatible endpoint works) so Assistant chat, summarize, rewrite,
headline, translate and speech-to-text run against your own models instead of
OpenAI's cloud.

| Key | Default | Meaning |
|---|---|---|
| `AI_ENABLED` | `false` | Installs/enables `integration_openai` + `assistant` and configures the provider. |
| `AI_BASE_URL` | none, required when enabled | The gateway's OpenAI-compatible base URL (e.g. `http://gw.example:18780/v1`). Must start with `http://` or `https://`. |
| `AI_API_KEY` | none, required when enabled (vault) | The gateway consumer key for this instance. |
| `AI_TEXT_MODEL` | `sk-default` | `integration_openai` `default_completion_model_id`: a gateway **model alias**, never a literal cloud model id -- the gateway decides where it actually runs. |
| `AI_STT_MODEL` | `sk-stt` | `integration_openai` `default_stt_model_id`, same alias convention. |

Image generation and text-to-speech are out of scope here (both default on
in `integration_openai` and use hardcoded OpenAI model ids,
`gpt-image-1-mini` and `tts-1-hd`, that a local gateway does not serve), so
the deploy turns both off (`t2i_provider_enabled`, `tts_provider_enabled`).
The vision provider (`analyze_image_provider_enabled`) needs no separate
call: `integration_openai` only defaults it on while `url` is still OpenAI's
own cloud endpoint, so pointing `url` at the gateway already turns it off.

## API router (raw status codes for machine traffic)

The router chain usually ends in `error-pages@file`, which replaces any backend 4xx/5xx with an HTML page and
replays the original method there, so API clients never see the app's own status or JSON error. `skhub-api` carries the
machine paths (`/ocs/`, `/index.php/ocs/`, `/remote.php/`, `/public.php/`, `/status.php`, `/.well-known/`, `/index.php/login/v2`, `/apps/<app>/api/`) through the same chain with each error-pages-bearing chain swapped for its
no-error-pages form; anything else in the chain (CrowdSec, SSO, custom middlewares) is kept. Vault key
`API_MIDDLEWARES` replaces the derived chain whole. `default-no-error-pages@file` carries CrowdSec (when the edge has
`CROWDSEC_ENABLED`) but not `default@file`'s optional IP allowlist: set `API_MIDDLEWARES` if the main chain relies on it. See "API routers" in
`docs/v1-service-catalog.md`.

## Data directories

A deploy creates this role's data directories only when they are missing. It
never changes the owner, group or mode of an existing one, because the service
that writes it owns it after the first start. If a directory has the wrong
owner, fix it by hand once.
The play also checks after a deploy that the database user can write
`/var/lib/mysql`, and fails if it cannot (MariaDB image: `chown 999:999` the
datadir, then rerun).
