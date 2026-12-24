import pathlib
import importlib.util

import jinja2
import yaml

REPO = pathlib.Path(__file__).resolve().parents[2]
COMPOSE = REPO / "v1/ansible/optional/skhub/src/config/skhub/skhub.yml.j2"
DRIFT = REPO / "v1/ansible/optional/skhub/files/skhub_mount_drift.py"
BASE = {"CLUSTERNAME": "cluster1", "DOMAIN": "example.com"}
FPM_DEFAULT = "nextcloud:35.0.2-fpm@sha256:a04e3bb8df30769a5edbb01434893d3873a11e6e42a53b984c06e27944a014c2"
NGINX_DEFAULT = "nginx:1.31.11-alpine@sha256:25a0ee122bb000ec1286aa01f6dd34c8e01fb1a2c730e723398c513093cdc2c8"


APACHE_PRE_FEATURE_RENDER = r"""version: "3.7"

services:
  nextcloud:
    image: nextcloud:35.0.2@sha256:786c102155d2717ba0f53a62b3fdd7a1354edc48e800b94dbe32294d9a5752a2
    env_file: /var/data/config/skhub-prod/skhub.env
    networks:
      - skhub-prod
      - cloud-public-prod
    depends_on:
      - db
      - redis
    deploy:
      placement:
        constraints: []
      replicas: 1
      restart_policy:
        condition: any
        delay: 10s
      mode: replicated
      resources:
        reservations:
          memory: 512M
        limits:
          memory: 2G
      labels:
        - "traefik.enable=true"
        - "traefik.swarm.network=cloud-public-prod"
        - "traefik.http.routers.skhub-secure.rule=Host(`skhub.cluster1.example.com`)"
        - "traefik.http.routers.skhub-secure.priority=5"
        - "traefik.http.routers.skhub-secure.entrypoints=websecure"
        - "traefik.http.routers.skhub-secure.tls=true"
        - "traefik.http.routers.skhub-secure.tls.certresolver=main"
        - "traefik.http.routers.skhub-secure.service=skhub-secure"
        - "traefik.http.services.skhub-secure.loadbalancer.server.port=80"
        - "traefik.http.routers.skhub-secure.middlewares=skhub,skhub-dav"
        - "traefik.http.routers.skhub-api.rule=Host(`skhub.cluster1.example.com`) && (PathPrefix(`/ocs/`) || PathPrefix(`/ocs-provider/`) || PathPrefix(`/remote.php/`) || PathPrefix(`/public.php/`) || PathPrefix(`/index.php/ocs/`) || PathPrefix(`/index.php/login/v2`) || Path(`/status.php`) || PathPrefix(`/.well-known/`) || PathRegexp(`^/(index[.]php/)?apps/[^/]+/api/`))"
        - "traefik.http.routers.skhub-api.priority=50"
        - "traefik.http.routers.skhub-api.entrypoints=websecure"
        - "traefik.http.routers.skhub-api.tls=true"
        - "traefik.http.routers.skhub-api.tls.certresolver=main"
        - "traefik.http.routers.skhub-api.middlewares=skhub,skhub-dav"
        - "traefik.http.routers.skhub-api.service=skhub-secure"
        # STICKY SESSIONS: required for a stateful web app (Nextcloud) behind
        # more than one Traefik instance.
        - "traefik.http.services.skhub-secure.loadbalancer.sticky=true"
        - "traefik.http.services.skhub-secure.loadbalancer.sticky.cookie=true"
        - "traefik.http.services.skhub-secure.loadbalancer.sticky.cookie.name=skhub_session"
        - "traefik.http.services.skhub-secure.loadbalancer.sticky.cookie.secure=true"
        - "traefik.http.services.skhub-secure.loadbalancer.sticky.cookie.httpOnly=true"
        - "traefik.http.services.skhub-secure.loadbalancer.sticky.cookie.sameSite=strict"
        - "traefik.http.middlewares.skhub.headers.customFrameOptionsValue=SAMEORIGIN"
        - "traefik.http.middlewares.skhub.headers.framedeny=true"
        - "traefik.http.middlewares.skhub.headers.sslredirect=true"
        - "traefik.http.middlewares.skhub.headers.STSIncludeSubdomains=true"
        - "traefik.http.middlewares.skhub.headers.STSPreload=true"
        - "traefik.http.middlewares.skhub.headers.browserXSSFilter=true"
        - "traefik.http.middlewares.skhub.headers.contentTypeNosniff=true"
        - "traefik.http.middlewares.skhub.headers.STSSeconds=315360000"
        - "traefik.http.middlewares.skhub.headers.forceSTSHeader=true"
        - "traefik.http.middlewares.skhub.headers.sslProxyHeaders.X-Forwarded-Proto=https"
        # WebDAV auto-discovery: /.well-known/ca(l|rd)dav -> /remote.php/dav/
        - "traefik.http.middlewares.skhub-dav.replacepathregex.regex=^/.well-known/ca(l|rd)dav"
        - "traefik.http.middlewares.skhub-dav.replacepathregex.replacement=/remote.php/dav/"
    healthcheck:
      test: ["CMD-SHELL", "curl -sf --max-time 60 http://localhost/status.php || exit 1"]
      interval: 120s
      timeout: 90s
      retries: 3
      # Must cover the same slow-first-boot case as skhub.first_install_wait_seconds
      # (README "first-install waits"): a start_period shorter than that budget
      # lets Swarm's own health-triggered restart_policy kill and restart the
      # container (exit 137, "unhealthy") before the one-time entrypoint copy +
      # first DB install finishes, which resets its progress every time and can
      # loop forever on a slow/busy host even though the ansible wait below is
      # patient enough. Same knob, same default, so both stay in sync.
      start_period: 1800s
    volumes:
      - /var/data/skhub-prod/html:/var/www/html
      - /var/data/skhub-prod/custom_apps:/var/www/html/custom_apps
      - /var/data/skhub-prod/config:/var/www/html/config
      - /var/data/skhub-prod/data:/var/www/html/data
      - /var/data/skhub-prod/themes:/var/www/html/themes
      - /var/data/skhub-prod/app-hooks/pre-installation:/docker-entrypoint-hooks.d/pre-installation
      - /var/data/skhub-prod/app-hooks/post-installation:/docker-entrypoint-hooks.d/post-installation
      - /var/data/skhub-prod/app-hooks/pre-upgrade:/docker-entrypoint-hooks.d/pre-upgrade
      - /var/data/skhub-prod/app-hooks/post-upgrade:/docker-entrypoint-hooks.d/post-upgrade
      - /var/data/skhub-prod/app-hooks/before-starting:/docker-entrypoint-hooks.d/before-starting
      - /var/data/config/skhub-prod/php-opcache.ini:/usr/local/etc/php/conf.d/zz-opcache-custom.ini:ro
      - /var/data/config/skhub-prod/php-timeouts.ini:/usr/local/etc/php/conf.d/zz-timeouts-custom.ini:ro
      - /var/data/config/skhub-prod/php-redis-session.ini:/usr/local/etc/php/conf.d/zz-redis-session-custom.ini:ro
      - /var/data/config/skhub-prod/apache-timeout.conf:/etc/apache2/conf-enabled/timeout-custom.conf:ro
      - /etc/localtime:/etc/localtime:ro

  db:
    # MariaDB 12.x keeps a tc.log (mmap transaction coordinator log). On a clean
    # shutdown it overwrites the first magic byte with 'A' and then deletes the
    # file; the 'A' is there so that a delete that fails is not mistaken for a
    # crashed log. On an NFS datadir that delete does not always land, and the
    # next start then aborts with "Bad magic header in tc log" (crashloop, found
    # by the v2.26.20 gate). The wrapper moves aside only a log carrying that
    # closed marker (41 23 05 74). A real crashed log (fe 23 05 74) is left for
    # MariaDB's own recovery. $$ so docker stack deploy does not interpolate.
    # MYSQL_HOST=db comes from the shared skhub.env (the Nextcloud containers
    # need it). Unset here: the image's MARIADB_AUTO_UPGRADE step runs
    # mariadb-upgrade against a socket-only temporary server, and its client
    # honours MYSQL_HOST, so an older datadir crash-looped on "Can't connect to
    # server on 'db'" / "Upgrade failed" (#438).
    entrypoint:
      - /bin/sh
      - -c
      - >-
        unset MYSQL_HOST;
        f=/var/lib/mysql/tc.log;
        if [ -f "$$f" ] && [ "$$(head -c 4 "$$f" | od -An -tx1 | tr -d ' \n')" = 41230574 ]; then
        mv "$$f" "$$f.closed-$$(date +%Y%m%dT%H%M%S)" &&
        echo "skstacks: moved aside a tc.log MariaDB had closed but not deleted";
        fi;
        exec docker-entrypoint.sh "$$@"
      - docker-entrypoint.sh
    # Room for a slow shutdown on a busy NFS datadir.
    stop_grace_period: 120s
    image: mariadb:12.3.4@sha256:b34e1f2b9d369e43e98f3345357ad009bbbe05ccba97c83f1ee616b6f614d021
    env_file: /var/data/config/skhub-prod/skhub.env
    command:
      - --wait_timeout=28800
      - --interactive_timeout=28800
      - --max_connections=500
      # Nextcloud's documented isolation level. REPEATABLE-READ (the MariaDB
      # default) holds gap locks and makes concurrent WebDAV writers wait.
      - --transaction-isolation=READ-COMMITTED
      # In-memory temp tables. At the 16M default about half of a busy hub's
      # temp tables (filecache joins, sorts) spill to disk.
      - --tmp_table_size=64M
      - --max_heap_table_size=64M
    networks:
      - skhub-prod
    volumes:
      - /var/data/runtime/skhub-prod/db:/var/lib/mysql
    deploy:
      placement:
        constraints: []
      replicas: 1
      restart_policy:
        condition: any
        delay: 10s
      mode: replicated
      resources:
        reservations:
          memory: 256M
          cpus: '.25'
        limits:
          memory: 2G
          # A large hub's DB is CPU bound during PROPFIND bursts; at 1.0 one
          # estate spent 7 h of 45 h throttled. Raise it with the buffer pool.
          cpus: '1.0'
    healthcheck:
      test: ["CMD-SHELL", "mariadb-admin ping -h localhost -u root -p\"$$MYSQL_ROOT_PASSWORD\""]
      interval: 10s
      timeout: 5s
      retries: 5
      start_period: 40s

  db-backup:
    image: mariadb:12.3.4@sha256:b34e1f2b9d369e43e98f3345357ad009bbbe05ccba97c83f1ee616b6f614d021
    env_file: /var/data/config/skhub-prod/skhub-db-backup.env
    deploy:
      placement:
        constraints: []
      replicas: 1
      restart_policy:
        condition: any
        delay: 10s
      mode: replicated
      resources:
        reservations:
          memory: 64M
          cpus: '.05'
        limits:
          memory: 256M
          cpus: '.25'
    volumes:
      - /var/data/skhub-prod/database-dump:/dump
      - /etc/localtime:/etc/localtime:ro
    entrypoint: |
      bash -c 'bash -s <<EOF
      trap "break;exit" SIGHUP SIGINT SIGTERM
      echo "Starting database backup service..."
      sleep 2m
      while /bin/true; do
        BACKUP_FILE="/dump/dump_\$$(date +%d-%m-%Y_%H_%M_%S).sql.gz"
        if mariadb-dump -h skhub-prod_db -u "\$$MYSQL_USER" --single-transaction --quick --routines --events --all-databases 2>/dev/null | gzip -c > "\$$BACKUP_FILE"; then
          FILESIZE=\$$(stat -c%s "\$$BACKUP_FILE" 2>/dev/null || echo 0)
          if [ "\$$FILESIZE" -le 100 ]; then
            echo "\$$(date): WARNING - backup file too small, removing"
            rm -f "\$$BACKUP_FILE"
          fi
        else
          echo "\$$(date): ERROR - backup failed"
          rm -f "\$$BACKUP_FILE"
        fi
        ls -tr /dump/dump_*.sql.gz 2>/dev/null | head -n -"\$$BACKUP_NUM_KEEP" | xargs -r rm -v
        sleep "\$$BACKUP_FREQUENCY"
      done
      EOF'
    networks:
      - skhub-prod

  redis:
    image: redis:8.10.3-alpine@sha256:7958cfbb9d152f87dadfbc89f1b0b15938f0b81ff8982feb327476f4911935c3
    # notify-keyspace-events Ex: required for Nextcloud file locking.
    # timeout 0 / tcp-keepalive 300: avoid "Redis went away" on long uploads.
    command: redis-server --notify-keyspace-events Ex --appendonly yes --timeout 0 --tcp-keepalive 300
    deploy:
      placement:
        constraints: []
      replicas: 1
      restart_policy:
        condition: any
        delay: 10s
      mode: replicated
      resources:
        reservations:
          memory: 64M
          cpus: '.05'
        limits:
          memory: 256M
          cpus: '1.0'
    networks:
      - skhub-prod
    volumes:
      - /var/data/runtime/skhub-prod/redis:/data
    healthcheck:
      test: ["CMD", "redis-cli", "ping"]
      interval: 10s
      timeout: 5s
      retries: 5

  clamav:
    image: clamav/clamav:latest@sha256:45fe5149fbee5a46509c9848ef20d0c354b7b2323c9369f285939a37cf33422a
    networks:
      - skhub-prod
    volumes:
      - /var/data/runtime/skhub-prod/clamav:/var/lib/clamav
      # Overrides the image's stock clamd.conf: see clamd.conf.j2 (CLAMD_MAX_THREADS,
      # CLAMD_STREAM_MAX_LENGTH_MB, CLAMD_MAX_SCAN_SIZE_MB, CLAMD_CONCURRENT_DATABASE_RELOAD).
      # The image does not expose these via env vars, only via a full config file mount.
      - /var/data/config/skhub-prod/clamd.conf:/etc/clamav/clamd.conf:ro
    deploy:
      placement:
        constraints: []
      replicas: 1
      restart_policy:
        condition: any
        delay: 10s
      mode: replicated
      resources:
        reservations:
          memory: 512M
          cpus: '0.25'
        limits:
          memory: 2G
          cpus: '1.0'
    healthcheck:
      test: ["CMD", "clamdscan", "--ping", "3"]
      interval: 60s
      timeout: 30s
      retries: 3
      start_period: 120s

  cron:
    image: nextcloud:35.0.2@sha256:786c102155d2717ba0f53a62b3fdd7a1354edc48e800b94dbe32294d9a5752a2
    # Healthcheck probes crond itself (PID 1 is `busybox crond`), NOT log
    # freshness: at a sane loglevel a quiet instance leaves the log untouched
    # for long stretches, so a log-mtime check flaps the container.
    healthcheck:
      test: ["CMD-SHELL", "grep -q crond /proc/1/cmdline"]
      interval: 60s
      timeout: 10s
      retries: 3
      start_period: 30s
    deploy:
      placement:
        constraints: []
      replicas: 1
      restart_policy:
        condition: any
        delay: 10s
      mode: replicated
      resources:
        reservations:
          memory: 256M
        limits:
          memory: 1G
    networks:
      - skhub-prod
    volumes:
      - /var/data/skhub-prod/html:/var/www/html
      - /var/data/skhub-prod/custom_apps:/var/www/html/custom_apps
      - /var/data/skhub-prod/config:/var/www/html/config
      - /var/data/skhub-prod/data:/var/www/html/data
      - /var/data/skhub-prod/themes:/var/www/html/themes
    # Do NOT set `user: www-data` here: /cron.sh runs `busybox crond`, which
    # must start as root so it can drop privileges to www-data per crontab
    # entry, or every tick fails with "can't set groups: Operation not
    # permitted" and core/lastcron silently stops advancing.
    entrypoint: /cron.sh
    depends_on:
      - db
      - redis

  # Dedicated worker for Nextcloud webhook_listeners calls. Webhook deliveries are
  # queued as background jobs, which otherwise wait for the next 5-minute cron.php
  # tick. This worker picks only OCA\WebhookListeners\BackgroundJobs\WebhookCall jobs
  # up within about a second (Nextcloud admin manual, Background jobs, "Webhook
  # workers"). cron.php keeps running every 5 minutes for everything else.
  webhook-worker:
    image: nextcloud:35.0.2@sha256:786c102155d2717ba0f53a62b3fdd7a1354edc48e800b94dbe32294d9a5752a2
    healthcheck:
      test: ["CMD-SHELL", "grep -q background-job:worker /proc/1/cmdline"]
      interval: 60s
      timeout: 10s
      retries: 3
      start_period: 30s
    deploy:
      placement:
        constraints: []
      replicas: 1
      restart_policy:
        condition: any
        delay: 10s
      mode: replicated
      resources:
        reservations:
          memory: 128M
        limits:
          memory: 512M
    networks:
      - skhub-prod
    volumes:
      - /var/data/skhub-prod/html:/var/www/html
      - /var/data/skhub-prod/custom_apps:/var/www/html/custom_apps
      - /var/data/skhub-prod/config:/var/www/html/config
      - /var/data/skhub-prod/data:/var/www/html/data
      - /var/data/skhub-prod/themes:/var/www/html/themes
    user: www-data
    entrypoint:
      - /bin/sh
      - -c
      - 'while true; do php /var/www/html/occ background-job:worker -v -t 60 "OCA\\WebhookListeners\\BackgroundJobs\\WebhookCall"; sleep 1; done'
    depends_on:
      - db
      - redis

  notify_push:
    image: nextcloud:35.0.2@sha256:786c102155d2717ba0f53a62b3fdd7a1354edc48e800b94dbe32294d9a5752a2
    user: www-data
    entrypoint: /var/www/html/custom_apps/notify_push/bin/x86_64/notify_push /var/www/html/config/config.php
    env_file: /var/data/config/skhub-prod/notify_push.env
    environment:
      - NEXTCLOUD_URL=http://skhub-prod_nextcloud
    networks:
      - skhub-prod
      - cloud-public-prod
    depends_on:
      - nextcloud
      - redis
    volumes:
      - /var/data/skhub-prod/custom_apps:/var/www/html/custom_apps:ro
      - /var/data/skhub-prod/config:/var/www/html/config:ro
    deploy:
      placement:
        constraints: []
      replicas: 1
      restart_policy:
        condition: any
        delay: 10s
      mode: replicated
      labels:
        - "traefik.enable=true"
        - "traefik.swarm.network=cloud-public-prod"
        - "traefik.http.middlewares.skhub-push-rewrite.replacepathregex.regex=^/push(/ws)?$$"
        - "traefik.http.middlewares.skhub-push-rewrite.replacepathregex.replacement=/ws"
        - "traefik.http.routers.skhub-push-secure.rule=Host(`skhub.cluster1.example.com`) && PathPrefix(`/push`)"
        - "traefik.http.routers.skhub-push-secure.priority=15"
        - "traefik.http.routers.skhub-push-secure.entrypoints=websecure"
        - "traefik.http.routers.skhub-push-secure.tls=true"
        - "traefik.http.routers.skhub-push-secure.tls.certresolver=main"
        - "traefik.http.routers.skhub-push-secure.service=skhub-push-svc"
        - "traefik.http.routers.skhub-push-secure.middlewares=skhub-push-rewrite"
        - "traefik.http.services.skhub-push-svc.loadbalancer.server.port=7867"

  whiteboard:
    image: ghcr.io/nextcloud-releases/whiteboard:v2.1.3@sha256:7707215ccdec3e6ec9868e6fa8ecbc60512542fac50e716848ab347d5f440d30
    env_file: /var/data/config/skhub-prod/whiteboard.env
    networks:
      - skhub-prod
      - cloud-public-prod
    depends_on:
      - redis
    deploy:
      placement:
        constraints: []
      replicas: 1
      restart_policy:
        condition: any
      resources:
        reservations:
          memory: 128M
        limits:
          memory: 256M
      labels:
        - "traefik.enable=true"
        - "traefik.swarm.network=cloud-public-prod"
        - "traefik.http.services.whiteboard.loadbalancer.server.port=3002"
        - "traefik.http.middlewares.strip-whiteboard.stripprefix.prefixes=/whiteboard"
        - "traefik.http.routers.whiteboard.rule=Host(`skhub.cluster1.example.com`) && PathPrefix(`/whiteboard`)"
        - "traefik.http.routers.whiteboard.middlewares=strip-whiteboard"
        - "traefik.http.routers.whiteboard.entrypoints=websecure"
        - "traefik.http.routers.whiteboard.service=whiteboard"
        - "traefik.http.routers.whiteboard.tls=true"
        - "traefik.http.routers.whiteboard.tls.certresolver=main"

  imaginary:
    image: nextcloud/aio-imaginary:latest@sha256:15d3b439849a675d7b646db6796654ae238dd9c84ea089258d19c2fa69999cdf
    environment:
      PORT: 9000
    networks:
      - skhub-prod
    depends_on:
      - nextcloud
    volumes:
      - /var/data/skhub-prod/html/data:/data
    deploy:
      placement:
        constraints: []
      replicas: 1
      restart_policy:
        condition: any
        delay: 10s
      mode: replicated
    cap_add:
      - SYS_NICE
    tmpfs:
      - /tmp
    command: -concurrency 50 -enable-url-source -log-level info

networks:
  cloud-public-prod:
    external: true
  skhub-prod:
    external: true
"""


def render(source, **over):
    env = jinja2.Environment(undefined=jinja2.ChainableUndefined, trim_blocks=True,
                             keep_trailing_newline=True)
    return env.from_string(source).render(app="skhub", env="prod",
        skhub=dict(BASE, **over), fence_service_name="skfenceha")


def test_apache_mode_is_byte_identical_to_pre_feature_template():
    assert render(COMPOSE.read_text()) == APACHE_PRE_FEATURE_RENDER


def test_fpm_uses_fpm_image_and_routes_from_web_service():
    doc = yaml.safe_load(render(COMPOSE.read_text(), PHP_MODE="fpm",
        NEXTCLOUD_FPM_IMAGE="nextcloud:35.0.2-fpm@sha256:" + "a" * 64))
    assert doc["services"]["nextcloud"]["image"].endswith("a" * 64)
    assert doc["services"]["cron"]["image"].endswith("a" * 64)
    assert doc["services"]["web"]["deploy"]["labels"]
    assert not doc["services"]["nextcloud"]["deploy"].get("labels")
    assert any("zz-skhub-pool.conf" in m and m.endswith(":ro")
               for m in doc["services"]["nextcloud"]["volumes"])
    assert any("nginx.conf" in m and m.endswith(":ro")
               for m in doc["services"]["web"]["volumes"])


def test_fpm_web_has_the_complete_apache_traefik_label_set():
    apache = yaml.safe_load(render(COMPOSE.read_text()))["services"]["nextcloud"]["deploy"]["labels"]
    fpm = yaml.safe_load(render(COMPOSE.read_text(), PHP_MODE="fpm"))["services"]["web"]["deploy"]["labels"]
    assert set(fpm) == set(apache)


def test_fpm_images_are_version_matched_and_digest_pinned():
    services = yaml.safe_load(render(COMPOSE.read_text(), PHP_MODE="fpm"))["services"]
    assert services["nextcloud"]["image"] == FPM_DEFAULT
    assert services["cron"]["image"] == FPM_DEFAULT
    assert services["notify_push"]["image"] == FPM_DEFAULT
    assert services["web"]["image"] == NGINX_DEFAULT


def test_apache_mpm_override_is_absent_by_default_and_opt_in():
    default = yaml.safe_load(render(COMPOSE.read_text()))["services"]["nextcloud"]["volumes"]
    tuned = yaml.safe_load(render(COMPOSE.read_text(), APACHE_MPM_MAX_REQUEST_WORKERS=120))["services"]["nextcloud"]["volumes"]
    assert not any("apache-mpm.conf" in mount for mount in default)
    assert any("apache-mpm.conf:/etc/apache2/conf-enabled/zz-skhub-mpm.conf:ro" in mount for mount in tuned)


def test_memory_limits_render_defaults_and_overrides_in_both_modes():
    source = COMPOSE.read_text()
    defaults = yaml.safe_load(render(source))["services"]
    assert defaults["nextcloud"]["deploy"]["resources"]["limits"]["memory"] == "2G"
    assert defaults["nextcloud"]["deploy"]["resources"]["reservations"]["memory"] == "512M"
    assert defaults["cron"]["deploy"]["resources"]["limits"]["memory"] == "1G"
    assert defaults["cron"]["deploy"]["resources"]["reservations"]["memory"] == "256M"

    overrides = yaml.safe_load(render(source, NEXTCLOUD_MEMORY_LIMIT="6G",
        NEXTCLOUD_MEMORY_RESERVATION="1G", CRON_MEMORY_LIMIT="2G",
        CRON_MEMORY_RESERVATION="512M"))["services"]
    assert overrides["nextcloud"]["deploy"]["resources"]["limits"]["memory"] == "6G"
    assert overrides["nextcloud"]["deploy"]["resources"]["reservations"]["memory"] == "1G"
    assert overrides["cron"]["deploy"]["resources"]["limits"]["memory"] == "2G"
    assert overrides["cron"]["deploy"]["resources"]["reservations"]["memory"] == "512M"

    fpm = yaml.safe_load(render(source, PHP_MODE="fpm", FPM_MEMORY_LIMIT_MB=3072,
        NEXTCLOUD_MEMORY_RESERVATION="1G"))["services"]
    assert fpm["nextcloud"]["deploy"]["resources"]["limits"]["memory"] == "3072M"
    assert fpm["nextcloud"]["deploy"]["resources"]["reservations"]["memory"] == "1G"


def test_fpm_memory_and_internal_http_consumers_follow_the_frontend():
    services = yaml.safe_load(render(COMPOSE.read_text(), PHP_MODE="fpm"))["services"]
    assert services["nextcloud"]["deploy"]["resources"]["limits"]["memory"] == "2048M"
    assert services["nextcloud"]["healthcheck"]["test"] == ["CMD-SHELL", "php-fpm -t"]
    assert services["web"]["healthcheck"]["start_period"] == "1800s"
    assert "NEXTCLOUD_URL=http://skhub-prod_web" in services["notify_push"]["environment"]
    for name in ("nextcloud", "cron", "webhook-worker", "notify_push"):
        assert services[name]["image"] == FPM_DEFAULT


def test_fpm_pool_defaults_derive_children_from_memory():
    env = jinja2.Environment(undefined=jinja2.ChainableUndefined, trim_blocks=True,
                             keep_trailing_newline=True)
    pool = (COMPOSE.parent / "skhub-pool.conf.j2").read_text()
    rendered = env.from_string(pool).render(skhub={"FPM_MEMORY_LIMIT_MB": 2048,
        "FPM_WORKER_MEMORY_MB": 160})
    assert "pm.max_children = 9" in rendered
    assert "pm.start_servers = 2" in rendered
    assert "clear_env = no" in rendered


def test_mode_switch_ignores_only_framework_mode_config_mounts():
    spec = importlib.util.spec_from_file_location("skhub_mount_drift", DRIFT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    rendered = {"services": {"nextcloud": {"volumes": []}}}
    live = {"skhub-prod_nextcloud": [
        {"Type": "bind", "Target": "/usr/local/etc/php-fpm.d/zz-skhub-pool.conf", "Source": "/x"},
        {"Type": "bind", "Target": "/etc/apache2/conf-enabled/zz-skhub-mpm.conf", "Source": "/y"},
        {"Type": "bind", "Target": "/mnt/custom", "Source": "/z"},
    ]}
    assert module.drops(rendered, live, "skhub-prod") == [
        ("skhub-prod_nextcloud", "/mnt/custom", "/z")]


def test_opcache_template_preserves_defaults_and_exposes_optional_knobs():
    source = (COMPOSE.parent / "php-opcache.ini.j2").read_text()
    env = jinja2.Environment(undefined=jinja2.ChainableUndefined, trim_blocks=True,
                             keep_trailing_newline=True)
    template = env.from_string(source)
    defaults = template.render(skhub={})
    assert "opcache.interned_strings_buffer=64" in defaults
    assert "opcache.revalidate_freq=2" in defaults
    assert "apc.shm_size=32M" in defaults
    tuned = template.render(skhub={"PHP_OPCACHE_INTERNED_STRINGS_BUFFER": 96,
        "PHP_OPCACHE_REVALIDATE_FREQ": 10, "PHP_APCU_SHM_SIZE": "64M"})
    assert "opcache.interned_strings_buffer=96" in tuned
    assert "opcache.revalidate_freq=10" in tuned
    assert "apc.shm_size=64M" in tuned


def test_deploy_playbooks_render_mode_configs_only_when_selected():
    for env_name in ("dev", "staging", "prod"):
        playbook = REPO / f"v1/ansible/optional/skhub/deploy_skhub-{env_name}.yml"
        tasks = [task for play in yaml.safe_load(playbook.read_text())
                 if isinstance(play, dict) for block in play.get("tasks", [])
                 for task in ([block] if isinstance(block, dict) else [])]
        by_name = {task.get("name"): task for task in tasks}
        assert "fpm" in by_name["Template PHP-FPM pool override"]["when"]
        assert "fpm" in by_name["Template PHP-FPM nginx configuration"]["when"]
        assert "apache" in " ".join(by_name["Template Apache prefork MPM override when configured"]["when"])
