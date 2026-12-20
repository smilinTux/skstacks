# skfence

Single-node Traefik edge: reverse proxy, TLS termination, a
`docker-socket-proxy` sidecar (Traefik never touches `docker.sock` directly),
`certs-dumper`, and branded error pages (see `src/error-pages/README.md`).
Every other service's Traefik labels assume one of skfence or skfenceha is
running.

**Prerequisites**: none. Deploy this (or skfenceha) first on a new cluster.

**Minimal vault snippet** (`core/group_vars/prod/skfence-prod-<domain>-<cluster>_vault.yml`):

```yaml
skfence:
  ACME_ENABLED: false            # true for real Let's Encrypt certs
  # CLOUDFLARE_EMAIL: "changeme@example.com"   # required only if ACME_ENABLED: true
  # CLUSTERNAME / DOMAIN fall back to the inventory's own cluster_name/domain
  # TRAEFIK_IMAGE: ""             # default traefik:v3.7.19@sha256:... (pin a digest here to override)
```

**CrowdSec (opt-in)**: `CROWDSEC_ENABLED: true` puts `crowdsec-bouncer@file` first
in the `default@file` chain, the same switch skfenceha has. Deploy sksec first: the
middleware is defined by sksec's `dynamic/sksec.yml`, so every router on `default@file` then
depends on it (a missing middleware disables the router). What the bouncer does when the CrowdSec
LAPI is unreachable is set by sksec: in plugin mode (the default) a failed pull keeps the last list
and `BOUNCER_UPDATE_MAX_FAILURE: -1` never refuses traffic (fail open); only forwardauth mode, or a
positive `BOUNCER_UPDATE_MAX_FAILURE`, fails closed. `default-no-error-pages` (rendered with
`SHARED_CHAINS_ENABLED`) gets it too, in the same place, so the routes that keep raw status codes
are still refused to a banned client; `default-no-crowdsec`, `default-no-crowdsec-no-error-pages`
(raw status codes and no bouncer, for apps that deliberately skip CrowdSec) and `dashboard-chain`
never get it. Roll the edge out before the apps: an app's `-api` router that names
`default-no-crowdsec-no-error-pages@file` before the edge defines it is disabled.

**SSO API and CrowdSec**: the SSO login, OAuth and API router (`sksso-server-api`) always gets the
bouncer through the default chains (`default-no-error-pages@file`), whatever opt-out the main router
has. Two sksso settings replace that chain and can leave the bouncer out: `sksso.API_MIDDLEWARES`
and a `sksso.router_middlewares` with no default chain in it. The bouncer is not forced there (a
middleware the edge does not define would disable the router), so the sksso deploy prints a warning
when CrowdSec is enabled and the rendered chain has no bouncer.
Default `false` renders the chain exactly as before.

**CrowdSec bouncer plugin**: `CROWDSEC_PLUGIN_ENABLED` (default `true`) installs the
vendored CrowdSec bouncer Traefik plugin under `/var/data/config/skfence-<env>/plugins-local/`
(checksum-verified, `shared/tasks/traefik_crowdsec_plugin.yml`), mounts it read-only at
`/plugins-local` and declares it in `traefik.yml` under `experimental.localPlugins`.
Nothing is downloaded at Traefik start, and loading it is inert until sksec
(`BOUNCER_MODE: plugin`, its default) defines `crowdsec-bouncer@file` on top of it. Deploy
skfence before sksec (sksec README, "Deploy order and rollback"). `false` removes the
block and the mount; only set it once sksec runs `BOUNCER_MODE: forwardauth`.

**TLS options**: every router uses Traefik's `default` TLS options and names none, so a
restarted service never strands HTTP/2 clients on a 421. `DEFAULT_SNI_STRICT: true` makes
`default` refuse a handshake whose SNI matches no certificate; unset (`false`), such a host
gets Traefik's self-signed default cert, as before v2.26.29. Turn it on only where a
wildcard or per-host certificate covers every router (skfenceha has the same knob).

**Post-quantum TLS**: every TLS option sets `curvePreferences` with the hybrid
`X25519MLKEM768` (X25519 + ML-KEM-768, FIPS 203) first, then X25519, P-256, P-384 and P-521
for clients without ML-KEM. `TLS_CURVE_PREFERENCES` replaces the list; `[]` leaves Traefik's
default. Names must be ones the running Traefik knows (v3.5+ for `X25519MLKEM768`, v3.7.10+
for the `SecP*MLKEM*` hybrids). Verify with `scripts/pqc-tls-check.sh <host>`. What this
covers and what stays classical: [docs/PQC.md](../../../../docs/PQC.md).

**Timeouts**: `FORWARDING_TIMEOUTS` (a map) replaces Traefik's
`serversTransport.forwardingTimeouts` entirely (no per-key merge); unset, it stays
`responseHeaderTimeout: 30s`, `dialTimeout: 10s`, `idleConnTimeout: 90s`, the same default
as skfenceha's `WORKER_FORWARDING_TIMEOUTS`. `RESPONDING_TIMEOUTS` (a map) is rendered as
`entryPoints.websecure.transport.respondingTimeouts`; unset, there is no block. Raise
`responseHeaderTimeout` above 30 s when skhub runs Nextcloud Talk with internal signaling
(its long poll holds 30 s, so idle polls got a 504) or takes multi-GB uploads:

```yaml
skfence:
  FORWARDING_TIMEOUTS: {responseHeaderTimeout: 7200s, dialTimeout: 30s, idleConnTimeout: 1800s}
  RESPONDING_TIMEOUTS: {readTimeout: 7200s, writeTimeout: 7200s, idleTimeout: 1800s}
```

The skfence deploy restarts Traefik, so a change applies on the next deploy.

**Header name aliases (`ALIAS_HEADERS_STRATEGY`, default `delete`)**: rendered as
`http.aliasHeadersStrategy` on every entrypoint of `traefik.yml` (`web`, `websecure`, `metrics`). Backends that turn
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
It is static configuration; the skfence deploy restarts Traefik, so it applies on
the next deploy.

```yaml
skfence:
  ALIAS_HEADERS_STRATEGY: delete   # keep | delete | reject
```

**Error pages (`ERROR_PAGES_DEBUG`, default `off`)**: the `error-pages` service answers
every 4xx and 5xx the default chains catch, for anonymous visitors. With `off` the page
carries the status code, a title and a short message, nothing else: no debug panel, no
hidden markup, and the server makes no Docker API call.

`on` adds a debug panel with request, container and host details (container hostname,
image, memory and CPU, environment name). It is hidden by CSS only, so anyone who gets
an error page can read it: turn it on for a troubleshooting window, not on an edge
reachable from the internet. On skfence, error-pages has no Docker API proxy either way,
so the cluster sections of the panel stay empty. Any other value fails the play before
anything is rendered.

```yaml
skfence:
  ERROR_PAGES_DEBUG: off   # off | on
```

**Backend transports (`BACKEND_TRANSPORTS`)**: skfence has no global
`insecureSkipVerify`, so Traefik already verifies every HTTPS backend that has no transport
of its own. That includes sksso with `SERVER_BACKEND_SCHEME: https` (Authentik's own
self-signed certificate on 9443), which needs a named transport here. skfence renders the
same named transports as skfenceha into `dynamic/services.yml`: `backend-selfsigned@file`
(skips verification for one backend) and one `backend-ca-<name>@file` per
`BACKEND_TRANSPORTS` entry (verifies against `ca_file`, absolute or relative to the
inventory directory, copied to `backend-ca/<name>.pem` and mounted read-only at
`/etc/traefik/backend-ca/`, and `server_name`; the first time the map is set Traefik logs a
missing CA file error until the stack update adds the mount, harmless since nothing uses
the transport yet). Each carries the same `forwardingTimeouts`
as the default transport (`FORWARDING_TIMEOUTS` or the defaults). A service opts in with
the label `traefik.http.services.<svc>.loadbalancer.serverstransport=<name>@file` (sksso:
`SERVER_BACKEND_TRANSPORT: backend-selfsigned`). See the skfenceha README, "Backend TLS".

```yaml
skfence:
  BACKEND_TRANSPORTS:        # optional
    pve:
      ca_file: traefik/pve-root-ca.crt
      server_name: pve.example.com
```

**Deploy**:

```bash
ansible-playbook -i envs/prod/inventory.ini \
  framework/v1/ansible/core/skfence/deploy_skfence-prod.yml \
  -e target_manager_group=swarm_managers \
  --vault-password-file ~/.vault_pass_env/.<instance>_prod_vault_pass
```

**Health check**: `curl http://<manager-ip>:8082/ping`; certs-dumper carries
its own container healthcheck.

**Gotchas**: single replica, so there is exactly one ACME lease per cluster.
Run skfenceha instead on a multi-manager cluster that needs HA. Rate limiting
is unconditional (always on) in skfence's own dynamic-middlewares template;
there is no `RATE_LIMIT_ENABLED` toggle here (that knob only exists on
skfenceha).

**Dashboard protection (default)**: the Traefik dashboard and API (`/dashboard/`, `/api`)
always carry a gate. With `DASHBOARD_AUTH_MODE` unset (`legacy`):

1. `DASHBOARD_AUTH_HASH` set (`htpasswd -nbB user password`): basic auth, realm
   `TraefikDashboard`, exactly as before.
2. No hash: LAN only. An `ipAllowList` (`traefikAuth@file`) admits
   `DASHBOARD_FALLBACK_ALLOW_CIDRS` (default loopback and the RFC 1918 ranges; add a
   tailnet or VPN range here to reach the dashboard over it) and answers 403 to everyone
   else. This is what skfenceha does for the same case since 2026-11-09. Until v2.26.40
   skfence rendered an empty chain here, so an estate that never set the hash served its
   dashboard and API to anyone who could reach the edge.

There is no setting that brings the open dashboard back (skfenceha has none either). To
keep reaching it from outside the default ranges, set a hash, use `DASHBOARD_AUTH_MODE:
sso` (below), or list your own client ranges in `DASHBOARD_FALLBACK_ALLOW_CIDRS`. Behind
a tunnel or proxy on a private network the allow list also admits the connector, so the
play prints a warning (it does not refuse the legacy default); see the warning below.

**SSO gate (opt-in)**: skfence can put [sksso](../../optional/sksso/README.md) (Authentik)
in front of apps and its own dashboard on a single node, with the same middlewares
skfenceha has. Every knob below defaults to what skfence rendered before it existed, so
an instance that sets none of them renders byte-identical (a test compares the templates
with a frozen copy of the old ones, with the one intended change above applied to it).

| Key | Default | Effect |
|---|---|---|
| `SSO_MIDDLEWARE_ENABLED` | `false` | Renders `authentik@file`, the forwardAuth middleware to `http://sksso-<env>_server:9000/outpost.goauthentik.io/auth/traefik` (`trustForwardHeader: true`, the `X-authentik-*` response headers), copied from skfenceha. A router that names it is gated by SSO. Needs sksso on the same env. |
| `DASHBOARD_AUTH_MODE` | unset = `legacy` | `legacy`: basic auth from `DASHBOARD_AUTH_HASH`, or the `lan` allow list when the hash is empty (an open dashboard before v2.26.40). `sso`: the dashboard and API carry `DASHBOARD_SSO_MIDDLEWARE` and nothing else. `basic`: basic auth from `DASHBOARD_AUTH_HASH` with realm `DASHBOARD_AUTH_REALM`, or the `lan` allow list when the hash is empty. `lan`: only `DASHBOARD_FALLBACK_ALLOW_CIDRS` get in, everyone else gets 403. Same semantics as skfenceha. |
| `DASHBOARD_SSO_MIDDLEWARE` | `authentik@file` | The middleware `sso` mode attaches. With the default, the play refuses `sso` unless `SSO_MIDDLEWARE_ENABLED: true`, because Traefik disables a router whose middleware does not exist. |
| `DASHBOARD_AUTH_REALM` | `TraefikDashboard` | Basic-auth realm in `basic` mode; empty omits it. |
| `DASHBOARD_FALLBACK_ALLOW_CIDRS` | loopback and RFC 1918 | Allow list for `lan`, and for `basic` or `legacy` (the default) without a hash. |
| `DASHBOARD_CLIENT_CIDRS` | `[]` | Non-empty: the `dashboard`, `dashboard-redirect-http` and `dashboard-redirect-https` rules get `&& (ClientIP(...) \|\| ...)`, so only those client addresses match (for example the tailnet ranges). `ClientIP` reads the connection's remote address, never `X-Forwarded-For`. |
| `PRIVATE_CLIENT_CIDRS` | `[]` | Non-empty: renders `private-allowlist@file`, an `ipAllowList` with no IP strategy (remote address only), for routers that must only answer those clients. |
| `DROP_FORWARDED_HEADERS` | `[]` | Header names removed on the `websecure` entrypoint, before any router or router middleware (forward-auth included) sees the request (`drop-forwarded-headers@file`). Use it with `TRUSTED_PROXIES` behind a tunnel or CDN. |
| `SHARED_CHAINS_ENABLED` | `false` | Renders the chains other roles' labels name, as skfenceha does: `default-no-crowdsec`, `default-no-error-pages`, `default-no-crowdsec-no-error-pages`, `error-pages-all`, `large-upload-buffering`, `upload-chain`, `upload-chain-no-crowdsec`, `skport-headers`, `skai-headers`, `skai-chain`. Without them, routers that name one (sksso's API router names `default-no-error-pages@file`) are disabled by Traefik. Rate limiting stays on in every chain. |
| `SECURITY_HEADERS` | unset | A map of Traefik `headers` options that replaces `default-security-headers` entirely (no per-key merge). Unset keeps skfence's options, including its Content Security Policy. |
| `EXTRA_NETWORKS` | `[]` | `[{name, subnet}]`: extra overlay networks, created with the others (attachable overlays, never deleted) and joined by the `traefik` service only, for example a tunnel connector's own network. A name may not be one of skfence's three networks. |
| `DASHBOARD_REDIRECT_FULL_URL` | `false` | Traefik matches a `redirectRegex` against the whole request URL (scheme, host, path), so the default `^/dashboard$` never matches and `/dashboard` (no slash) falls through to `noop@internal` (HTTP 418). True: `dashboard-redirect@file` matches `^https?://<host>/dashboard` (with or without a query string, which it keeps) and sends a permanent redirect to `https://<host>/dashboard/`, which also works behind a tunnel. False keeps today's rendering. The starter estate sets it. |
| `SKAPP_ROUTES_ENABLED` | `false` | Reserves the `skapp-` prefix: an `EXTRA_DYNAMIC_FILES` dest named `skapp-*.yml` is refused, because skapp renders host app routes under that name. Off: `EXTRA_DYNAMIC_FILES` checks are unchanged. |

The play checks the new knobs before it writes anything: an unknown mode, a drop list or
address list that is not a list of header names or CIDRs, a `SECURITY_HEADERS` that is not
a non-empty map (unset or null keeps the defaults), or an `EXTRA_NETWORKS` entry without a
valid name and subnet fails the run. Boolean knobs count as on only for `true`, `yes`, `1`
or `on` (any case), in the play and the templates alike.

**Warning: proxies and tunnels arrive from one address.** Every request through a tunnel
connector or a proxy reaches Traefik from that connector's address, which sits in an
`EXTRA_NETWORKS` subnet or a `TRUSTED_PROXIES` range. An allow list or `ClientIP` range that
covers that address therefore admits every visitor on the internet. The default
`DASHBOARD_FALLBACK_ALLOW_CIDRS` includes `172.16.0.0/12`, which contains the framework's
overlay subnets, so the play refuses:

- `DASHBOARD_AUTH_MODE: lan`, or `basic` without `DASHBOARD_AUTH_HASH`, when
  `DASHBOARD_FALLBACK_ALLOW_CIDRS` overlaps an `EXTRA_NETWORKS` subnet or a `TRUSTED_PROXIES`
  entry and `DASHBOARD_CLIENT_CIDRS` is empty. Use `sso`, `basic` with a hash, set
  `DASHBOARD_CLIENT_CIDRS`, or narrow the fallback list.
- Any `DASHBOARD_CLIENT_CIDRS` or `PRIVATE_CLIENT_CIDRS` entry that equals, contains or sits
  inside an `EXTRA_NETWORKS` subnet or a `TRUSTED_PROXIES` entry.

These checks only apply once one of the new knobs is set: an instance that sets
`TRUSTED_PROXIES` and nothing else deploys as before. With a client range or a `lan`
style dashboard set, every entry of `TRUSTED_PROXIES` must be a valid address or CIDR.
The legacy default without a hash uses the same allow list but is only warned about, not
refused, so an existing estate keeps deploying: the play prints `WARNING: the dashboard
has no DASHBOARD_AUTH_HASH ...` naming the overlap. Such an estate's dashboard is still
reachable through the tunnel or proxy until it acts on the warning.

`lan`, hashless `basic` and hashless `legacy` (the default) also admit anything relayed
from loopback or the LAN (a host-installed cloudflared or nginx, a LAN reverse proxy not
in `TRUSTED_PROXIES`), which the play cannot see: behind such a relay use `sso` or
`basic` with a hash.

A single-node estate behind a tunnel, gated by sksso (`<door subnet>` is the tunnel
connector's own overlay; the tailnet ranges are the address ranges your tailnet hands
out, by default Tailscale's IPv4 shared address space prefix and its IPv6 prefix):

```yaml
skfence:
  SSO_MIDDLEWARE_ENABLED: true
  SHARED_CHAINS_ENABLED: true
  DASHBOARD_AUTH_MODE: sso
  DASHBOARD_HOST: traefik.example.com
  DASHBOARD_CLIENT_CIDRS: [<tailnet IPv4 range>, "<tailnet IPv6 range>"]
  PRIVATE_CLIENT_CIDRS: [<tailnet IPv4 range>, "<tailnet IPv6 range>"]
  TRUSTED_PROXIES: [<door subnet>]
  DROP_FORWARDED_HEADERS: [X-Forwarded-Host, X-Forwarded-Uri, X-Forwarded-Method,
                           X-Forwarded-Prefix, X-Forwarded-Port, X-Forwarded-Server, X-Real-Ip]
  EXTRA_NETWORKS: [{name: cloud-door-prod, subnet: <door subnet>}]
  SKAPP_ROUTES_ENABLED: true
  DASHBOARD_REDIRECT_FULL_URL: true
```

Why the drop list matters: `authentik@file` keeps `trustForwardHeader: true` (as on
skfenceha), and Traefik keeps every `X-Forwarded-*` header from a trusted proxy, so behind
a tunnel a visitor's forged `X-Forwarded-Uri`, `-Method` or `-Host` would reach the outpost,
which matches its skip-path rules on `X-Forwarded-Uri`. Dropped at the entrypoint,
forward-auth derives them from the request itself. `X-Forwarded-For` and
`X-Forwarded-Proto` are kept. Gotchas: an `sso` app is reachable only by the groups the
sksso forward-auth provider is bound to (sksso README, "Forward-auth catch-all"); skfence's
default Content Security Policy applies to every app behind `default@file`, so an app that
loads third-party scripts or fonts needs `SECURITY_HEADERS`.

**Dashboard/API hostname override**: both skfence and skfenceha's dashboard
+ API router (and its two redirect routers) build
`<name>[-env].<cluster>.<domain>` by default, same as every other router in
the file. Set `skfence.DASHBOARD_HOST` (or `skfenceha.DASHBOARD_HOST`) to a
literal hostname to override just that router group - for an estate whose
dashboard is reachable at a bare `<name>.<domain>` (no cluster segment)
instead. Everything else (`catch-all`, the wildcard routers) keeps building
the normal computed hostname regardless. Default (unset): unchanged.

**skfenceha access-log header redaction**: skfenceha's worker-role Traefik
config (`traefik-worker.yml.j2`, the role that handles all real traffic)
renders a static `accessLog.fields.headers` block. `skfenceha.ACCESS_LOG_HEADERS`
(`{defaultMode: keep|drop|redact, names: {<Header>: keep|drop|redact, ...}}`)
overrides it entirely; unset, the framework default redacts `Authorization`,
`Cookie`, `Set-Cookie`, `X-Api-Key` and `Proxy-Authorization` (`defaultMode:
keep` for everything else) - a behaviour change from relying on Traefik's
own built-in default, see CHANGELOG. skfence has no equivalent (no
`log:`/`accessLog:` block is rendered at all for it).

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
  `middlewares.yml`, `tls.yml`, `sksec.yml`, skfenceha's `certs-generated.yml`,
  and `skmesh-<env>.yml`, which the skmesh playbook renders). Every entry is checked before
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

See `docs/v1-service-catalog.md` for the full published-service catalog.
