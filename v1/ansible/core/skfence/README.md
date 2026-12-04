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
middleware is defined by sksec's `dynamic/sksec.yml`, and the bouncer fails closed, so
every router on `default@file` then depends on it. `dashboard-chain` never gets it.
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
