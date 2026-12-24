# skapp: bring your own app

Run an app of your own (a container image from a registry, or a process already running on
the host) behind the estate's edge, with a hostname, TLS and the login gate, from one small
file. skapp is a generic role: it knows nothing about your app, only the file you write.

It needs an edge. skapp adds routes to [skfence](../../core/skfence/README.md) (Traefik) and,
for the `sso` visibility, expects the SSO middleware that
[sksso](../sksso/README.md) provides. It does not create DNS records or tunnel routes: that
is the door's job, or yours.

## The 5 minute version

1. Write `apps/hello.yml` in your instance repo (the file name must equal `name`):

   ```yaml
   schema: 1
   name: hello
   image: traefik/whoami:v1.12.0@sha256:c4717a8d1f0134a7444e24f881160e033991f23027c6c5a9a3f8fd22e70d1d44
   port: 80
   visibility: sso
   ```

2. Deploy it. One run deploys one app:

   ```bash
   ansible-playbook -i envs/prod/inventory.ini \
     framework/v1/ansible/optional/skapp/deploy_skapp-prod.yml \
     -e skapp_app=hello -e skapp_apps_dir=$PWD/apps \
     --vault-password-file ~/.vault_pass_env/.<instance>_prod_vault_pass
   ```

3. Open `https://hello.<your domain>` (see "Hostnames"). With `visibility: sso` you are asked
   to log in first.

To remove it again: the same command with `-e skapp_state=absent`. That removes the app's
stack (or route) and its secrets and keeps its data under `/var/data/skapp-prod/hello/`.

The `sk-estate` tool wraps these steps (`sk-estate app add`) and picks the right settings for
your profile; the play below is what it runs.

## The app file

`apps/<name>.yml`. Unknown keys are refused, and so is `ports`: an app is reached only through
the edge, never by a published port.

| Field | Type | Default | Rule |
|---|---|---|---|
| `schema` | int | `1` | must be 1 |
| `name` | string | required | lower case letters, digits and `-`, 2 to 32 characters, starts with a letter, equals the file name, not a reserved name (`sso`, `traefik`, `www`, `capauth`, or the name of any framework role) |
| `kind` | `container` or `host` | `container` | see "Two kinds" |
| `image` | string | required for `container`, forbidden for `host` | an exact version: no `latest`, no tag-less name, no major-only tag (`nginx:1`). Add `@sha256:<digest>` so the tag cannot be repointed (recommended; without it the play warns) |
| `port` | int | required | 1 to 65535: the container port, or the host port for `host` |
| `visibility` | `sso`, `public`, `private`, `private-sso` | `sso` | see "Who can open it" |
| `hostname` | string | the `name` | one DNS label, at most 55 characters, and not a reserved name (`sso`, `traefik`, `www`, `capauth` or a framework role name): a private app could otherwise shadow the real SSO host |
| `health` | string | none | a path starting with `/`; Traefik takes the app out of rotation while it fails |
| `env` | map of string to string | `{}` | keys look like `LOG_LEVEL`; a key containing `password`, `secret`, `token` or `key` is refused, use `secrets` |
| `secrets` | list of names | `[]` | container only; see "Secrets" |
| `secret_env` | bool | `false` | container only; see "Secrets" |
| `volumes` | list of `<subdir>:<path>[:ro]` | `[]` | container only; see "Data" |
| `command` | list of string | image default | container only; must not contain a secret value |
| `replicas` | int | `1` | 0 to 3, container only |
| `resources` | `{cpus, memory}` | `{cpus: "0.50", memory: "512M"}` | limits for the container |

The validator is `app_schema.py` in this directory: standard library plus PyYAML, no Ansible.
Run it by hand to check a file before deploying:

```bash
python3 framework/v1/ansible/optional/skapp/app_schema.py apps/hello.yml
```

It prints one JSON object (`ok`, `errors`, `warnings`, `effective`) and exits 1 when the file
is not valid. The play runs the same file first and refuses to continue on any error.

## Two kinds

**`container`** (default): a Swarm stack `skapp-<name>-<env>` with one service `app` on one
edge network and nothing else. No port is published. Traefik finds it through its labels. The
edge network is the shared `cloud-public-<env>` by default, or the app's own network with
`NETWORK_MODE: per_app` (see "Network isolation").

**`host`**: for a process that already runs on the machine (outside Docker). No Swarm service
is created. The play writes a route file `skapp-<name>.yml` into skfence's dynamic directory
(`/var/data/config/skfence-<env>/dynamic/`), pointing at `http://<gateway>:<port>`, where the
gateway is the `docker_gwbridge` address on the host (read at deploy time, or
`skapp.HOST_GATEWAY`). Make the process listen on that address:

- On `127.0.0.1` only: the edge cannot reach it.
- On the gateway address: only containers (the edge) can reach it. This is the setting to use.
- On `0.0.0.0`: it works, but anything that can reach the machine can reach the app directly
  and skip the gate. Only acceptable with the optional host firewall switched on.

Switching an app between kinds is safe: the play removes the old stack or route.

## Who can open it

| `visibility` | Who gets in | Middlewares, in order |
|---|---|---|
| `public` | anyone | `default@file` |
| `sso` | anyone who logs in through the SSO gate | `default@file`, `authentik@file` |
| `private` | only clients on the private network (a tailnet) | `private-allowlist@file`, `default@file` |
| `private-sso` | private network clients who also log in | `private-allowlist@file`, `default@file`, `authentik@file` |

A private app has a router rule of the form
``Host(`x`) && (ClientIP(`<private range 1>`) || ClientIP(`<private range 2>`))``, so a request
from anywhere else does not match it at all, and the allow list middleware is a second lock.
The rule reads the connection's own source address, never `X-Forwarded-For`.

The estate's own settings can tighten what a file asks for, without the file changing (the
"effective visibility", decided by `effective_visibility` in `app_schema.py`):

- `TAILNET_ONLY: true`: `sso` becomes `private-sso`, `private` stays, and `public` is refused.
- `PRIVATE_CLIENT_CIDRS: []`: `private` and `private-sso` are refused (nobody could match).
- `PRIVATE_CLIENT_CIDRS` may not match every address (a `/0`), overlap loopback or link-local, or
  overlap a range Docker or the framework uses, because a request from the tunnel connector or a
  container would then pass the private rule. The play reads those ranges from **every manager** at
  deploy time (read-only, also in `--check` mode) and merges them, because Traefik can run on any
  manager and a local bridge or the daemon's pools exist only on their own node (worker nodes are
  not read: Traefik never runs on one). Per manager: Swarm's address pool (`docker info`; all of
  `10.0.0.0/8` when none was set), the daemon's `default-address-pools` (Docker's built-in bridge
  pools, `172.17.0.0/16` to `172.31.0.0/16`, when it has none), and the subnet of every Docker network
  on the node, so the per-app networks Traefik joins count. The validator adds the `APP_SUBNETS` and
  registry subnets it was given and the framework's own `172.16.0.0/16` overlay block. A range such as
  `192.168.0.0/16` is refused only when one of those really overlaps it. An operator on a `10.x` LAN
  who moved the Swarm pool (`swarm.default_addr_pool`, for example to `172.30.0.0/16`) can list that
  LAN, and the moved pool itself is refused. If the ranges cannot be read completely (a manager is
  unreachable or exits non-zero, a manager Docker lists is missing from the inventory group, Docker does not answer, a base network is missing, the output is not
  understood) the old fixed list applies (`10.0.0.0/8` and `172.16.0.0/12`) and the play warns that it
  did. The check runs at `skapp` deploy time: a network with an explicit subnet created later inside a
  listed range is only caught at the next `skapp` deploy.
- `PRIVATE_CLIENT_CIDRS` may not hold an IPv6 range that embeds IPv4 addresses. `::ffff:0:0/96`
  (IPv4-mapped) is a real bypass: Traefik matches it as every IPv4 client. `::/96`, NAT64
  (`64:ff9b::/96`, `64:ff9b:1::/48`), 6to4 (`2002::/16`) and Teredo (`2001::/32`) are not matched as
  IPv4 by Traefik and are refused as a precaution, as is any range that contains or sits inside one.
  List the IPv4 network itself. This check does not depend on the live read.
- `PRIVATE_CLIENT_CIDRS` may not hold a very broad public prefix: a network outside private-use
  space (RFC 1918, `100.64.0.0/10`, `fc00::/7`) must be `/16` or narrower for IPv4 and `/48` or
  narrower for IPv6, otherwise a "private" app would be open to a large part of the internet. List
  the narrower networks your clients come from. Private-use ranges are judged by the overlap rules
  above, not by their size.

## Hostnames

The app's name is one DNS label: `<hostname or name>.<DOMAIN>` when `skapp.CLOUDFLARED` is
`true` (flat names, needed behind Cloudflare's free certificate), otherwise
`<label>.<CLUSTERNAME>.<DOMAIN>`. In `dev` and `staging` the label gets an `-<env>` suffix.
`CLOUDFLARED` is the framework's existing name for "flat hostnames" and means the same here as
in every other role.

## Secrets

List the names in the app file and put the values in the vault:

```yaml
# apps/notes.yml
secrets: [DB_PASSWORD]
```

```yaml
# vault: skapp-prod_vault.yml
skapp:
  apps:
    notes:
      secrets:
        DB_PASSWORD: "<the value>"
```

Each secret becomes a Swarm secret `skapp-<name>-<env>-<NAME>-<hash>` mounted at
`/run/secrets/<NAME>`, and the container gets `<NAME>_FILE=/run/secrets/<NAME>`. Many images
read their password that way (`POSTGRES_PASSWORD_FILE`, `MYSQL_ROOT_PASSWORD_FILE`, and so
on). No value appears in `docker service inspect`, a process list or a log.

An image that only reads a plain environment variable needs `secret_env: true`. The values are
then ALSO written to a root-only env file (`/var/data/config/skapp-<env>/<name>/secrets.env`,
mode 0600, single-line values only) that the stack references with `env_file`, so they never
appear in the stack file. They are still set as `<NAME>` environment entries on the service,
which anyone with Docker access on the host can read with `docker service inspect`. Use it only
when you must.

Changing a value creates a new secret version and rolls the service onto it. The play then
removes the versions no service uses any more. A missing or empty value stops the deploy,
naming the secret (never its value). The vault value must not appear in `command`.

## Data

`volumes: ["data:/var/lib/app"]` mounts `/var/data/skapp-<env>/<name>/data` into the container.
The directory is created owned by root with mode 0755. If the image runs as a non-root user,
give that user the directory once (`chown 1000:1000 /var/data/skapp-prod/<name>/data`).
`-e skapp_state=absent` never touches it.

## The edge it needs

Before routing anything the play checks that skfence's `dynamic/middlewares.yml` defines every middleware
the router names (`default`, `authentik`, `private-allowlist` by default) and refuses to
deploy otherwise, because a router naming a missing middleware silently drops the route. If
that happens, deploy or update skfence first. A route file named `skapp-*.yml` is skapp's:
skfence's own `EXTRA_DYNAMIC_FILES` must not write the same name.

## Network isolation (`NETWORK_MODE`)

By default every app joins the shared overlay `cloud-public-<env>`, which also carries the SSO
and the intrusion-prevention services. Only Traefik enforces visibility, so a container on that
network can open another app's container port directly and skip the gate and the private allow
list, and can reach the other services' own ports.

`NETWORK_MODE: per_app` gives each container app its own overlay, `skapp-<name>-<env>-edge`,
and the app joins nothing else. Only Traefik is attached to that network, so the edge is the
only thing that can reach the app, and a compromised app has no route to its neighbours or to
the SSO. Egress to the internet is unchanged (it goes through `docker_gwbridge`).

Three steps, in this order, for each app (the estate lists each app once in two places):

1. `skapp.APP_SUBNETS: {<name>: <subnet>}`: a free RFC 1918 IPv4 subnet (10/8, 172.16/12 or 192.168/16) for the app's network
   (a network address, `/16` to `/24`). The app file check refuses a subnet that has host bits,
   overlaps one in `v1/ansible/shared/networks` (`python v1/scripts/networks_registry.py --free`
   lists free ones) or overlaps another app's entry. It cannot see networks outside the framework
   (your own, or the host's), so also check `docker network ls` on the node.
2. `skfence.EXTRA_NETWORKS`: add `{name: skapp-<name>-<env>-edge, subnet: <the same subnet>}`
   and redeploy skfence. Traefik joins every network listed there; nothing else changes in
   skfence. **Add every app's network in one skfence redeploy, inside a maintenance window:**
   skfence runs one host-mode Traefik task that is replaced stop-first on each redeploy, so every
   app on the node is briefly down each time. skfence also refuses the new subnets while its
   dashboard uses the LAN fallback allow list (`DASHBOARD_AUTH_MODE: lan`, or `basic` without
   `DASHBOARD_AUTH_HASH`), because 172.16.0.0/12 and 10.0.0.0/8 overlap them: set
   `DASHBOARD_AUTH_MODE: sso` (or `basic` with a hash), or `DASHBOARD_CLIENT_CIDRS`, or narrow
   `DASHBOARD_FALLBACK_ALLOW_CIDRS`. The legacy default only warns. (An estate that already lists a network there, such as the tunnel connector's, keeps
   that entry.)
3. Deploy the app. The play creates the network if it is missing, then refuses to deploy until
   Traefik is attached to it (`-e skapp_skip_edge_check=true` skips that check). A re-deploy
   moves a running app from `cloud-public-<env>` to its own network: a short blip while the
   service restarts. Going back to `shared` is the same move the other way.

What it needs and what it changes:

- Needs skfence (single Traefik). skfenceha has no `EXTRA_NETWORKS`, so `per_app` is refused
  there until it does.
- An app that must call the SSO from its back-channel (OIDC token exchange) uses the SSO's public
  URL, which goes out through the host and back in through Traefik. The shared overlay is no
  longer a way to reach it by service name.
- Removing an app leaves its network behind (Traefik is still attached). Take it out of
  `EXTRA_NETWORKS`, redeploy skfence, then `docker network rm skapp-<name>-<env>-edge`.
- `host` apps are not affected by the mode; the host firewall role's `BRIDGE_POLICY: restricted`
  covers them (see its README).

## Configuration (vault)

`optional/group_vars/<env>/skapp-<env>_vault.yml`, key `skapp`. Every key is optional.

```yaml
skapp:
  CLOUDFLARED: false            # true: <label>.<DOMAIN>, flat names
  CLUSTERNAME: ""               # default: the inventory cluster_name
  DOMAIN: ""                    # default: the inventory domain
  PRIVATE_CLIENT_CIDRS: []      # default: the tailnet ranges in vars/defaults.yml; [] refuses private apps
  DEFAULT_MIDDLEWARE: default@file
  SSO_MIDDLEWARE: authentik@file
  PRIVATE_MIDDLEWARE: private-allowlist@file
  HOST_GATEWAY: ""              # default: the docker_gwbridge gateway, read at deploy time
  TAILNET_ONLY: false           # true: sso -> private-sso, public refused
  NETWORK_MODE: shared          # per_app: each container app on its own edge network, see "Network isolation"
  APP_SUBNETS: {}               # per_app: {<app name>: <free private subnet>}
  apps:
    notes:
      secrets: {DB_PASSWORD: "..."}   # values for the app's `secrets` names
```

Run inputs (extra vars, not vault): `skapp_app` (the app name), `skapp_apps_dir` (the folder
holding the app files), `skapp_state` (`present`, the default, or `absent`).

## Known limits

- One app per run. The hostname must be unique across apps: two files with the same
  `hostname` would fight for one router.
- Secret names carry a short hash of the value, so a very weak secret could be guessed from
  the name. Use generated values.
- Swarm limits a secret name to 64 characters: the validator refuses a `name` plus secret
  name that is too long.
- skfence's default Content Security Policy applies to every app. An app that loads
  third-party scripts or fonts is blocked until `skfence.SECURITY_HEADERS` is set.
- `private` trusts the whole private network, including devices shared into it and anything
  another node forwards to this host's 80 and 443.
- Containers on the node can reach a `host` app directly through `docker_gwbridge`, without the
  edge or its gate, unless the host firewall role runs with `BRIDGE_POLICY: restricted`; even then
  every container with a `docker_gwbridge` endpoint (all Swarm containers) can reach the port,
  because Traefik cannot be told apart from them by address. Do not rely on `visibility` to
  protect a host app from other containers.
- A `host` app may not use a framework or Docker port (2375, 2376, 2377, 4789, 7946, 8082,
  9100), and `skapp.HOST_GATEWAY` may not be loopback or link-local.
- The play does not create DNS records or tunnel routes.

## Tests

`v1/tests/test_skapp_schema.py` (the file rules and `effective_visibility`),
`v1/tests/test_skapp_render.py` (both kinds, every visibility, secrets),
`v1/tests/test_skapp_edge_only.py` (network modes and the byte-identical defaults) and the render gate
(`python v1/tests/render/render_playbooks.py --service skapp`).

## Data directories

A deploy creates this role's data directories only when they are missing. It
never changes the owner, group or mode of an existing one, because the service
that writes it owns it after the first start. If a directory has the wrong
owner, fix it by hand once.
