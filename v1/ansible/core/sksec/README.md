# sksec (CrowdSec)

CrowdSec plus a Traefik bouncer, providing behavioral intrusion detection and
automated blocking for every service behind Traefik in the cluster. A core
service (deployed once per cluster, like skfence/skfenceha).

## How it protects Traefik

`sksec` renders a Traefik dynamic-config file (`dynamic/sksec.yml`) defining
the `crowdsec-bouncer` middleware. Add `crowdsec-bouncer@file` to a router's
middleware chain (or the framework's `default@file` chain, skfence/skfenceha
`CROWDSEC_ENABLED`) to put it under CrowdSec's protection. What the
middleware is depends on `BOUNCER_MODE` (next section); its name is the same
in both modes, so no router or chain changes between them.

## Bouncer mode (`BOUNCER_MODE`)

- `plugin` (default since v2.26.39): the bouncer runs INSIDE Traefik as the
  CrowdSec bouncer Traefik plugin
  ([maxlerebourg/crowdsec-bouncer-traefik-plugin](https://github.com/maxlerebourg/crowdsec-bouncer-traefik-plugin),
  listed on the CrowdSec hub). The framework vendors its source at a pinned
  release (`shared/third_party/crowdsec-bouncer-traefik-plugin/`, see its
  `NOTICE.md`); skfence/skfenceha checksum-verify it, copy it to
  `/var/data/config/<traefik>-<env>/plugins-local/<bundle>/` and mount that
  read-only at `/plugins-local`, declared as a Traefik LOCAL plugin
  (`experimental.localPlugins`). Traefik downloads nothing at start. The
  plugin runs in stream mode against the existing LAPI with the existing
  bouncer key: it pulls the decision list every
  `BOUNCER_UPDATE_INTERVAL_SECONDS` (60) and answers from memory (no redis),
  so a request never waits on the LAPI. The key is written next to the
  middleware as `dynamic/sksec-lapi.key` (mode 0600; Traefik's file provider
  ignores non-YAML files) and read through `crowdsecLapiKeyFile`, so it is not
  shown in Traefik's API or dashboard. There is no bouncer service.
- `forwardauth`: the previous third-party forwardAuth container
  (`BOUNCER_IMAGE`, default `fbonalair/traefik-crowdsec-bouncer:0.5.0`, no
  upstream release since 2022). Kept for ONE release as the rollback path;
  it renders exactly as before v2.26.39.

Failure behaviour in plugin mode: a failed LAPI pull keeps the last list
enforced. The default `BOUNCER_UPDATE_MAX_FAILURE: -1` never refuses traffic
because the LAPI is down (fail open: CrowdSec is an extra layer, and a LAPI
outage must not take every site behind Traefik down with it). Set a whole
number N to fail closed instead: after N consecutive failed pulls every
request on the chain is refused (403) until a pull succeeds again. With the defaults a crowdsec restart (stop-first, below) does
not 403 anything. When Traefik starts while the LAPI is unreachable it serves
with an empty list until the first pull succeeds. The forwardauth container
instead fails closed on every request it cannot check.

### Deploy order and rollback

Traefik must load the plugin before a dynamic middleware names it, or it
rejects `crowdsec-bouncer@file` and every router on the chain stops routing.
So:

1. Deploy skfence/skfenceha (installs the plugin and rolls Traefik; loading
   it is inert while `dynamic/sksec.yml` is still the forwardAuth one).
2. Deploy sksec. The play first checks that the static config declares the
   plugin, the source is installed and the running Traefik services mount
   `/plugins-local`, and stops with nothing written when any is missing. It
   then writes the key file and the plugin middleware (Traefik switches to it
   at once), and only then runs `docker stack deploy --prune`, which removes
   the bouncer container nothing points at any more. On skfenceha, when the
   middleware changed, it first rolls `traefik-acme` and `traefik-worker`
   (`docker service update --force`, one task at a time): Traefik on another
   node gets no inotify event for a write over NFS (above) and would
   otherwise keep pointing at the container the prune removes.
   `BOUNCER_ROLL_TRAEFIK: false` skips the roll (restart them yourself first).

The standing rule for crowdsec still holds: exactly one crowdsec task, its
update is stop-first. In plugin mode there is no bouncer service left whose
start-first order matters.

Rollback (one release): set `sksec.BOUNCER_MODE: forwardauth` and redeploy
sksec only. The play deploys the stack first (the bouncer container comes
back), waits until it runs, and only then points `crowdsec-bouncer` back at
it and removes the key file. Traefik keeps the plugin loaded but unused;
`CROWDSEC_PLUGIN_ENABLED: false` on skfence/skfenceha removes it too, only
after sksec is back on forwardauth.

### Verifying plugin mode

Run these on a manager after the sksec deploy (replace `prod` with the env).
Each one checks a different link in the chain.

1. Nothing left of the old container: `docker service ls --filter name=sksec-prod_bouncer-traefik`
   prints only the header line.
2. Traefik loaded the plugin: every Traefik service (skfence, or skfenceha's
   `traefik-acme` and `traefik-worker`) mounts `/plugins-local`
   (`docker service inspect <svc> --format '{{range .Spec.TaskTemplate.ContainerSpec.Mounts}}{{.Target}} {{end}}'`)
   and its log has no `plugin` or `crowdsec-bouncer` error since the last start
   (`docker service logs --since 15m <svc> 2>&1 | grep -i -E 'plugin|crowdsec'`).
   A middleware Traefik cannot build disables every router that names it, so a
   site answering 404 right after a deploy is the first thing to check here.
3. The middleware is the plugin one: `/var/data/config/<traefik>-prod/dynamic/sksec.yml`
   has `plugin: crowdsec-bouncer-traefik-plugin:` under `crowdsec-bouncer`, and
   `dynamic/sksec-lapi.key` next to it is mode 0600.
4. The plugin pulls decisions: `cscli bouncers list` (Manual cscli commands,
   below) shows the `traefik` bouncer with a `Last API pull` under
   `BOUNCER_UPDATE_INTERVAL_SECONDS` old. Each Traefik task pulls on its own,
   so the time keeps moving.
5. Sites still answer: probe a few CrowdSec-protected routes from OUTSIDE the
   cluster and expect their normal 200/302, not 403.
6. A ban is enforced (optional, end to end). Ban an address you control and
   can lose for two minutes, never a host other estates depend on (banning a
   an internal worker cuts that site off from the git host, see the 2026-11 crowdsec 403 incident):
   `cscli decisions add --ip <addr> --duration 2m --reason sksec-verify`. Within
   one update interval a request from that address gets 403. Then
   `cscli decisions delete --ip <addr>` and the next pull lets it through again.

`dynamic/sksec.yml` changes reach a Traefik on another node only through the
roll in step 2 of the deploy order (NFS raises no inotify event). If one node
still behaves like the old mode after a deploy, restart that node's Traefik task.

### AppSec (WAF)

Off by default. `sksec.APPSEC_ENABLED: true` (plugin mode only; the play
refuses it with `BOUNCER_MODE: forwardauth`) adds CrowdSec's AppSec component,
a web application firewall, behind the same `crowdsec-bouncer@file`
middleware. No router or chain changes.

What it does:

- crowdsec gets a second acquisition in `acquis.yaml`: `source: appsec`,
  `listen_addr: 0.0.0.0:7422`, `appsec_configs` from `APPSEC_CONFIGS`
  (default `[crowdsecurity/virtual-patching]`, or `[crowdsecurity/appsec-default]`
  with `APPSEC_GENERIC_RULES: true`; see below). It listens inside the container
  only. Traefik reaches it by service name over the overlay network it already
  uses for the LAPI (the host part of `CROWDSEC_AGENT_HOST`, port 7422). The
  compose file does not change: the port is never published on a host, and
  crowdsec stays exactly one task with a stop-first update.
- `COLLECTIONS` in `sksec.env` gains `crowdsecurity/appsec-virtual-patching`,
  installed at container start like every other collection. With
  `APPSEC_GENERIC_RULES: true` it also gains
  `crowdsecurity/appsec-generic-rules` (more generic attack patterns, more
  prone to false positives, so off by default). An entry the instance already
  lists is not repeated.
- The plugin middleware sets `crowdsecAppsecEnabled: true` and
  `crowdsecAppsecHost: <crowdsec service>:7422`, and authenticates with the
  same bouncer key it reads for the LAPI (no new secret).

What it blocks: each request the bouncer lets through (no LAPI ban on the
client) is sent to AppSec before it reaches the service. A rule match answers
403 for that request. The default config `crowdsecurity/virtual-patching` runs
the virtual-patching rules in band (`crowdsecurity/vpatch-*`: known CVE exploit
paths and probes such as `/.env` or `.git/config`). With
`APPSEC_GENERIC_RULES: true` the default is the hub's `crowdsecurity/appsec-default`,
which adds the generic rules in band (they block) and out-of-band rules that only
raise alerts. `appsec-default` is refused without the generic rules: its
out-of-band list names `crowdsecurity/experimental-*`, which only
`crowdsecurity/appsec-generic-rules` installs, and crowdsec exits at start with
"no appsec-rules found for pattern crowdsecurity/experimental-*". The
`crowdsecurity/appsec-vpatch` scenario from the same collection turns AppSec
blocks into an ordinary LAPI ban: two different rules matched from one address
within about a minute bans that address, like any other CrowdSec decision
(`ALLOWLIST_CIDRS` still applies to the ban).

Fail-open: the plugin's own defaults for the AppSec failure options are all
true (fail closed). sksec sets them to false, matching
`BOUNCER_UPDATE_MAX_FAILURE: -1`:

- `crowdsecAppsecUnreachableBlock: false`: AppSec down or slow (a crowdsec
  restart, which is stop-first) lets the request through. Each such request can
  wait up to `CROWDSEC_TIMEOUT` seconds (the plugin's `httpTimeoutSeconds`,
  shared with the LAPI pulls, default 10) before it passes.
- `crowdsecAppsecFailureBlock: false`: an unexpected AppSec answer (for
  example a 401 before crowdsec has registered the bouncer key, or a 500)
  lets the request through.
- `crowdsecAppsecUnreadableBodyBlock: false`: an HTTP/2 or HTTP/3 upload
  with no `Content-Length` cannot be read ahead without stalling it, so it is
  checked on its headers alone instead of refused.

A request body that cannot be read from the client (the client went away)
still ends that request with 400 or 499; that is not a block.

Request bodies (`APPSEC_BODY_LIMIT`): the plugin never buffers a whole body.
It reads at most `crowdsecAppsecBodyLimit` bytes of it into memory, sends that
prefix to AppSec, then hands the service the prefix followed by the rest of
the body, streamed as before. Unset, sksec writes no value and the plugin's
default of 10 MiB (10485760) applies. That bounds Traefik's extra memory to
10 MiB per in-flight upload and lets the rules see form posts and API bodies
whole. Large uploads (Nextcloud chunks, Immich media) cost one 10 MiB copy to
crowdsec per request, not the file. Set `APPSEC_BODY_LIMIT` to a smaller
number of bytes on a busy upload estate, or to `0` to send no bodies at all
(headers, path and query are still checked; body rules then never match).

Enable it:

1. Set `sksec.APPSEC_ENABLED: true` in the sksec vault (optionally
   `APPSEC_GENERIC_RULES`, `APPSEC_BODY_LIMIT`, `APPSEC_CONFIGS`).
2. Redeploy sksec only. The middleware is written first (on skfenceha the
   play rolls Traefik as for any middleware change), then the stack deploy
   restarts crowdsec because `COLLECTIONS` changed. Until crowdsec is back
   with the AppSec listener, the plugin cannot reach it and lets requests
   through (fail-open above). crowdsec downloads the new collections from
   the CrowdSec hub at start, so the node must reach the hub, as for any
   `COLLECTIONS` change. AppSec loads its rules into the crowdsec process:
   check its memory against `CROWDSEC_MEMORY_LIMIT` after the first start.

Verify (replace `prod` with the env, run `cscli` as in "Manual cscli
commands"):

1. AppSec is listening: `docker service logs --since 10m sksec-prod_crowdsec 2>&1 | grep -i appsec`
   shows the appsec datasource starting on 7422 and no error loading
   the AppSec config, and after some traffic `cscli metrics`
   has AppSec sections with request counts.
2. The collection is installed: `cscli collections list` shows
   `crowdsecurity/appsec-virtual-patching` enabled (and the generic rules when
   asked for).
3. A virtual-patching rule blocks: from OUTSIDE the cluster,
   `curl -s -o /dev/null -w '%{http_code}\n' https://<a protected site>/.env`
   prints `403` (rule `crowdsecurity/vpatch-env-access`), and
   `cscli alerts list` shows it. One rule once does not ban the address (the
   scenario needs two different rules), but do not run other exploit probes
   from the same address within that minute, or test from an address you can
   lose for a while.
4. Only with `APPSEC_GENERIC_RULES: true` (`appsec-default` runs it out of
   band): the test rule does not block. `curl -I https://<a protected
   site>/crowdsec-test-NtktlJHV4TfBSK3wvlhiOBnl` gets the site's normal answer
   and `cscli alerts list` shows `crowdsecurity/appsec-generic-test`.
5. Normal traffic still passes: log in to a few sites and upload a large file
   to one (Nextcloud or similar). The Traefik log shows no
   `appsecQuery:unreachable` errors once crowdsec is up.

Roll back: set `sksec.APPSEC_ENABLED: false` (or remove it) and redeploy
sksec. The middleware goes back to `crowdsecAppsecEnabled: false` first, then
crowdsec restarts without the appsec acquisition. The installed AppSec
collections stay in crowdsec's hub but do nothing without the acquisition;
remove them if wanted with `cscli collections remove
crowdsecurity/appsec-virtual-patching` (and `crowdsecurity/appsec-generic-rules`).
Turning only `APPSEC_GENERIC_RULES` off later switches the default config back
to `crowdsecurity/virtual-patching`, which does not load the generic rules; the
collection stays installed until you remove it with `cscli` the same way.

`dynamic/sksec.yml` is written from the deploy node onto the shared
filesystem. A Traefik file provider on another node watching that directory
over NFS gets no inotify event for a remote write, so it may not load the
middleware until that node's Traefik restarts (or the file is rewritten
locally on that node). Check each node before a router references it.

## Log acquisition

CrowdSec tails the Traefik access logs read-only from the shared log dir:
`skfenceha` writes `/var/data/logs/skfenceha-<env>/traefik/{worker,acme}/access-<node>.log`,
`skfence` writes `/var/data/logs/skfence-<env>/traefik/<node>/access.log`.
`acquis.yaml` polls them (`poll_without_inotify: true`, since other nodes'
writes raise no inotify event on the CrowdSec node) and labels them
`type: traefik` for the stock `crowdsecurity/traefik-logs` parser, so
`COLLECTIONS` must include `crowdsecurity/traefik`. Check with
`cscli metrics` (Acquisition Metrics: lines read and parsed per file).

## Traefik auto-detection

`sksec` reads Traefik's access logs to build its detections, so it needs to
know which Traefik service is running. `shared/tasks/detect_traefik_setup.yml`
auto-detects `skfence` (single-node) vs `skfenceha` (multi-node HA) from the
running Docker services (falling back to on-disk config directories), and
sets `traefik_service_name` accordingly. Set `sksec.TRAEFIK_HA_MODE: true`
in vault to force HA-mode log paths and pin CrowdSec to the node labelled
`traefik.acme.master=true`; leave it `false` (default) to let Swarm place it.
skfenceha's own deploy owns that label: sksec only reads it and never adds
or removes it.

## Bouncer key

`CROWDSEC_BOUNCER_API_KEY` is optional in vault. If unset, the playbook
generates one with `openssl rand -base64 32` on first deploy and persists it
at `/var/data/config/sksec-<env>/secret/bouncer.key` (mode 0640, owned by
root) so re-running the playbook does not rotate it under you. Set it in
vault only to pin a specific key. The key (vault or persisted) is rendered
into `sksec.env` (mode 0640) as both `CROWDSEC_BOUNCER_API_KEY` (read by the
bouncer) and `BOUNCER_KEY_traefik`, from which the CrowdSec image registers
bouncer `traefik` when the container starts. It never re-keys an existing
bouncer: to rotate, change the key, redeploy, then
`cscli bouncers delete traefik` and restart the crowdsec service.

## Allowlist

`sksec.ALLOWLIST_CIDRS` (list of IPs and CIDRs, default empty) is the
operator's own ranges that must never be banned: LAN, any VPN address range,
the cluster nodes, the overlay and ingress networks, CI runners, and the
site's own public IP (clients that reach the edge through hairpin NAT arrive
from it). The deploy applies it in two places, because they cover different
decisions:

| Where | What it filters |
|---|---|
| Whitelist parser `/var/data/runtime/sksec-<env>/crowdsec-config/parsers/s02-enrich/sksec-allowlist.yaml` | LOCAL detections only: events from those sources are dropped before any scenario sees them, so they never raise an alert or a local ban. |
| LAPI allowlist `sksec-operator` (CrowdSec 1.6.8+, default image v1.8.2) | EVERY decision LAPI hands the bouncer, including the community blocklist (CAPI), console blocklists and a manual `cscli decisions add` (refused with "is allowlisted ... use --bypass-allowlist"). |

The parser alone does not stop a CAPI or blocklist decision from banning an
allowlisted address at the bouncer; the LAPI allowlist does.

After the stack deploy the playbook resolves the node running the crowdsec
task (`docker service ps`; with `TRAEFIK_HA_MODE` that is the ACME master,
often not the deploy node), waits until `cscli lapi status` answers (up to
`LAPI_WAIT_SECONDS`, default 300), then makes the LAPI allowlist hold exactly
`ALLOWLIST_CIDRS`: it creates the list when missing (description
"sksec.ALLOWLIST_CIDRS (operator ranges, applies to CAPI/blocklist/cscli
decisions)"), adds missing entries (comment `sksec.ALLOWLIST_CIDRS`) and
removes entries that are no longer listed. Values are compared as written
(`198.51.100.7` and `198.51.100.7/32` are different entries). An empty list
empties that allowlist (the parser file is removed too); other allowlists,
such as console-managed ones, are never touched. The task reports changed
only when it changed something, and fails the play if LAPI never answers or
the allowlist does not match afterwards.

| Key | Default | Meaning |
|---|---|---|
| `ALLOWLIST_CIDRS` | `[]` | YAML list of IPs and CIDRs (a plain string fails the play). |
| `LAPI_ALLOWLIST_ENABLED` | `true` | `false` skips the LAPI sync (the parser is still rendered). |
| `LAPI_ALLOWLIST_NAME` | `sksec-operator` | Name of the LAPI allowlist the deploy owns. Renaming leaves the old list in place: delete it with `cscli allowlists delete <old>`. |
| `LAPI_WAIT_SECONDS` | `300` | How long to wait for the crowdsec task and its LAPI before failing. |

Checks and fixes, inside the crowdsec container
(`docker exec $(docker ps -q -f name=sksec-<env>_crowdsec) ...` on the node
that runs it):

```bash
cscli allowlists inspect sksec-operator   # entries the deploy manages
cscli allowlists check 192.0.2.10         # is this address allowlisted, and by what
cscli decisions list --ip 192.0.2.10      # any decision still on it
cscli decisions delete --ip 192.0.2.10    # unban an address banned before it was listed
```

Allowlisting does not remove an existing decision: unban with
`cscli decisions delete --ip <ip>` after adding an address that was already
banned.

## Bouncer resilience (forwardauth mode)

These knobs size the forwardauth container and do nothing in plugin mode,
where the bouncer is part of every Traefik task. Every router behind `crowdsec-bouncer@file` asks the bouncer on every
request, and the bouncer fails closed: with no bouncer answering, those
routers (SSO logins included, if sksso is behind it) fail. By default it is
one replica.

- `BOUNCER_REPLICAS: 2` (or more) runs that many bouncer tasks with
  `max_replicas_per_node: 1`, so losing one node leaves one answering. The
  bouncer is stateless (it asks the LAPI), so replicas need nothing else.
- `BOUNCER_HEALTHCHECK: true` renders an explicit healthcheck running the
  image's own `/healthchecker`, with `BOUNCER_HEALTH_CHECK_INTERVAL`,
  `_TIMEOUT`, `_RETRIES` and `_START_PERIOD`. Note that the image already
  ships a HEALTHCHECK (`/healthchecker`, every 10s, 2 retries) that applies
  when the knob is off; the knob makes it visible in the compose file and
  tunable.

Both default off: an instance that sets neither renders exactly as before.

## Client IP

Plugin mode uses the same `BOUNCER_TRUSTED_PROXIES` list as the plugin's
`forwardedHeadersTrustedIPs`: `X-Forwarded-For` is read only when the peer is
one of them, right to left, first address not in the list (the same walk as
below). Unset, the plugin reads `X-Forwarded-For` from any peer but takes the
RIGHTMOST entry (the one Traefik's entrypoint `forwardedHeaders` accepted),
never the forgeable leftmost one. `BOUNCER_CLIENT_TRUSTED_IPS` (plugin only,
default empty) lists clients that bypass the bouncer entirely; the old
container had no such list, so leave it empty unless needed (`ALLOWLIST_CIDRS`
is the usual tool).

The forwardauth bouncer decides on the client address it derives from the request
Traefik forwards. With `BOUNCER_TRUSTED_PROXIES` unset it trusts every hop
(`0.0.0.0/0`) and takes the LEFTMOST `X-Forwarded-For` entry, which the
client controls: a request through a Cloudflare-proxied hostname can carry a
forged first entry and dodge a ban. Set `BOUNCER_TRUSTED_PROXIES` to the
proxies in front of the bouncer: the overlay subnets Traefik reaches it
through (`cloud-public-<env>` and `sksec-<env>`) plus, for proxied
hostnames, the CDN's published ranges (for Cloudflare,
https://www.cloudflare.com/ips/). The bouncer then reads
`X-Forwarded-For` right to left and takes the first address that is not a
trusted proxy. It is rendered as `TRUSTED_PROXIES` into `sksec.env`. The play
refuses `0.0.0.0/0` and `::/0` (that is the unsafe default) and anything
that is not a list of addresses or CIDRs. Check after a deploy with a banned
test address (`cscli decisions add --ip <ip>`) through a proxied hostname.

### Behind a tunnel or CDN

When public traffic reaches Traefik through a tunnel connector (for example
Cloudflare's `cloudflared` pointed at `https://localhost:443`), Traefik sees
the connector's address for every visitor, and by default it drops the
edge's `X-Forwarded-For` because that address is not trusted. CrowdSec then
attributes all visitors to one internal address (which the stock
`crowdsecurity/whitelists` parser discards), and the bouncer checks that one
address: nobody arriving through the tunnel can ever be banned. Three
existing knobs fix it, and an instance that sets none of them renders
exactly as before:

1. skfenceha `TRUSTED_PROXIES`: the connector's source address as Traefik
   sees it, and nothing wider. A connector on the host network of a Traefik
   node reaching a host-mode published port arrives from the
   `docker_gwbridge` gateway (usually `172.18.0.1/32`); check `ClientHost` in
   the access log. Traefik then keeps the edge's `X-Forwarded-For` (the edge
   appends the real client as the last entry) and, because the access log
   sets `ClientHost` to that header, CrowdSec's `crowdsecurity/traefik-logs`
   parser takes its last entry as the source IP. A forged first entry does
   not move it. This is a Traefik static-config change: the workers must be
   restarted to load it.
2. sksec `BOUNCER_TRUSTED_PROXIES`: the overlay subnets Traefik reaches the
   bouncer through (`cloud-public-<env>`, `sksec-<env>`) plus the connector
   address from step 1. The bouncer walks `X-Forwarded-For` right to left
   and takes the first untrusted entry, the real client. Never set step 1
   without this: with it unset the bouncer takes the leftmost entry, which
   the client controls.
3. sksec `ALLOWLIST_CIDRS`: the connector address and the internal ranges
   (RFC 1918, CGNAT/Tailscale, loopback), so that neither a local detection
   nor a community or manual decision can ever ban the tunnel or the
   cluster itself.

What this does not do: the bouncer image reads only `X-Forwarded-For` and
`X-Real-Ip`, not `CF-Connecting-IP`; the real address comes from the
`X-Forwarded-For` the edge sets. Trusting the connector also makes Traefik
pass the other `X-Forwarded-*` headers that arrived through it to the apps
unchanged: an edge such as Cloudflare forwards a client-sent
`X-Forwarded-Host`, and Authentik builds absolute URLs from it. Set
skfenceha `DROP_FORWARDED_HEADERS: [X-Forwarded-Host]` together with step 1
(skfenceha README); apps then use the `Host` header Traefik routed on.

Verify after a deploy: a request through the tunnel logs your own public
address as `ClientHost`; `cscli decisions add --ip <that address>
--duration 2m` turns it into a 403 through the tunnel, and
`cscli decisions delete --ip <that address>` back into the normal answer.

## CrowdSec image

The default image is `crowdsecurity/crowdsec:v1.8.3`, pinned by its multi-arch
index digest (it was `v1.8.2` until this release and `v1.6.11` until v2.26.40).
`CROWDSEC_IMAGE` overrides it.

**Minimum version 1.7.8.** 1.7.8 fixes CVE-2026-44981 (LAPI: unbounded gzip
decompression, a denial of service) and CVE-2026-44982 (AppSec silently drops the
body of chunked and HTTP/2 requests, so body rules never see it). 1.8.0 adds caps on
the HTTP and kubernetes-audit acquisition bodies, and 1.8.3 fixes two WAF bypasses
and an authentication bypass in the HTTP datasource. The deploy refuses a
`CROWDSEC_IMAGE` whose tag names a version older than 1.7.8 (a tag with no version,
such as a bare digest, cannot be checked and passes). To deploy an old image anyway,
for one run while you plan the upgrade, set `CROWDSEC_ALLOW_VULNERABLE_IMAGE: true`
and remove it again afterwards.

### Upgrading from 1.6.x

An instance that pins 1.6.x in its vault keeps running it after a framework repin:
the override wins. Drop the override (or pin 1.8.3) and plan the deploy:

- **LAPI database.** LAPI migrates its SQLite schema on the first start of the new
  image, and the migration is one-way. Back up the db (`CROWDSEC_DB_PATH`) while
  crowdsec is stopped or right before the deploy. A rollback is the old image AND
  that copy; a 1.6.x LAPI on a migrated db is not tested.
- **One running task.** crowdsec is one stop-first replica on purpose: two LAPI
  processes on one SQLite db corrupt it. Do not scale it, and do not change the
  update order for the upgrade. Expect a short LAPI gap while the task restarts and
  migrates; plugin mode keeps serving its last decision list meanwhile (fail-open with
  the default `BOUNCER_UPDATE_MAX_FAILURE: -1`), while the forwardauth bouncer fails
  closed (403 on protected routers) until LAPI answers again. Upgrade in a quiet
  window if you still run forwardauth.
- **Local-disk db (`DATA_NODE`).** With the db on local disk the new task must land
  on `DATA_NODE` again, which the placement constraint guarantees. Take the backup on
  that node.
- **Data volume.** Since 1.7 the container refuses to start without a volume on
  `/var/lib/crowdsec/data/`; sksec always bind-mounts it (`CROWDSEC_DB_PATH`).
- **Bouncers.** No bouncer change is needed. The Traefik plugin (vendored v1.8.2,
  `BOUNCER_MODE: plugin`) and the forwardauth bouncer (`fbonalair 0.5.0`) use the
  LAPI v1 decisions API, which 1.7 and 1.8 keep. 1.7.8 streams decisions with chunked
  transfer by default, which both read. Registered bouncer keys live in the db and
  survive the migration; `cscli bouncers list` should show the same bouncers after.
- **AppSec.** With `APPSEC_ENABLED`, 1.7.8 enforces a request body size limit in
  crowdsec itself as well. `APPSEC_BODY_LIMIT` (plugin side, above) is unchanged;
  after the upgrade, check that a large upload through an AppSec-protected router
  still passes.
- **Removed in 1.7:** `cscli dashboard` (the Metabase dashboard), which sksec never
  used. The `cscli` commands the deploy runs (`lapi status`, `allowlists`,
  `bouncers`) are unchanged.

Verify after the deploy: `cscli version` in the crowdsec container, `cscli lapi
status`, `cscli bouncers list` (last pull within a minute), and one `cscli decisions
add --ip <a test address> --duration 2m` that turns into a 403 at the edge.

## Required instance vars (vault)

`sksec-<env>_vault.yml` (see the framework README's "Instance contract" for
the lookup path):

```yaml
sksec:
  # OPTIONAL here specifically: falls back to the inventory's own
  # domain/cluster_name host vars (see "Instance contract") if unset, so
  # most instances don't need to set these per-service at all.
  # CLUSTERNAME: "<your-cluster-name>"
  # DOMAIN: "<your-domain>"
  APP_ENV: "prod"          # or dev/staging - must match the env you deploy
  CROWDSEC_AGENT_HOST: "sksec-prod_crowdsec:8080"  # <host>:<port>; unset = this default, a bare name is refused
  GID: "1000"
  COLLECTIONS: "crowdsecurity/linux crowdsecurity/traefik"
  LOG_LEVEL: "info"
  LOG_FORMAT: "json"
  CROWDSEC_CPU_LIMIT: "0.5"
  CROWDSEC_MEMORY_LIMIT: "512M"
  CROWDSEC_CPU_RESERVATION: "0.1"
  CROWDSEC_MEMORY_RESERVATION: "128M"
  BOUNCER_CPU_LIMIT: "0.25"
  BOUNCER_MEMORY_LIMIT: "256M"
  BOUNCER_CPU_RESERVATION: "0.05"
  BOUNCER_MEMORY_RESERVATION: "64M"
  HEALTH_CHECK_INTERVAL: "30s"
  HEALTH_CHECK_TIMEOUT: "30s"       # a cold NFS-backed db took 33s once after a reboot; START_PERIOD covers that
  HEALTH_CHECK_RETRIES: "5"
  HEALTH_CHECK_START_PERIOD: "5m"   # failures in this window do not count; the first pass ends it
  LOG_MAX_SIZE: "10m"
  LOG_MAX_FILES: "3"

  # optional
  CROWDSEC_BOUNCER_API_KEY: ""   # auto-generated and persisted if unset
  CROWDSEC_TIMEOUT: "10"
  INSTANCE: "primary"
  TRAEFIK_HA_MODE: false         # true pins crowdsec to the traefik.acme.master node
  ALLOWLIST_CIDRS: []            # operator-owned IPs/CIDRs never to ban
  LAPI_ALLOWLIST_ENABLED: true   # sync ALLOWLIST_CIDRS into a LAPI allowlist (all decisions, CAPI too)
  LAPI_ALLOWLIST_NAME: "sksec-operator"  # the LAPI allowlist the deploy owns
  LAPI_WAIT_SECONDS: 300         # wait for the crowdsec task and LAPI before failing
  CROWDSEC_IMAGE: ""             # default crowdsecurity/crowdsec:v1.8.3@sha256:37c8e8... (pin another here, 1.7.8 or newer)
  CROWDSEC_ALLOW_VULNERABLE_IMAGE: false  # true only to deploy a CROWDSEC_IMAGE older than 1.7.8 for one run
  BOUNCER_MODE: plugin           # plugin (Traefik local plugin) | forwardauth (old container, one release); see "Bouncer mode"
  BOUNCER_UPDATE_INTERVAL_SECONDS: 60  # plugin: seconds between LAPI decision pulls
  BOUNCER_UPDATE_MAX_FAILURE: -1  # plugin: -1 (default) never refuses on LAPI failure; N = refuse every request after N failed pulls
  BOUNCER_LOG_LEVEL: INFO        # plugin: DEBUG | INFO | WARN | ERROR (in Traefik's log)
  BOUNCER_CLIENT_TRUSTED_IPS: [] # plugin: clients that bypass the bouncer entirely
  BOUNCER_ROLL_TRAEFIK: true     # plugin, skfenceha: roll Traefik when the middleware changed (see "Deploy order")
  APPSEC_ENABLED: false          # plugin only: CrowdSec AppSec (WAF) on 7422 inside the overlay; see "AppSec (WAF)"
  APPSEC_GENERIC_RULES: false    # AppSec: also crowdsecurity/appsec-generic-rules (more false positives)
  APPSEC_BODY_LIMIT: ""          # AppSec: body bytes sent to AppSec; unset = plugin default 10 MiB, 0 = none
  APPSEC_CONFIGS: []             # AppSec: appsec_configs; empty = [crowdsecurity/virtual-patching] ([crowdsecurity/appsec-default] with APPSEC_GENERIC_RULES)
  BOUNCER_IMAGE: ""              # forwardauth: default docker.io/fbonalair/traefik-crowdsec-bouncer:0.5.0
  BOUNCER_REPLICAS: 1            # >1: that many bouncers, one per node (see "Bouncer resilience")
  BOUNCER_HEALTHCHECK: false     # true: explicit, tunable healthcheck on the bouncer
  BOUNCER_HEALTH_CHECK_INTERVAL: "10s"
  BOUNCER_HEALTH_CHECK_TIMEOUT: "5s"
  BOUNCER_HEALTH_CHECK_RETRIES: 3
  BOUNCER_HEALTH_CHECK_START_PERIOD: "20s"
  BOUNCER_TRUSTED_PROXIES: []    # proxies whose X-Forwarded-For the bouncer believes (see "Client IP")
  DATA_NODE: ""                  # node hostname; pins crowdsec + the local LAPI db there (see "Moving the LAPI db off NFS")
  CROWDSEC_DB_PATH: ""           # default /var/data/runtime/sksec-<env>/crowdsec-db (NFS); a local path requires DATA_NODE

# optional - override this cluster's sksec overlay network (defaults shown
# are this framework's reserved range; must stay unique per
# v1/tests/test_unique_subnets.py)
sksec_prod_networks:
  - name: "sksec-prod"
    subnet: "172.16.242.0/24"
  - name: "cloud-public-prod"
    subnet: "172.16.200.0/24"
```

## Moving the LAPI db off NFS

The CrowdSec LAPI's SQLite db was the hot path in `forwardauth` mode:
`fbonalair/traefik-crowdsec-bouncer` queries it for every protected request
and writes `last_pull` on every query. In `plugin` mode (the default) each
Traefik task only pulls the decision stream every
`BOUNCER_UPDATE_INTERVAL_SECONDS`, so the load is a few queries a minute, but
the LAPI still answers the agents and `cscli`, and local disk is still the
right home for it. The rest of this section was written for the forwardauth
load. On the legacy default path (`/var/data/runtime/sksec-<env>/crowdsec-db`,
NFS) that write serializes under load; once a lookup exceeds
`CROWDSEC_TIMEOUT` (default 10s) the bouncer fails CLOSED (403), which
takes down every CrowdSec-protected route, not just slow ones.

`sksec.DATA_NODE` + `sksec.CROWDSEC_DB_PATH` move the db to local disk on
one pinned node, the same pattern `sksso.DATA_NODE` uses for postgres/redis:

```yaml
sksec:
  DATA_NODE: <node hostname>          # also an inventory host
  CROWDSEC_DB_PATH: /var/lib/sksec/crowdsec-db
```

- `DATA_NODE` pins the crowdsec service to `node.hostname == <DATA_NODE>`
  ONLY -- it replaces the HA-mode `traefik.acme.master` constraint rather
  than combining with it, even when `TRAEFIK_HA_MODE` is also set (the
  bouncer stays floating either way). `skfenceha`'s manager selection is an
  ordered failover pick, not guaranteed to land the acme-master label on
  any fixed hostname, so ANDing both constraints together made the
  service permanently unschedulable ("no suitable node") the moment they
  disagreed, with no self-heal (found live on the skstack06 lab,
  2026-10-25). Without `DATA_NODE`, HA mode still pins to whichever
  manager currently holds the `traefik.acme.master` label, unchanged.
- A path outside `/var/data` is local: the deploy creates it on `DATA_NODE`
  (owner root, mode 0750, never recursive) and no longer creates the old
  `/var/data/runtime/.../crowdsec-db` path. The play fails if the path is
  local but `DATA_NODE` is empty: local data on a floating service is an
  empty db after the next reschedule.
- The CrowdSec **config** dir (`/var/data/runtime/sksec-<env>/crowdsec-config`:
  machine credentials, hub data, collections, `acquis.yaml`) is NOT moved by
  this knob. It is small and read-mostly, not the hot path that fails
  closed; move it separately and deliberately if ever needed.
- With `DATA_NODE` set, the deploy also sets `db_config.use_wal: true` in
  `config.yaml` (`tasks/enable_wal.yml`). WAL is only safe once the db is
  local: SQLite's own documentation says its shared-memory-file locking is
  unreliable on network filesystems, so this is never applied on the NFS
  path.
- **If the db is ever fresh** (a brand-new empty file at the configured
  path, e.g. a first install, or a migration skipped): the bouncer does NOT
  stay broken. CrowdSec's own entrypoint re-registers `BOUNCER_KEY_traefik`
  from `sksec.env` at every container start and never re-keys an existing
  one (see "Bouncer key" above), so a fresh db still gets a working bouncer
  key automatically, using the same persisted key Traefik's bouncer already
  has. What a fresh db loses is accumulated local bans and CAPI/console
  sync state, not bouncer auth, which is why migrating the real db file
  (below) is still the right default, not a required one.

### Migrating a running instance

Moving a live db off NFS needs no outage if you pre-stage the copy with a
live SQLite backup, then let the deploy's own brief service restart (the
same restart every `sksec` redeploy already does) pick up the new path.
`<old>` is `/var/data/runtime/sksec-<env>/crowdsec-db/crowdsec.db`, `<new>`
the local path you set; run the backup and checks on `DATA_NODE`, which
mounts both.

1. Create the local directory first (owner root, mode 0750):
   `mkdir -p $(dirname <new>) && chmod 0750 $(dirname <new>)`.
2. Hot backup while crowdsec keeps running (SQLite's backup API is a
   consistent live snapshot, not a raw file copy):
   `docker exec <crowdsec container> sqlite3 /var/lib/crowdsec/data/crowdsec.db ".backup '/tmp/crowdsec.db.bak'"`,
   then copy `/tmp/crowdsec.db.bak` out to `<new>` (it is the container-internal
   path; find the host side via the bind mount, or `docker cp`).
3. Verify by table row counts on both copies before cutover, not just file
   size: `sqlite3 <db> "select count(*) from bouncers; select count(*) from decisions; select count(*) from machines;"`.
   A lower count on the new copy after the backup step means something
   wrote to the old db after the backup was taken; redo the backup.
4. Set `DATA_NODE` and `CROWDSEC_DB_PATH` in the vault and deploy. The
   stack deploy's own forced `docker service update --force` on `crowdsec`
   restarts it against the new bind mount; this is the same brief restart
   window every redeploy already has, not a new outage. Check: the
   crowdsec task runs on `DATA_NODE` with the new bind source (`docker
   service inspect`), and `cscli bouncers list` still shows the existing
   bouncer with a `last_pull` shortly after start (no re-registration
   needed; same db, same bouncers table row).
5. Verify the bouncer itself: a known-good IP gets 200, a `cscli decisions
   add --ip <test IP>` gets 403, then `cscli decisions delete --ip <test
   IP>` gets 200 again.
6. Rename the old db dir, never delete it:
   `mv <old-dir> <old-dir>.STALE-moved-to-<node>-local-<date>`, then put a
   guard file at the old path (`touch <old-dir>`) so a deploy from an old
   template (DATA_NODE accidentally unset) fails loudly instead of
   starting against an empty NFS dir. The STALE copy stays until a
   separate, deliberate cleanup.

## Deployment

```bash
ansible-playbook -i envs/prod/inventory.ini \
  framework/v1/ansible/core/sksec/deploy_sksec-prod.yml \
  -e target_manager_group=swarm_managers \
  --vault-password-file ~/.vault_pass_env/.<instance>_prod_vault_pass
```

## Manual cscli commands

`src/sksec/crowdsec_commands` (and the templated `crowdsec_commands.j2`)
list common `cscli` invocations for installing collections, updating the
hub, and adding/removing IP decisions.

## Data directories

A deploy creates this role's data directories only when they are missing. It
never changes the owner, group or mode of an existing one, because the service
that writes it owns it after the first start. If a directory has the wrong
owner, fix it by hand once.
