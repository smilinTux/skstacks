# skfenceha

HA (multi-manager) Traefik edge: one ACME-master Traefik (certificate renewal
only, on the manager labeled `traefik.acme.master=true`) plus a `global`-mode
worker tier that does all real routing, with the same error-pages and
certs-dumper sidecars as skfence. **Do not run skfence and skfenceha on the
same cluster.**

## Which manager is the ACME master

The deploy keeps the `traefik.acme.master` label where it is: when exactly one
manager in the target group carries it and that node is Ready and Active, it
stays there. It moves to the manager this run selected only when no manager has
it, more than one has it, or the holder is down or drained. Set
`skfenceha.ACME_MASTER_NODE: <manager>` in the vault to pin it (the deploy fails
if that name is not in the target manager group). skha renders its keepalived
priorities from the same label (ACME master 150), so after the label moves, run
the skha deploy too. Check where it is with
`docker node ls -q | xargs docker node inspect --format '{{.Description.Hostname}} {{index .Spec.Labels "traefik.acme.master"}}'`.

Vault vars, TLS modes, the dashboard host override and access-log header
redaction are documented in `v1/ansible/core/skfence/README.md`; the
published-service catalog entry is in `docs/v1-service-catalog.md`.

**Dashboard protection (`DASHBOARD_AUTH_MODE`)**: the Traefik dashboard and API
(`/dashboard/`, `/api`) always carry exactly one gate, chosen by
`DASHBOARD_AUTH_MODE`:

1. `sso` (the default): the Authentik forward-auth middleware
   (`DASHBOARD_SSO_MIDDLEWARE`, default `authentik@file`) and nothing else.
   No basic-auth middleware and no htpasswd hash are rendered, so the
   dashboard portal tile signs you in through SSO instead of landing on a
   browser basic-auth prompt. The domain-wide forward-auth provider on the
   embedded outpost covers the dashboard host like any other service host
   (bind the group that may see it in Authentik). Needs sksso.
2. `basic`: basic auth from `DASHBOARD_AUTH_HASH` (`htpasswd -nbB user
   password`, or `src/skfenceha/create_user_password.sh`), realm
   `DASHBOARD_AUTH_REALM`. Explicit opt-in for an estate without sksso. With
   no hash it falls back to the `lan` behaviour.
3. `lan`: an ipAllowList admits `DASHBOARD_FALLBACK_ALLOW_CIDRS` (default
   loopback and the RFC 1918 ranges; add a tailnet or VPN range here to reach
   the dashboard over it) and answers 403 to everyone else.

Until 2026-11-14 the default depended on which variables were set: a hash meant
basic auth even when sksso was deployed, which put a 401 in front of the SSO
tile. Set `DASHBOARD_AUTH_MODE: basic` to keep the old behaviour on an estate
that has no sksso, and drop `DASHBOARD_AUTH_HASH` from the vault once the mode
is `sso` (it is ignored there). Until 2026-11-09 the no-gate case rendered an
empty chain, so an estate that never set the hash served its dashboard and API
to the internet.

These are dynamic configuration: a redeploy re-renders them and the workers
reload the files without a restart. Traefik reads the dynamic directories
recursively, hidden directories included, and the first definition of a name
wins, so a leftover `.bak-*` directory inside `dynamic/` or `dynamic_acme/`
shadows every rendered file: the deploy reports changed and the edge keeps
serving the old config. The play refuses to render while one exists (keep
backups under `/var/data/backups`; `skfenceha.ALLOW_DYNAMIC_SUBDIRS: true`
opts out). On shared NFS a write from one manager does not wake the file watch
on the other managers: after a dynamic-only change, `touch` the changed files
on each manager.

**Behind a tunnel or CDN (`TRUSTED_PROXIES` + `DROP_FORWARDED_HEADERS`)**:
`TRUSTED_PROXIES` (list) renders `forwardedHeaders.trustedIPs` on the
worker's `web` and `websecure` entrypoints, so Traefik keeps the
`X-Forwarded-For` a tunnel connector or CDN sends (the real client; the
access log records it as `ClientHost`, which CrowdSec reads; see the sksec
README "Behind a tunnel or CDN"). Traefik then trusts every `X-Forwarded-*`
header from those sources, and an edge such as Cloudflare passes a
client-sent `X-Forwarded-Host` through unchanged: apps that build absolute
URLs from it (Authentik does) can be made to emit links to a forged host.
`DROP_FORWARDED_HEADERS: [X-Forwarded-Host]` removes those headers on the
`websecure` entrypoint before any router (a `drop-forwarded-headers@file`
entrypoint middleware); apps fall back to the `Host` header Traefik routed
on, and Traefik's forwardAuth still sends the real host. Both are static
configuration: restart the workers after changing them. Unset: nothing
renders differently.

**Header name aliases (`ALIAS_HEADERS_STRATEGY`, default `delete`)**: rendered as
`http.aliasHeadersStrategy` on every HTTP entrypoint of both static configs (the
worker's `traefik-worker.yml`: `web`, `websecure`, `metrics`; the ACME master's
`traefik.yml`: `websecure`, `metrics`). The TCP passthrough entrypoints (`ssh`,
`MAIL_ENTRYPOINTS`) stay plain: no HTTP request reaches them. Backends that turn
header names into variable names (PHP, WSGI, CGI, nginx) read `X_Auth_User`,
`X.Auth.User` or `X!Auth!User` as `X-Auth-User`, so a client could send a header
that aliases one a forwardAuth middleware (Authentik) or another middleware sets and
spoof the identity behind it (Traefik advisory GHSA-rf44-j88r-hh8c). Traefik's own
default is `keep`, which does not protect, so the framework sets it explicitly:

- `delete` (default): Traefik drops every request header whose name has a character
  other than a letter, digit or dash before routing. Legitimate underscore headers
  (`X_Request_Id` style) are dropped too.
- `reject`: answer such a request with 400 instead of dropping the header.
- `keep`: the old behavior (headers forwarded as is). Set it only if an app behind
  this edge really relies on underscore or dotted header names.

Any other value fails the play before anything is rendered. Needs Traefik v3.7.12 or
later (the default image is); an older `TRAEFIK_IMAGE` pin does not know the option.
It is static configuration; the skfenceha deploy restarts `traefik-acme` and
force-updates `traefik-worker`, so it applies on the next deploy.

```yaml
skfenceha:
  ALIAS_HEADERS_STRATEGY: delete   # keep | delete | reject
```

**Error pages (`ERROR_PAGES_DEBUG`, default `off`)**: the `error-pages` service answers
every 4xx and 5xx the default chains catch, and the root domain, for anonymous visitors.
With `off` the page carries the status code, a title and a short message, nothing else:
no debug panel, no hidden markup, and the server makes no Docker API call. No
`error-pages-docker-proxy` service and no `error-pages-docker` network are rendered.

`on` adds a debug panel (request, container, node and cluster details: every node's
hostname, role and labels, and every network). It is hidden by CSS only, so anyone who
gets an error page can read it: turn it on for a troubleshooting window, not on an edge
reachable from the internet. With `on`, the stack also runs `error-pages-docker-proxy`, a
read-only Docker API proxy that error-pages reaches over a private internal network. It
allows only `NODES` and `NETWORKS` (GET); `SWARM` (join tokens), `CONTAINERS` (env, logs
and files of every container), `SERVICES` (a path prefix that also serves every service's
full spec, env included, and `/services/<id>/logs`), `VOLUMES`, `EVENTS`, `VERSION` and
`PING` are off, so the panel lists no services or stacks. Any other value fails the
play before anything is rendered. The deploy uses `docker stack deploy --prune`, so turning
it off removes the proxy service on the next deploy.

Do not use `docker service rollback <stack>-<env>_error-pages` to undo a deploy that
changed this: it restores the service's previous spec, which can be the old debug panel
(an older image, `ERROR_PAGES_DEBUG=on`, a `SOCKET_PROXY_URL` to a proxy that may no
longer exist). Roll back by redeploying the previous framework pin or knob value instead.

```yaml
skfenceha:
  ERROR_PAGES_DEBUG: off   # off | on
```

**Docker socket proxy (`WORKER_DOCKER_PROVIDER_ENABLED`, default `false`)**: Traefik reads
Swarm state through `socket-proxy` (tecnativa/docker-socket-proxy, one per manager) on
`cloud-socket-proxy-<env>`. By default both Traefik roles run the swarm provider only, and
the proxy carries the same set as skfence: `POST` 0, `EVENTS` 0, and GET on `SERVICES`,
`TASKS`, `NETWORKS`, `NODES` (`VERSION` and `PING` stay on, the image's default; the swarm
provider calls `/version` on every 15 s poll). Every framework role routes with swarm
(deploy) labels, so nothing in the framework needs more.

The docker provider (Traefik labels on plain containers, not swarm services) runs on the
workers only with `WORKER_DOCKER_PROVIDER_ENABLED: true`, and on the ACME master only with
`ACME_DOCKER_PROVIDER_ENABLED: true`. While either is true the proxy also opens
`CONTAINERS` and `EVENTS` (the template derives both from the two knobs, so they cannot
drift apart). `CONTAINERS` opens every GET under `/containers`: env, logs, files
(`/archive`) and whole filesystems (`/export`) of every container on that manager, for
anything that reaches the proxy. Note also that the proxy network spans managers, so a
docker provider may list containers through another manager's proxy and miss a
standalone container: it was never reliable on HA.

What stays readable on that network either way: each proxy section is a path prefix, so
`SERVICES` also serves every service's full spec (`ContainerSpec.Env` included) and
`/services/<id>/logs`, and `TASKS` serves the task specs. The swarm provider needs the
service and task lists, so this proxy image cannot narrow it further: keep secrets out of
service env (use Docker secrets), and keep the network to the Traefik services (it is
attachable, so anyone with Docker access on a node can still join it).

Before the first deploy that carries this default, check read-only that nothing uses the
docker provider: in the Traefik API of a worker (`/api/http/routers`, `/api/tcp/routers`)
no name ends in `@docker`, and on each manager no container with Traefik labels lacks a
`com.docker.swarm.service.id` label
(`docker ps --filter label=traefik.enable=true --format '{{.Names}} {{.Label "com.docker.swarm.service.id"}}'`).
If something does, set the knob. Static configuration: the deploy restarts the workers one
by one, then the proxy.

```yaml
skfenceha:
  WORKER_DOCKER_PROVIDER_ENABLED: false   # true: docker provider on the workers (CONTAINERS and EVENTS on)
  ACME_DOCKER_PROVIDER_ENABLED: false     # true: the same on the ACME master
```

`providers.swarm.network` still names the socket-proxy network. It is only Traefik's
default network for backends without a `traefik.swarm.network` label, every framework
service sets that label, and it is left as is here.

**Backend TLS (`BACKEND_TLS_VERIFY`, default `skip`; `BACKEND_TRANSPORTS`)**: both static
files carry a global `serversTransport` with `insecureSkipVerify: true` while
`BACKEND_TLS_VERIFY` is `skip` (the default, unchanged): every HTTPS backend without a
transport of its own is not verified. `verify` drops that line and keeps the forwarding
timeouts. The play warns on every deploy while it is `skip`. Any other value fails the play.

In the framework the only HTTPS backend is sksso with `SERVER_BACKEND_SCHEME: https`
(Authentik on 9443 with its own self-signed certificate); every other framework backend is
`http` or `h2c` on the overlay, which this setting does not touch. Named transports let one
backend keep an exception while the rest verify. Both edges (skfence and skfenceha) render
them into `dynamic/services.yml`:

- `backend-selfsigned@file`: `insecureSkipVerify` for that one backend.
- `backend-ca-<name>@file`, one per `BACKEND_TRANSPORTS` entry: verifies against the CA
  file and the name in the certificate (`serverName`; swarm backends are reached by task IP,
  which a certificate rarely lists). The play copies each `ca_file` (absolute, or relative
  to the inventory directory) to `backend-ca/<name>.pem` beside the config, mounted
  read-only into both Traefik roles at `/etc/traefik/backend-ca/`. Removing an entry does
  not delete its file. The first time the map is set, Traefik loads the new transport from
  the dynamic file before the stack update adds the mount, and logs an error about the
  missing CA file until it does; harmless, because nothing uses the transport yet.
- Every named transport carries the same `forwardingTimeouts` as the default transport
  (`WORKER_FORWARDING_TIMEOUTS` or the framework defaults): a named transport does not
  inherit them.

A service opts in with the label
`traefik.http.services.<svc>.loadbalancer.serverstransport=<name>@file` (sksso:
`SERVER_BACKEND_TRANSPORT`), a file-provider service with `serversTransport: <name>@file`.

```yaml
skfenceha:
  BACKEND_TLS_VERIFY: skip   # skip | verify
  BACKEND_TRANSPORTS:        # optional
    pve:
      ca_file: traefik/pve-root-ca.crt
      server_name: pve.example.com
```

Moving an estate to `verify`, in this order (each step under the usual deploy gate):

1. Pre-check (read-only): in the Traefik API of a worker (`/api/http/services`), list every
   service whose server URL starts with `https://` and the transport it uses. Each one on
   `default@internal` depends on the global skip and needs a named transport first (sksso
   on 9443 where it is used, plus anything hand-added).
2. Deploy skfenceha at this release, still `skip`. It adds the named transports (rolling
   worker restart).
3. Deploy sksso with `SERVER_BACKEND_TRANSPORT: backend-selfsigned`: the edge first,
   because a label naming a transport the edge does not define breaks that service. Check
   SSO login and one gated app. Point instance-level HTTPS routes at named transports too,
   a `backend-ca-<name>` one where the backend's CA is known.
4. Set `BACKEND_TLS_VERIFY: verify` and redeploy skfenceha. Check SSO, the gated apps and
   the Traefik log for `x509` errors.

Each play checks the other role, on the node it runs on (as sksso's CrowdSec check reads
the edge's middlewares; where nothing can be read it does not check):

- the skfenceha play refuses `verify` while sksso reaches Authentik over `https` with no
  `serverstransport` label. It reads both the live labels of `sksso-<env>_server`
  (`docker service inspect`, read-only: what runs now) and the rendered
  `/var/data/config/sksso-<env>/sksso.yml` (what the next sksso deploy runs), and refuses
  when either one shows it;
- the sksso play refuses `SERVER_BACKEND_SCHEME: https` with no transport when
  `/var/data/config/skfenceha-<env>/traefik-worker.yml` verifies;
- the sksso play refuses a `SERVER_BACKEND_TRANSPORT` that no file in the edge's rendered
  `dynamic/` directory (the framework's `services.yml` and any `EXTRA_DYNAMIC_FILES`)
  defines under `http` `serversTransports` (sksso deployed before the edge). Each file is
  parsed as YAML; one that does not parse is matched by pattern instead.

The sksso checks run first, before anything is written, so a refused sksso run leaves the
previous stack file, secret files, env files and blueprints in place.

Rollback: set
`BACKEND_TLS_VERIFY: skip` and redeploy skfenceha (a rolling worker restart); for one
broken service, point it at `backend-selfsigned@file`.

**Worker resources (`TRAEFIK_WORKER_CPUS` and friends)**: the `traefik-worker`
tier carries every request and TLS handshake of the cluster, and a hard 0.40
CPU limit capped large transfers (a 500 MB WebDAV download held the worker at
the limit and ran near 15 MB/s). Defaults: `TRAEFIK_WORKER_CPUS: "2.00"`,
`TRAEFIK_WORKER_MEMORY_LIMIT: 384M`, `TRAEFIK_WORKER_CPUS_RESERVATION: "0.08"`,
`TRAEFIK_WORKER_MEMORY_RESERVATION: 96M`. The limit applies per manager (the
service is global). A deploy that changes it restarts each worker in turn
(host-mode ports, so expect a brief connection reset per node); a live
`docker service update --limit-cpu` does the same.

**Mail entrypoints (`MAIL_ENTRYPOINTS`)**: `skfenceha.MAIL_ENTRYPOINTS: true`
adds plain TCP entrypoints `smtp` (25), `submissions` (465), `submission`
(587), `imap` (143) and `imaps` (993) to every worker, published in host mode
like 80/443, and a `skmail-proxy-v2` TCP serversTransport (PROXY protocol v2)
to `dynamic/services.yml`. They exist for skmail with `skmail.VIA_TRAEFIK`,
which routes its mail ports through them so mail answers on every worker. The
skmail README ("Behind Traefik (PROXY protocol)") has the deploy order: skmail
first, because a worker cannot bind a port skmail still publishes in host
mode on the same node. Static configuration: the deploy restarts each worker
in turn. Default `false`: nothing renders differently.

**NFS and port 993.** The kernel NFS client takes its source ports from
`sunrpc.min_resvport`..`max_resvport` (665-1023), and 993 is inside that
range. If an NFS mount (`/var/data`) connects first after a reboot, it can own
993, and the worker on that node then loops on "bind 0.0.0.0:993: address
already in use" (no process shows, because it is a kernel socket). The deploy
therefore runs `shared/tasks/nfs_resvport_guard.yml` on every manager. It sets
`max_resvport` just below the lowest published port inside the range (992 with
`MAIL_ENTRYPOINTS`) in `/etc/modprobe.d/sunrpc.conf` (the setting that holds at
boot, since sunrpc loads after systemd-sysctl) and in
`/etc/sysctl.d/96-sunrpc-resvport.conf`, and sets the live value. A socket
already holding the port is reported; remount the share or reboot that node
to free it. Run it alone with `--tags sunrpc`.

**Traefik image (`TRAEFIK_IMAGE`)**: `skfenceha.TRAEFIK_IMAGE` pins the
image for both `traefik-acme` and `traefik-worker` (they move together;
default `traefik:v3.7.19@sha256:...`). A separate `skfence.TRAEFIK_IMAGE`
pins skfence's own single `traefik` service -- the two are different vault
keys under different top-level dicts, not one shared knob, since an
instance can run only one of skfence or skfenceha at a time but the
framework default for each is tracked independently. Pin a digest to stage
a tactical version ahead of or instead of a full framework release.

**CrowdSec on the shared chains**: with `CROWDSEC_ENABLED: true`, `crowdsec-bouncer@file` is in
`default` and `default-no-error-pages` (after the optional `ipwhitelist`, before the rate limit), so
routes that keep raw status codes still refuse banned clients. `default-no-crowdsec` and
`default-no-crowdsec-no-error-pages` (raw status codes, no bouncer) never carry it: they are the
explicit opt-outs, and every app's `-api` router follows its main router's choice. The SSO login,
OAuth and API router (`sksso-server-api`) always gets the bouncer through the default chains, unless
`sksso.API_MIDDLEWARES` or a `sksso.router_middlewares` with no default chain replaces it, in which
case the sksso deploy warns. Deploy the edge before the apps, or an app's `-api` router that names a
chain the edge does not define yet is disabled.

**CrowdSec bouncer plugin (`CROWDSEC_PLUGIN_ENABLED`, default `true`)**:
installs the vendored CrowdSec bouncer Traefik plugin under
`/var/data/config/skfenceha-<env>/plugins-local/` (checksum-verified,
`shared/tasks/traefik_crowdsec_plugin.yml`), mounts it read-only at
`/plugins-local` in BOTH `traefik-acme` and `traefik-worker`, and declares it
under `experimental.localPlugins` in both `traefik.yml` and
`traefik-worker.yml`. Nothing is downloaded at Traefik start; loading it is
inert until sksec (`BOUNCER_MODE: plugin`, its default) defines
`crowdsec-bouncer@file` on top of it in `dynamic/` and `dynamic_acme/`. A
plugin version bump changes the mount source, so the tasks roll onto it.
Deploy skfenceha before sksec (sksec README, "Deploy order and rollback").
`false` removes the block and the mounts; only set it once sksec runs
`BOUNCER_MODE: forwardauth`.

**certs-dumper image (`DUMPER_IMAGE`)**: same convention, pins
`traefik-certs-dumper`'s image (default
`ldez/traefik-certs-dumper:v2.11.4@sha256:...`; v2.10.0 panics
("unsupported key type: ''") on acme.json written by Traefik 3.7+, since
the account KeyType field was dropped -- see CHANGELOG). `skfence.DUMPER_IMAGE`
is the same knob for skfence's own dumper, independent of this one.

**Cert reload without a restart (`traefik-certs-watch`)**: `traefik-worker`
reads `acme.json` once, at container start, and never again -- a cert renewed
or newly issued by `traefik-acme` never reached a running worker without
restarting it (confirmed on a production estate, 2026-10-24; a worker cert expired
on one estate because nothing ever restarted the workers after a renewal).
Fixed by `traefik-certs-watch`: a tiny sidecar (global mode, same placement
as `traefik-worker`, no Docker socket, no network) that runs on every
manager node, polls the shared, read-only `/certs` directory
`traefik-certs-dumper` already writes (previously mounted into
`traefik-worker` but never used), and -- only when the result actually
changes -- (re)writes a `tls.certificates` file (`certs-generated.yml`) into
the same shared `dynamic/` directory `traefik-worker`'s file provider
already watches (`watch: true`). Traefik's own file-provider watch has no
polling fallback and relies on local fsnotify, which a write from a
*different* node never reaches over NFS (the dynamic config directory is
shared NFS too, which is also why a change rendered by Ansible on one
manager needs confirming on every manager before you rely on it); running
this sidecar on every node sidesteps that instead of fighting it, because
each node's own write to the shared file is always a *local* write as far
as that same node's own Traefik watch is concerned. `skfenceha.CERTS_WATCH_IMAGE` and
`skfenceha.CERTS_WATCH_INTERVAL_SECONDS` (default 15) override the sidecar's
image and poll interval; `certs-generated.yml` is a framework-reserved
dynamic file name (an instance's `EXTRA_DYNAMIC_FILES` cannot use it).

**Strict SNI (`DEFAULT_SNI_STRICT`)**: routers use the `default` TLS options in
`tls.yml`. `skfenceha.DEFAULT_SNI_STRICT: true` makes `default` refuse a handshake whose
SNI matches no certificate; unset (`false`), that host is served Traefik's self-signed
default cert. Same knob as skfence.

**Post-quantum TLS (`TLS_CURVE_PREFERENCES`)**: every TLS option, `old` included, sets
`curvePreferences` with the hybrid `X25519MLKEM768` (X25519 + ML-KEM-768, FIPS 203) first and
classical curves after it. Same knob, default and Traefik version rules as skfence; see
[docs/PQC.md](../../../../docs/PQC.md). Verify with `scripts/pqc-tls-check.sh <host>`.

**Instance-owned dynamic files (`EXTRA_DYNAMIC_FILES`)**: the playbooks render
a fixed set of Traefik dynamic files (`routers.yml`, `services.yml`,
`middlewares.yml`, `tls.yml`). An instance that needs routes of its own (for
example a hypervisor web UI that is not a Swarm service) lists extra
templates in `skfence.EXTRA_DYNAMIC_FILES` (or `skfenceha.EXTRA_DYNAMIC_FILES`);
they are rendered into the same `dynamic/` dir right after the fixed files,
in dev, staging and prod alike:

```yaml
skfenceha:
  EXTRA_DYNAMIC_FILES:
    - src: traefik/pve.yml.j2    # relative to the inventory dir, or absolute
      dest: pve.yml              # plain file name under dynamic/
      acme: true                 # skfenceha only: also render into dynamic_acme/
```

- `src` is an absolute path or a path relative to the instance's inventory
  directory (`inventory_dir`, e.g. `envs/prod/`). It is not resolved against
  the playbook's own directory, which is the framework checkout.
- `dest` must be a plain file name ending `.yml` or `.yaml` (no `/`), and may
  not shadow a framework-owned file (`routers.yml`, `services.yml`,
  `middlewares.yml`, `tls.yml`, `sksec.yml`). Every entry is checked before
  anything is written; a bad entry fails the run.
- `acme` (default false) only exists on skfenceha, where the ACME master
  reads `dynamic_acme/`; set it when the ACME master needs to see the router
  (for example to request its certificate). skfence rejects it.
- The templates are rendered with the playbook's variables, so they can use
  `{{ env }}`, `{{ domain }}` and the service's vault vars. Referencing
  framework middlewares (`default@file`) and services works as usual.
- Default (unset or empty): nothing is rendered, no change.
- Removing an entry does not delete the file it rendered; remove the file
  from `dynamic/` (and `dynamic_acme/`) by hand.
