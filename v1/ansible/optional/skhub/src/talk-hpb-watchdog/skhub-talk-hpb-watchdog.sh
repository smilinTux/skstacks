#!/bin/bash
# skhub talk-hpb watchdog (installed by the skhub deploy on its manager node,
# tasks/talk_hpb_watchdog.yml): restart a Talk HPB that is stuck with an empty
# copy of Nextcloud's capabilities.
#
# Why: the signaling server fetches /ocs/v2.php/cloud/capabilities once and
# then revalidates it with an ETag. If it starts while Nextcloud is not ready
# (both restarted by the same deploy, Talk app not loaded yet, maintenance
# mode) it can cache an EMPTY map and every later refresh gets 304 Not
# Modified, so it never learns "signaling-v3". It then calls the removed
# /api/v1/signaling/backend, gets 404 on every request, and calls fail to
# connect or drop. It does not recover by itself; a restart fixes it.
#
# Signal (from the running task's own log, no credentials needed):
#   bad:  "Capabilities map[] from ..." or "Could not decode OCS response body"
#   good: "Capabilities map[<something>"
# Restart when the task has at least BAD_MIN bad lines in the last WINDOW_S
# seconds and its newest capabilities line is a bad one, unless Nextcloud
# itself is visibly not ready (its capabilities answer without "spreed", or a
# 5xx), because a restart cannot help then. If Nextcloud cannot be reached
# from this host at all the restart goes ahead (fail forward). At most one
# restart per service per COOLDOWN_S; each restart is logged to the journal
# and, when ALERT_CMD is set, passed to it as one argument.
set -u
WINDOW_S=${WINDOW_S:-300}
BAD_MIN=${BAD_MIN:-3}
COOLDOWN_S=${COOLDOWN_S:-900}
CURL_TIMEOUT=${CURL_TIMEOUT:-10}
STATE_DIR=${STATE_DIR:-/var/lib/skhub-talk-hpb-watchdog}
ALERT_CMD=${ALERT_CMD:-}
SERVICES=${SERVICES:-}

BAD_RE='Capabilities map\[\] from|Could not decode OCS response body'
GOOD_RE='Capabilities map\[[^]]'

log() { logger -t skhub-talk-hpb-watchdog -- "$*" 2>/dev/null; echo "$*"; }
alert() { [ -n "$ALERT_CMD" ] && "$ALERT_CMD" "$*" >/dev/null 2>&1; return 0; }

# Service logs and service updates need a swarm manager.
if [ "$(docker info --format '{{.Swarm.ControlAvailable}}' 2>/dev/null)" != "true" ]; then
  echo "not a swarm manager; nothing to do"
  exit 0
fi
[ -n "$SERVICES" ] || SERVICES=$(docker service ls --format '{{.Name}}' 2>/dev/null | grep -E '_talk-hpb$')

umask 077
mkdir -p "$STATE_DIR"

for svc in $SERVICES; do
  task=$(docker service ps -q --filter desired-state=running "$svc" 2>/dev/null | head -1)
  [ -n "$task" ] || continue
  logs=$(docker service logs --raw --since "${WINDOW_S}s" "$task" 2>&1) || { log "$svc: cannot read the task log"; continue; }
  bad=$(printf '%s\n' "$logs" | grep -c -E "$BAD_RE")
  last=$(printf '%s\n' "$logs" | grep -E "$BAD_RE|$GOOD_RE" | tail -1)
  if [ "$bad" -lt "$BAD_MIN" ] || ! printf '%s\n' "$last" | grep -q -E "$BAD_RE"; then
    continue
  fi

  # Is Nextcloud itself ready? Ask the URL the HPB uses (from its own log).
  url=$(printf '%s\n' "$logs" | grep -o -E 'https?://[^ ]+/ocs/v2\.php/cloud/capabilities' | tail -1)
  if [ -n "$url" ]; then
    body=$(mktemp)
    code=$(curl -s -m "$CURL_TIMEOUT" -o "$body" -w '%{http_code}' -H 'OCS-APIRequest: true' -H 'Accept: application/json' "$url" 2>/dev/null)
    has_spreed=no
    grep -q '"spreed"' "$body" 2>/dev/null && has_spreed=yes
    rm -f "$body"
    case "$code" in
      5??) log "$svc: stale capabilities, but Nextcloud answers $code; waiting for it"; continue ;;
      200) if [ "$has_spreed" = no ]; then log "$svc: stale capabilities, but Nextcloud has no Talk capabilities yet; waiting"; continue; fi ;;
    esac
  fi

  sf="$STATE_DIR/$(printf %s "$svc" | tr -c 'A-Za-z0-9._-' '_').last"
  now=$(date +%s)
  lastrun=0
  [ -f "$sf" ] && lastrun=$(cat "$sf" 2>/dev/null)
  if [ $((now - ${lastrun:-0})) -lt "$COOLDOWN_S" ]; then
    log "$svc: still stale ($bad bad lines in ${WINDOW_S}s) but restarted $((now - lastrun))s ago; cooldown ${COOLDOWN_S}s"
    continue
  fi

  msg="$svc: Talk HPB has empty Nextcloud capabilities ($bad bad lines in ${WINDOW_S}s, calls fail); restarting it"
  log "$msg"
  if docker service update --force --detach "$svc" >/dev/null 2>&1; then
    echo "$now" > "$sf"
    alert "$msg"
  else
    log "$svc: docker service update failed"
    alert "$svc: Talk HPB has empty Nextcloud capabilities and the restart FAILED"
  fi
done
exit 0
