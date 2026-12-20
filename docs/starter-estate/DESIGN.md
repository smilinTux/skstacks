# Starter estate: design

Card SE-00 of the starter estate kit: one machine, one command sequence, a door
(a Cloudflare Tunnel, with Tailscale as an add-on since D13), an edge (skfence), a shield (sksec), a gate
(sksso) and the user's own apps. This document fixes the interfaces the build cards
work against. It was written against `origin/main` at `062b8b20`; every "verified"
note names the file it was checked in.

Rules that hold for everything below:

- **No behaviour change for existing estates.** Every new knob defaults to what the
  role does today. A role that does not set a new knob renders byte-identical to
  `062b8b20`, and each card proves that with a test.
- **Every image pinned** (non-floating tag or `@sha256:` digest), no secret on a
  command line, no ansible-vault ciphertext in the tree, no em or en dashes.
- The starter kit is an option beside the multi-node path. Nothing in it is used by
  an estate that does not opt in.

Contents: 1 decisions, 2 verified facts and corrections, 3 decisions with reasons,
4 interfaces per card, 5 supported hosts, 6 file ownership, 7 known limits,
8 needs owner decision, 9 lab checks this design depends on.


Notation: `<tailnet-v4-range>` is the shared address space Tailscale and headscale
assign IPv4 tailnet addresses from (the RFC 6598 block), and `<tailnet-v6-range>` is
Tailscale's default IPv6 tailnet prefix, both as published in Tailscale's documentation.
This doc names them instead of writing the literals because the repository's estate
denylist gate currently rejects any address in that block. Code defaults need the real
literals in exactly one shared place; see section 8.

## 1. Decisions at a glance

| Question | Decision |
|---|---|
| Hostname scheme on a free Cloudflare plan | One label per service, `<label>.<domain>`, through each role's EXISTING `CLOUDFLARED: true` knob (base domain = `DOMAIN`). Settings key `hostnames: flat` (default) or `cluster`. Tunnel profile requires `flat`. No change for existing estates. |
| Private enforcement | The private router itself only matches tailnet clients: rule `Host(...) && (ClientIP(...) \|\| ...)`, plus an `ipAllowList` middleware (`private-allowlist@file`) on the same router. Both read the TCP peer address, never `X-Forwarded-For`, `Host` or SNI. The tunnel connector's peer address is on its own overlay subnet, so a tunnel request never matches a private router. Tunnel ingress never lists a private hostname, and the host firewall drops tailnet source addresses that arrive on any other interface. |
| Tailscale on the host or as a container | Host package from the vendor apt repository, version pinned and held (new role `sktailnet`). |
| Tunnel created by API or pasted token | API first (`skdoor.TUNNEL_SOURCE: api`), pasted dashboard token as fallback (`token`). Both run the same connector with `--token-file` from a Swarm secret. |
| Names | `sk-estate` (tool), `skdoor` (Cloudflare door: tunnel and DNS), `skapp` (bring your own app). New: `sktailnet` (host Tailscale), `skhostfw` (host firewall). None collides with anything in the repo (`git grep` at `062b8b20`). |
| Host firewall | nftables, own table `inet skhostfw`, hooked before Docker's chains. Never touches Docker's chains or `DOCKER-USER`, never `flush ruleset`. Applied in every starter profile, mandatory in `tailnet`. The tailnet interface is not trusted: only 80, 443, SSH and explicit extras are open on it. |
| Sample app | An skapp app file (`apps/hello.yml`, `traefik/whoami` by digest). The existing `skwhoami` role is not usable on the starter (section 2). |
| Bootstrap path | `sk-estate` calls `ansible-playbook` directly with its own lock. It does not wrap `tools/skstacks-deploy` (needs `sk-lock`, which is not in this repo, and fails closed without a snapshot hook). It reuses `probe.yml` `http_checks` for verification. |
| Supported hosts | Ubuntu 24.04 LTS and Debian 13, x86_64 and aarch64. Debian 12 is dropped (Python 3.11; the pinned controller needs 3.12). |
| Default door (2026-12-17, D13) | The Cloudflare door alone: `tunnel` profile, Tailscale off for a new estate unless the answers turn it on, admin pages behind the SSO gate on the tunnel. Tailscale is an optional add-on (private apps, a tailnet-only dashboard, SSH over the tailnet). Existing estates keep their setting. |
| Backups without ZFS | Not in the core path. SE-11 (stretch) adds `sk-estate backup` with restic; until then `doctor` and `status` say plainly what is not backed up. |

## 2. Verified facts and corrections

Facts the spec relies on, checked in the tree:

1. **skfence has no forward-auth middleware.** `v1/ansible/core/skfence/src/config/skfence/dynamic-middlewares.yml.j2` defines `traefikAuth`, `default`, `dashboard-chain`, `rate-limit`, `default-security-headers`, `dashboard-redirect`, `error-pages`, `gzip`. skfenceha's file additionally defines `authentik` (forwardAuth to `http://sksso-<env>_server:9000/outpost.goauthentik.io/auth/traefik`, `trustForwardHeader: true`, the `X-authentik-*` response headers), `ipwhitelist`, `drop-forwarded-headers`, `error-pages-all`, `default-no-crowdsec`, `default-no-error-pages`, `skport-headers`, `skai-headers`, `skai-chain`, `large-upload-buffering`, `upload-chain`, `upload-chain-no-crowdsec`.
2. **skfence is also missing the shared chains** that other roles' labels name. Not in the spec. Example: `v1/ansible/optional/skwhoami/src/config/skwhoami/skwhoami.yml.j2` defaults every router to `default-no-error-pages@file`, and `sksso`'s API router derives `default-no-error-pages@file` from `router_middlewares` (`sksso.yml.j2`, `_api_swap`). Traefik disables a router whose middleware does not exist, so on skfence those routers are dead today. SE-01 ports the chains behind a knob.
3. **skfence's dashboard is open when no hash is set.** skfence renders an empty `traefikAuth` chain and attaches nothing when `DASHBOARD_AUTH_HASH` is empty (`routers.yml.j2`, `dynamic-middlewares.yml.j2`). skfenceha changed the same case to a LAN allow list on 2026-11-09 and defaults to SSO (`skfenceha/README.md`, "Dashboard protection"). skfence was not changed. See section 8.
4. **skfence publishes 80, 443 and 8082 in host mode on every interface** (`skfence.yml.j2`). 8082 is the unauthenticated metrics and ping entrypoint (`traefik.yml.j2`). On a machine with a public address it is reachable from the internet unless a firewall closes it.
5. **skfence already has `TRUSTED_PROXIES`** (both `web` and `websecure`), `DASHBOARD_HOST`, `EXTRA_DYNAMIC_FILES`, `CROWDSEC_ENABLED`, `CROWDSEC_PLUGIN_ENABLED`, `DEFAULT_SNI_STRICT`, `ACME_ENABLED` with `CLOUDFLARE_EMAIL` and `CLOUDFLARE_DNS_API_TOKEN` (`skfence.env.j2`). It lacks `DROP_FORWARDED_HEADERS`, which the sksec tunnel recipe requires together with `TRUSTED_PROXIES` (`v1/ansible/core/sksec/README.md`, "Behind a tunnel or CDN").
6. **Hostnames** are computed per role, not centrally. The pattern is `<svc>[-<env>].<CLUSTERNAME>.<DOMAIN>`. About 15 roles already carry `CLOUDFLARED: true`, which makes the base domain `DOMAIN` (examples: `sksso.sh.env.j2` `BASE_DOMAIN`, `skgym`, `skpayment`, `skrac`, `skhome`, `sksec-web`, `sknet`, `skmesh`, `skvector`; `CHANGELOG.md` records a production instance running on it). Some roles also have a `HOSTNAME` override. skfence uses `DASHBOARD_HOST` instead. `skwhoami` has neither.
7. **sksso on one node needs `placement_use_worker_constraint: false`.** Every sksso service defaults to `node.role == worker` (`sksso.yml.j2`); a single-node swarm has only a manager, so the tasks would stay pending. The knob exists.
8. **sksso's forward-auth catch-all is on by default and bound only to `skadmin`** (`sksso/README.md`, "Forward-auth catch-all"). An `sso` app is therefore reachable only by members of `skadmin`, and a new estate's `skadmin` is empty. The starter adds the bootstrap admin to it (section 4.7, step `gate.admin`).
9. **sksso has no first-admin knob, but `extra_env` passes any variable into `sksso.env` (mode 0600)**, so Authentik's own `AUTHENTIK_BOOTSTRAP_PASSWORD`, `AUTHENTIK_BOOTSTRAP_EMAIL` and `AUTHENTIK_BOOTSTRAP_TOKEN` can be set without changing the role. The default image is `ghcr.io/goauthentik/server:2024.4.2` (tag only); the starter pins a current release by digest through `sksso.IMAGE`.
10. **`tools/skstacks-deploy`** only handles `v1/ansible/optional/<svc>` (the probe path is hard-coded in `skstacks_deploy.py`), runs every `--execute` under `sk-lock`, which this repo does not ship, and aborts without a `snapshot_hook` unless `allow_no_snapshot_hook`. A stranger's machine has none of these, so the starter does not wrap it (decision D10).
11. **v2 exposure files** (`v2/cloud/skmesh/exposure/cloudflared/swarm-cloudflared.yml`, `tailscale/swarm-tailscale.yml`): the cloudflared one passes `TUNNEL_TOKEN` as an environment variable (visible in `docker service inspect`), pins a tag without a digest and runs two replicas on a shared Traefik network. What ports to v1: the image line, `tunnel --no-autoupdate run`, the idea of an overlay network to the edge. What does not: the token in the environment, the shared network (it makes the trusted source a whole shared subnet), and the Tailscale container with `tailscale serve` (D5).
12. **cloudflared supports what the design needs**, checked offline in `cloudflare/cloudflared:2026.11.2` (`tunnel run --help`, `tunnel --help`, container run with `--network none`): `--token-file` (`$TUNNEL_TOKEN_FILE`), `tunnel ready` (calls `/ready` on the metrics server), `--metrics`, `--management-diagnostics`.
13. **Swarm cannot bind a published port to one host address.** A Swarm `PortConfig` has no host IP field, so `mode: host` publishing always listens on every interface. That rules out a "tailnet-bound entrypoint" (D2).
14. **The config template** (`templates/config-repo/`) is copied verbatim into the public template repo, and `config-template-drift` fails until someone republishes that repo by hand. Every `*_vault.yml.example` file needs an encrypted sibling in the published repo. `scripts/scrub-check.sh` rejects RFC 1918 literals in the template (only `10.0.0.1`, `192.168.1.1` and the documentation ranges pass). `CONFIG_SCHEMA` is `1`.
15. **The pinned controller.** CI and the render gate pin `ansible-core==2.21.3` (`.github/workflows/framework-tests.yml`), whose PyPI metadata says `requires_python >=3.12`. Debian 12 ships Python 3.11.
16. **Host-level roles** follow the `deploy_<svc>-<env>.yml` triad with a `# skstacks: every-node` marker (`v1/tests/test_single_manager_deploy.py`), and pin apt packages with `signed-by` sources and a package hold (`v1/ansible/optional/skaegis/provision_skaegis_agents.yml`).

Corrections to the spec (also written into the session `SPEC.md` as "Amended by SE-00"):

- "`TRUSTED_PROXIES` set to exactly the connector's source address": Swarm has no static task addresses. The connector gets its own `/24` overlay network that only it and Traefik join, and the trusted range is that subnet (D3).
- "one Cloudflare API token (DNS edit + Tunnel edit on one zone)": Tunnel permission is account-scoped. The token needs Account / Cloudflare Tunnel / Edit, Zone / DNS / Edit and Zone / Zone / Read, limited to one account and one zone.
- "Uses ... `skstacks-deploy` where an app has a `probe.yml`": not used (fact 10, D10).
- "Debian 12 or 13": Debian 13 only (fact 15).
- "volumes under `/var/data/<name>/`": that collides with framework directories (`/var/data/config`, `/var/data/runtime`, `/var/data/<svc>-<env>`). App data lives under `/var/data/skapp-<env>/<name>/`.
- "The edge reaches it through the Docker bridge gateway": Traefik is a Swarm task, so its bridge to the host is `docker_gwbridge`, not `docker0`.
- "visibility: sso | public | private": adds `private-sso` (tailnet only and behind the gate).
- `skwhoami` as the sample app: not usable (fact 6 and fact 2: three fixed instances, two-label names, a missing middleware).

## 3. Decisions with reasons

### D1. Hostnames: one label, through the existing `CLOUDFLARED` knob

Cloudflare's free Universal SSL certificate covers `<domain>` and `*.<domain>`, one
label deep, so a proxied or tunnelled `<svc>.<cluster>.<domain>` fails TLS at
Cloudflare's edge. The framework already has the answer: a role with `CLOUDFLARED:
true` builds its default host on `DOMAIN` instead of `CLUSTERNAME.DOMAIN`, and with
`env: prod` the name has no env suffix, so it is `<svc>.<domain>`. Reusing it means no
new hostname code in any existing role and no change for estates that leave it unset
(default `false`). The knob name predates this kit and means "flat hostnames"; it is
set in every profile, including `tailnet` and `direct`, and the docs say so.

What the starter sets (`hostnames: flat`):

| Service | Host | Knob |
|---|---|---|
| sksso | `<sso label>.<domain>`, default `sso.<domain>` | `sksso.CLOUDFLARED: true` (existing), `sksso.SSO_LABEL` when the label is not `sso` |
| skfence dashboard | `<dashboard label>.<domain>`, default `traefik.<domain>` | `skfence.DASHBOARD_HOST` (existing) |
| skapp apps | `<hostname or name>.<domain>` | `skapp.CLOUDFLARED: true` (new role, same meaning) |

skfence's `catch-all` and `wildcard-cluster` routers keep the two-label name; nothing
points DNS at it, so it is harmless. `hostnames: cluster` keeps today's names and is
allowed only in `direct` and `tailnet` (DNS-only records, no Cloudflare edge TLS).
The sksso forward-auth cookie domain becomes `<domain>` (sksso's own default with
`CLOUDFLARED`), which covers every flat app host.

Add-on roles later: a role without `CLOUDFLARED` (today `skwhoami` and others) cannot
be flattened and is not supported on a starter estate until it gains the knob.

### D2. Private enforcement: the router matches tailnet peers only

Options considered:

1. *A tailnet-bound entrypoint.* Not possible as asked: Swarm host-mode publishing has
   no host IP (fact 13), and the tailnet address does not exist in Traefik's network
   namespace. The nearest thing, a second published port, listens on every interface
   and needs a non-443 port in URLs.
2. *A tunnel-only entrypoint that carries no private routes.* Sound, but every router
   that must be reachable through the tunnel has to name that entrypoint. sksso and
   every add-on role hard-code `entrypoints=websecure` in labels, so this touches
   roles outside the kit.
3. *An allow list on the private router.* Works on the existing `websecure`
   entrypoint, evaluated per request.

Chosen: option 3, made structural. A private router's rule is
``Host(`app.example.com`) && (ClientIP(`<tailnet-v4-range>`) || ClientIP(`<tailnet-v6-range>`))``,
and the router also carries `private-allowlist@file` (an `ipAllowList` with no
`ipStrategy`). Traefik's `ClientIP` matcher and an `ipAllowList` without a strategy
both use the connection's remote address, not `X-Forwarded-For`, and trusting a
proxy through `forwardedHeaders.trustedIPs` does not change the remote address.

What a tunnel visitor can do, and what stops it:

- Forge `Host` (or SNI, or both) for a private name. Cloudflare only sends a
  hostname to this tunnel if its DNS points at the tunnel; private names are DNS-only
  records to the tailnet address (layer 1). The connector's ingress lists only public
  and sso hostnames and ends with `http_status:404` (layer 2). If both failed, the
  request reaches Traefik from the connector's address on the `cloud-door-<env>`
  subnet, which matches no private router, so it falls to the catch-all and gets the
  404 error page: no router, so no "exists but forbidden" signal (layer 3). The
  allow-list middleware would answer 403 if the rule were ever loosened (layer 4).
- Forge `X-Forwarded-For: <a tailnet address>`. Traefik keeps it in the header (the connector
  is trusted), CrowdSec reads it for bans, but `ClientIP` and the allow list do not
  read it.
- Forge `X-Forwarded-Host`, `-Uri`, `-Method`, `-Prefix`, `-Port`, `-Server` or
  `X-Real-Ip`. Dropped at the entrypoint (`DROP_FORWARDED_HEADERS`, D3), so forwardAuth
  and the app never see them.

What a direct-profile attacker can do: send a packet with a `<tailnet-v4-range>` source to
the public address. A TCP handshake needs the reply, which routes into `tailscale0`,
so the connection never completes. The host firewall also drops any tailnet source
address that arrives on an interface other than the tailnet one (`skhostfw`
anti-spoof rule), before Docker's DNAT.

What a tailnet peer can do: reach the node's tailnet address, which is every
interface's listeners. skhostfw therefore does not trust the tailnet interface: on it
only 80, 443, SSH (per `SSH_ALLOW_FROM`) and `EXTRA_ALLOW` entries are accepted, so
8082, the Swarm ports (2377, 7946, 4789: VXLAN into unencrypted overlays) and host
apps stay closed to tailnet peers. Host-kind apps listen on the `docker_gwbridge`
gateway address, not `0.0.0.0`, so they are closed to the network outside the node. Inside the
node the edge is not the only way in by default: `TRUSTED_INTERFACES` accepts every new
connection from Docker bridges, so any container reaches host SSH, the Swarm manager port and
the host apps without the gate. Two opt-in settings close that: `skhostfw.BRIDGE_POLICY:
restricted` limits bridges to the ports in `BRIDGE_ALLOW` (for sockets on the host itself: never SSH, the Swarm ports, `PUBLIC_TCP_PORTS` or `EXTRA_ALLOW` entries unless listed there; published container ports stay reachable from `docker0` and `br-*` through the unchanged forward hook), and
`skapp.NETWORK_MODE: per_app` puts each container app on its own network that only Traefik
joins (a container app is then reachable only through the edge). A host app stays reachable from
Swarm containers on the `docker_gwbridge` port even then, because Traefik shares that subnet with
them; do not rely on `visibility` for it.

Tailnet clients reach `https://<private host>/` on port 443 of the node's tailnet
address. Host-mode publishing DNATs that to Traefik and keeps the source address, so
Traefik sees the `100.x` peer. LAN clients see a non-tailnet peer and are refused.

The CIDR list is one setting (`private_client_cidrs`, default
`[<tailnet-v4-range>, <tailnet-v6-range>]`, Tailscale's and headscale's default prefixes)
written into both `skfence.PRIVATE_CLIENT_CIDRS` and `skapp.PRIVATE_CLIENT_CIDRS`.
A test in SE-03's lab proof sends forged `Host`, forged SNI and forged
`X-Forwarded-For` through the tunnel stub and expects 404.

### D3. The connector's source address: a dedicated overlay

The connector runs as a Swarm service on its own overlay network `cloud-door-<env>`,
which Traefik also joins (`skfence.EXTRA_NETWORKS`). Its origin is the Traefik
service by Swarm DNS (`https://skfence-<env>_traefik:443`). Inside an overlay the
virtual IP load balancer rewrites only the destination, so Traefik sees the
connector task's address on that network. The trusted range is the whole subnet:
only the connector and Traefik are attached. Subnets (free `/24`s in
`v1/ansible/shared/networks`): `172.16.196.0/24` prod, `172.16.197.0/24` staging,
`172.16.198.0/24` dev. A `/24` per env, not a `/28`: Swarm releases task addresses
lazily and the network also holds a VIP, a load balancer endpoint and the `doctor`
probe containers, so a `/28` (11 usable) runs out on a few redeploys. Running the
connector on the host network instead would make the source the `docker_gwbridge`
gateway, whose address varies by host.

What Traefik keeps from a trusted peer: with the door subnet in `TRUSTED_PROXIES`,
Traefik keeps every `X-Forwarded-*` header the connector passes on, and the connector
passes on what the visitor sent. Cloudflare appends the visitor to `X-Forwarded-For` (the leftmost entries stay
visitor-controlled) and overwrites `X-Forwarded-Proto`; it does not touch the others. The copied `authentik`
middleware has `trustForwardHeader: true`, so a forged `X-Forwarded-Uri`,
`-Method` or `-Host` would reach the outpost, and Authentik matches its skip-path
rules on `X-Forwarded-Uri`. The starter therefore drops, at the `websecure`
entrypoint before any router middleware, `X-Forwarded-Host`, `X-Forwarded-Uri`,
`X-Forwarded-Method`, `X-Forwarded-Prefix`, `X-Forwarded-Port`, `X-Forwarded-Server`
and `X-Real-Ip`. forwardAuth then derives method, host and URI from the request
itself. `X-Forwarded-Proto` is kept: Cloudflare sets it to the visitor's scheme and
the tunnel only carries HTTPS, apps need it, and dropping it would also remove
Traefik's own value. `X-Forwarded-For` is kept (it is the client address). The lab
proves both (section 9).

### D4. Tunnel by API, token as fallback

`api` (default): `skdoor` creates a remotely managed tunnel (`config_src:
"cloudflare"`), puts the ingress list with the configurations endpoint, fetches the
connector token from the API on each deploy (never stored in the vault), and creates
the DNS records. `token`: the user creates the tunnel in the dashboard and pastes its
token. The token is base64 JSON `{"a": account, "t": tunnel id, "s": secret}`, so the
role learns the tunnel id from it, and with an API token that has Tunnel Edit it
manages ingress and DNS exactly as in `api` mode. Without that permission it prints
the hostname list for the user to enter and `doctor` reports the ingress as not
verified. Either way the connector reads the token from a file.

### D5. Tailscale on the host

A host package survives Docker restarts and Swarm redeploys, gives the host itself a
tailnet address (for SSH and for host-kind apps), and keeps private traffic on the
plain DNAT path that preserves the client address. The v2 container adapter proxies
with `tailscale serve`, which would make every tailnet client appear as the proxy.

### D6. Host firewall: nftables, own table

Docker programs published ports in the `nat` and `filter` tables; traffic to a
published port is DNATed in prerouting and then forwarded, so UFW's input rules never
see it. A separate nftables table hooked at a priority before Docker's chains sees the
same packets, and a drop there is final regardless of what Docker accepts later. It
does not depend on `DOCKER-USER`, survives Docker restarts (Docker never flushes other
tables) and is restored at boot by its own unit. UFW may stay installed; `preflight`
warns when it is active.

### D7 to D9

Names: section 1. Sample app: section 4.5. Supported hosts: section 5.

### D10. sk-estate drives ansible-playbook itself

It takes a `flock` on the instance, runs the framework playbooks with the instance's
inventory, vault password file and `-e skstacks_vault_dir=<instance>/v1/ansible`, and
verifies after each step. Where a role has a `probe.yml`, the verification reads its
`services` and `http_checks` (the loader may be imported from
`tools/skstacks_deploy.py`). Auto-rollback is out of scope for a first install.

### D11. The first admin

`init` generates the bootstrap password and token (or reads a password file the human
wrote). sksso gets `extra_env` `AUTHENTIK_BOOTSTRAP_EMAIL`, `AUTHENTIK_BOOTSTRAP_PASSWORD`,
`AUTHENTIK_BOOTSTRAP_TOKEN`, and `api_token` is set to the same token, so other roles'
portal-tile tasks work without `ensure-api-token.sh`. After sksso is up, `sk-estate`
adds the bootstrap user `akadmin` to the forward-auth admin group (default `skadmin`)
through `ak shell` in the worker container, the same pattern as
`sksso/tasks/forward_auth_attach.yml`. Idempotent (`group.users.add`).

### D12. Backups

skbackup needs a ZFS storage host (`v1/ansible/optional/skbackup/README.md`). The
starter keeps sksso's own nightly Postgres dump (`/var/data/sksso-<env>/database-dump`)
and says plainly in `doctor` and `status` that nothing leaves the machine. SE-11
(stretch) adds `sk-estate backup`: database dumps, the instance directory and
`/var/data` to a restic repository, plus a restore check.

*Built 2026-12-18 (SE-11).* `tools/sk_estate/backup.py` and `backup_settings.py`; guide
`BACKUP.md`. Decisions: (1) opt-in by a `backup:` section in `estate.yml` (absent: no `backup` key in the
normalized settings, no `doctor` row, `status` unchanged); (2) the restic password and S3 keys live in
`backup.vault.yml`, a new file, not in `secrets.vault.yml`, so the secrets file and every role vault of an existing
estate stay byte-identical, and they reach restic by environment only; (3) a failed dump stops the run before the
snapshot; (4) the snapshot holds the vault password file (the repository is encrypted), so the one thing to keep
off the machine is the repository password; (5) restores go into an empty directory, never in place; (6) only
Postgres has a built-in dump; (7) the timer is declarative, installed or removed by `--setup` from
`backup.timer.enabled`; (8) `doctor` reads an offline record (`.sk-estate/backup/last.json`), so it never opens
the repository or asks the network.

### D13. The Cloudflare door is the default, Tailscale is an add-on (2026-12-17)

Owner decision, 2026-12-17: the easiest setup for a new user is one account. A new starter
estate is the `tunnel` profile with `tailscale.enabled: false`; the dashboard is `sso` (behind
the gate on the tunnel) instead of `private-sso`; nothing is private. Tailscale stays fully
supported as an add-on and is still required in `tailnet`. A self-hosted control server is
not a user option.

How it is done without changing any existing estate's Tailscale setting:

- The new default lives in `init` (the answers), not in `estate.yml`. `init` has always
  written `tailscale.enabled` into `estate.yml` explicitly (`settings.dump` writes every
  key), so every estate made before this change pins `true` and keeps it. `settings.normalize`
  still reads a file WITHOUT the key the old way (`true` in tunnel and tailnet), so a
  hand-made file does not change either. A test re-renders the pre-change golden estate and
  gets the same `estate.yml` hash, and role vaults that differ in exactly one key (below).
- A re-run of `init` (with or without `--update`) whose answers do not state
  `tailscale.enabled` keeps the estate's value. Switching it is explicit: state it in the
  answers and pass `--update`.
- Answers that set Tailscale up (a key file, `login: url`, a login server or
  `ssh.tailnet_only: true`) but do not state `enabled` are refused for a new estate (exit 65)
  instead of guessed either way, outside the tailnet profile. `SK_ESTATE_TAILSCALE_AUTH_KEY`
  in the environment counts as setting it up.
- A `private` or `private-sso` app with no tailnet and no explicit `private_client_cidrs` was
  already refused by `app_schema.effective_visibility` (nobody would match the rule); it is
  never opened to the internet. `sk-estate` now adds the fix to that message (turn Tailscale
  on, or use `sso`). With explicit `private_client_cidrs` the behaviour is unchanged.
- Preflight's `apps.private_network` flags such an app before `up` (the SE-09a live run
  showed preflight passing one that `up` then refused). It calls the framework's
  `effective_visibility` with the same arguments as `up` (`profile == "tailnet"` and the
  effective `private_client_cidrs`), so the two cannot disagree. `sk-estate app remove NAME`
  deletes the app file (any plain file name, so an invalid file that blocks `up` can go too);
  the next `up --execute` removes the app as it already did for a deleted file. The app's
  slot in `secrets.vault.yml` stays unless `--purge-secrets` is given; a kept slot is reused
  by an app added later under the same name.
- With Tailscale off the dashboard is `sso` on the tunnel. Two fixes from the live run:
  doctor's `edge.dashboard_private` probes `/dashboard/` (the routers match only `/api`
  and `/dashboard/`, so `/` was a false 404), and `/dashboard` without the slash answered
  418 because Traefik matches a `redirectRegex` against the full URL and skfence's
  `^/dashboard$` never matched. The starter sets the new skfence knob
  `DASHBOARD_REDIRECT_FULL_URL: true`; unset keeps skfence's rendering byte-identical
  (`test_skfence_legacy_render.py`), and skfenceha is not touched. Owner decision,
  2026-12-18: this ships to every starter estate as a bug fix. An existing starter estate
  changes in exactly one place at its next `up --execute`: that skfence vault key and the
  `dashboard-redirect` middleware, so `/dashboard` answers a 301 to `/dashboard/` (and on to
  SSO) instead of a 418, with the tailnet client match kept. No instance action. The golden
  test asserts the one-key difference.
- Every other rule already followed `tailscale.enabled`: `ssh.tailnet_only` requires it, the
  host firewall renders no tailnet rules, the shield's allow list and the edge's private
  ranges hold no tailnet range, preflight skips `net.tun` and `tailscale.control` and probes
  no Tailscale host, and doctor skips `private.reachable_tailnet` (and
  `private.refused_from_tunnel` when no name is private).

## 4. Interfaces per card

Knob tables give: role, vault file (under the instance's
`v1/ansible/{core,optional}/group_vars/<env>/`), key under the role's top-level map,
type, default (= today's behaviour or "new role"), meaning.

### 4.1 SE-01: the gate on skfence

Role `v1/ansible/core/skfence`, vault `core/group_vars/<env>/skfence-<env>_vault.yml`,
map `skfence:`. SE-01 is the only card that edits skfence.

| Key | Type | Default | Meaning |
|---|---|---|---|
| `SSO_MIDDLEWARE_ENABLED` | bool | `false` | Renders the `authentik` forwardAuth middleware, copied verbatim from skfenceha's `dynamic-middlewares.yml.j2` (same address, `trustForwardHeader`, response headers). |
| `DASHBOARD_AUTH_MODE` | `legacy`, `sso`, `basic`, `lan` | unset = `legacy` | `legacy` is today's skfence rendering, byte-identical. `sso`, `basic`, `lan` are skfenceha's three modes with the same semantics. `sso` with the default middleware requires `SSO_MIDDLEWARE_ENABLED: true` (the play fails otherwise). |
| `DASHBOARD_SSO_MIDDLEWARE` | string | `authentik@file` | As skfenceha. |
| `DASHBOARD_AUTH_REALM` | string | `TraefikDashboard` | As skfenceha (`basic` only). |
| `DASHBOARD_FALLBACK_ALLOW_CIDRS` | list | loopback and RFC 1918, as skfenceha | `lan`, and `basic` without a hash. |
| `DASHBOARD_CLIENT_CIDRS` | list | `[]` | Non-empty: the `dashboard`, `dashboard-redirect-http` and `dashboard-redirect-https` rules get `&& (ClientIP(...) \|\| ...)`. |
| `PRIVATE_CLIENT_CIDRS` | list | `[]` | Non-empty: renders `private-allowlist` (`ipAllowList.sourceRange`, no `ipStrategy`). |
| `DROP_FORWARDED_HEADERS` | list | `[]` | As skfenceha: `drop-forwarded-headers` middleware, attached to the `websecure` entrypoint's `http.middlewares`. |
| `SHARED_CHAINS_ENABLED` | bool | `false` | Renders `default-no-crowdsec`, `default-no-error-pages`, `default-no-crowdsec-no-error-pages`, `error-pages-all`, `large-upload-buffering`, `upload-chain`, `upload-chain-no-crowdsec`, `skport-headers`, `skai-headers`, `skai-chain` as skfenceha does (rate limit always on, as skfence's `default`). |
| `SECURITY_HEADERS` | map | unset | As skfenceha: replaces the `default-security-headers` options entirely. Unset keeps skfence's current options, including its CSP. |
| `EXTRA_NETWORKS` | list of `{name, subnet}` | `[]` | Each is appended to `app_networks` (created idempotently by `create_networks.yml`) and to the `traefik` service's networks as external. |
| `SKAPP_ROUTES_ENABLED` | bool | `false` | Passes `[skapp-]` as `extra_dynamic_reserved_prefixes`, so an `EXTRA_DYNAMIC_FILES` dest named `skapp-*.yml` is refused. Off: rendering and checks unchanged. |

Not ported (not needed): `WHITELIST_IPS`, `RATE_LIMIT_ENABLED`, `CORS_ALLOWED_ORIGINS`,
`GZIP_COMPRESS`, `ROUTER_CERT_RESOLVER`, `ACCESS_LOG_HEADERS`, `MAIL_ENTRYPOINTS`,
worker tuning.

Tests (new files, existing skfence tests untouched): every knob on and off in dev,
staging and prod; with none set, every rendered file byte-identical to the
pre-change templates rendered from the same vars at HEAD (SE-01 copies the templates
it changes, as they are on its base commit, to `v1/tests/fixtures/skfence-legacy/`;
a later PR that changes legacy rendering on purpose updates that copy in the same
PR); `sso` mode without the middleware fails the play; `PRIVATE_CLIENT_CIDRS` renders
no `ipStrategy`; `DROP_FORWARDED_HEADERS` renders on `websecure` before router
middlewares; with `SKAPP_ROUTES_ENABLED` on, a dest named `skapp-*.yml` in `EXTRA_DYNAMIC_FILES` is refused, and with it off rendering is unchanged. Render gate: extend
`v1/tests/render/vars/skfence.set.yml`. Lab: an `sso` route redirects to sign-in and
passes after login; the Authentik login page renders under skfence's CSP (if it does
not, document it and have the starter set `SECURITY_HEADERS`); with the door subnet
trusted and the starter's drop list, a request with a forged `X-Forwarded-Uri` (and
`-Method`, `-Host`) never reaches the outpost with the forged value (a recording
stand-in for the outpost shows the real URI), and, in SE-09's live proof only (the lab stub is not Cloudflare and Traefik keeps the
header from a trusted peer), a forged `X-Forwarded-Proto: http` arrives at the app as `https`.

### 4.2 SE-02: skdoor (Cloudflare door: tunnel and DNS)

New role `v1/ansible/optional/skdoor`: `deploy_skdoor-{dev,staging,prod}.yml`,
`src/config/skdoor/skdoor.yml.j2` (stack), `src/skdoor/deploy.j2`, `src/skdoor/cf_api.py`
(standard library only), `probe.yml` (`services: [cloudflared]`, `mode: swarm`,
`schema_changing: false`), `README.md`, `SOP.md`. Vault
`optional/group_vars/<env>/skdoor-<env>_vault.yml`, map `skdoor:`.

| Key | Type | Default | Meaning |
|---|---|---|---|
| `MODE` | `tunnel`, `dns` | `tunnel` | `tunnel`: connector, ingress, DNS. `dns`: DNS records only, no stack (direct and tailnet profiles). |
| `TUNNEL_SOURCE` | `api`, `token` | `api` | D4. |
| `CLOUDFLARE_API_TOKEN` | secret | required | Account Tunnel Edit (tunnel mode only), Zone DNS Edit, Zone Read. Never given to skfence: the ACME token is a separate, DNS-only one (section 4.6). |
| `TUNNEL_TOKEN` | secret | required with `token` | The dashboard token. |
| `TUNNEL_NAME` | string | `skdoor-<cluster_name>-<env>` | Idempotency key for the tunnel. |
| `ZONE` | string | `DOMAIN` | Zone name. |
| `ACCOUNT_ID` | string | `""` | Empty: taken from the zone lookup. |
| `HOSTS` | list of `{name, visibility}` | `[]` | Every FQDN the estate serves and its effective visibility (`public`, `sso`, `private`, `private-sso`). `sk-estate` writes it. |
| `ORIGIN_SERVICE` | string | `https://skfence-<env>_traefik:443` | Ingress origin. |
| `PRIVATE_ADDRESS_V4` / `_V6` | string | `""` | Target of private records (tailnet addresses). Empty with a private host: the play fails. |
| `PUBLIC_ADDRESS_V4` / `_V6` | string | `""` | Target of public and sso records in `dns` mode. |
| `DNS_PROXIED` | bool | `false` | `dns` mode: proxy public and sso records through Cloudflare. |
| `ADOPT_DNS` | bool | `false` | Allow taking over an existing record that is not in the record file. |
| `CLOUDFLARED_IMAGE` | string | `cloudflare/cloudflared:2026.12.2@sha256:1984c699f48667554b8249e4f4953bf3d217ec20a9f6974a3770fb79712087e4` | Multi-arch index (amd64, arm64), verified. |
| `REPLICAS` | int | `1` | Connector replicas. |
| `STATE` | `present`, `absent` | `present` | Also `-e skdoor_state=absent`: teardown. |

Networks: `cloud-door-<env>` (D3), declared in the playbooks' `app_networks` default
and registered in `v1/ansible/shared/networks` (regenerate with
`v1/scripts/networks_registry.py`), `attachable: true` so `doctor` can probe from it.
The connector joins only that network (it has egress through `docker_gwbridge`).

Stack `skdoor-<env>`, service `cloudflared`:

```yaml
image: <CLOUDFLARED_IMAGE>
command: ["tunnel", "--no-autoupdate", "--management-diagnostics=false",
          "--metrics", "127.0.0.1:20241",
          "run", "--token-file", "/run/secrets/tunnel_token"]
secrets: [{source: tunnel_token, target: tunnel_token, mode: 0400}]
healthcheck: {test: ["CMD", "cloudflared", "tunnel", "--metrics", "127.0.0.1:20241", "ready"]}
networks: [cloud-door-<env>]
# top level:
secrets:
  tunnel_token:
    file: /var/data/config/skdoor-<env>/secrets/tunnel_token   # root 0600, written by the play
    name: skdoor-<env>-tunnel-token-<first 12 hex of sha256(token)>
```

The content-derived name makes rotation a new secret; the deploy script removes
`skdoor-<env>-tunnel-token-*` secrets no service uses. SE-02 confirms flag placement
against the pinned image (`tunnel --help`, offline).

Cloudflare API (`https://api.cloudflare.com/client/v4`), called by `cf_api.py` with
the token in the environment variable `CF_API_TOKEN` (never argv; tasks `no_log`):

| Purpose | Call | Idempotency |
|---|---|---|
| Token check | `GET /user/tokens/verify` (account-owned tokens: `GET /accounts/{account_id}/tokens/verify`) | read |
| Zone and account | `GET /zones?name=<zone>` | exactly one active zone |
| Find tunnel | `GET /accounts/{account_id}/cfd_tunnel?name=<TUNNEL_NAME>&is_deleted=false` | key: (account, name) |
| Create tunnel | `POST /accounts/{account_id}/cfd_tunnel` `{"name", "config_src": "cloudflare"}` | only when absent; a tunnel of that name not in the record file is refused |
| Connector token | `GET /accounts/{account_id}/cfd_tunnel/{tunnel_id}/token` | read, every deploy |
| Ingress | `GET` then `PUT /accounts/{account_id}/cfd_tunnel/{tunnel_id}/configurations` | full replace, only when the normalized config differs |
| Health | `GET /accounts/{account_id}/cfd_tunnel/{tunnel_id}` (status, connections) | read |
| DNS find | `GET /zones/{zone_id}/dns_records?name=<fqdn>&type=<T>` | key: (zone, name, type) |
| DNS write | `POST`, `PATCH`, `DELETE /zones/{zone_id}/dns_records[/{id}]` | write only records in the record file (or `ADOPT_DNS`); comment `managed by skdoor <TUNNEL_NAME>` |
| Teardown | `DELETE .../cfd_tunnel/{tunnel_id}/connections`, then `DELETE .../cfd_tunnel/{tunnel_id}` | only when the record says the kit created the tunnel |

Ingress body: one rule per host with visibility `public` or `sso`, in `HOSTS` order,
then the catch-all:

```json
{"config": {"ingress": [
  {"hostname": "app.example.com", "service": "https://skfence-prod_traefik:443",
   "originRequest": {"originServerName": "app.example.com"}},
  {"service": "http_status:404"}]}}
```

DNS records by mode and visibility:

| | public, sso | private, private-sso |
|---|---|---|
| `tunnel` | `CNAME <tunnel_id>.cfargotunnel.com`, proxied | `A`/`AAAA` to `PRIVATE_ADDRESS_*`, DNS only |
| `dns` | `A`/`AAAA` to `PUBLIC_ADDRESS_*` (`DNS_PROXIED`) | same as tunnel |

Record file (the teardown record, no secrets): `/var/data/config/skdoor-<env>/cloudflare-record.json`, root 0600:

```json
{"version": 1, "account_id": "...", "zone_id": "...", "zone": "example.com",
 "tunnel": {"id": "...", "name": "...", "created_by_kit": true},
 "dns_records": [{"id": "...", "name": "app.example.com", "type": "CNAME", "content": "..."}],
 "updated_at": "2026-12-03T00:00:00Z"}
```

`cf_api.py` interface: `python3 cf_api.py {plan,apply,teardown,status} --spec FILE
--record FILE [--token-out FILE]`, JSON on stdout
(`{"changed": bool, "actions": [...], "tunnel_id": "...", "errors": [...]}`), exit 0
ok, 1 API or refusal error, 2 usage. `CF_API_BASE` overrides the base URL for tests
only. Tests: `v1/tests/test_skdoor_*.py` against recorded responses in
`v1/tests/fixtures/skdoor/`, served by the existing `v1/tests/http_test_server.py`;
render tests (ingress never contains a private or private-sso host and ends with
`http_status:404`, token never on a command line, image pinned).

TRUSTED_PROXIES wiring (written by `sk-estate`, documented in the skdoor README for
hand-built estates): `skfence.TRUSTED_PROXIES: [<door subnet>]`,
`skfence.DROP_FORWARDED_HEADERS: [X-Forwarded-Host, X-Forwarded-Uri,
X-Forwarded-Method, X-Forwarded-Prefix, X-Forwarded-Port, X-Forwarded-Server,
X-Real-Ip]` (D3; the starter sets this list in every profile),
`skfence.EXTRA_NETWORKS: [{name: cloud-door-<env>, subnet: <door subnet>}]`,
`sksec.BOUNCER_TRUSTED_PROXIES: [<cloud-public subnet>, <sksec subnet>, <door subnet>]`,
`sksec.ALLOWLIST_CIDRS`: loopback, RFC 1918, `<tailnet-v4-range>`, `<tailnet-v6-range>`.

### 4.3 SE-03: sktailnet (host Tailscale)

New role `v1/ansible/optional/sktailnet`: `deploy_sktailnet-{dev,staging,prod}.yml`
carrying `# skstacks: every-node` (host-level, node-local files only), README, SOP.
Vault `optional/group_vars/<env>/sktailnet-<env>_vault.yml`, map `sktailnet:`.

| Key | Type | Default | Meaning |
|---|---|---|---|
| `VERSION` | string | `1.104.7` (SE-03 confirms it exists in the stable apt repo for noble and trixie, amd64 and arm64) | Installed as `tailscale=<VERSION>` and held. |
| `APT_REPO` | string | `https://pkgs.tailscale.com/stable` | `signed-by` source per distro codename. |
| `LOGIN_MODE` | `authkey`, `url` | `authkey` | |
| `AUTH_KEY` | secret | required with `authkey` | Written to a root 0600 file, passed as `--auth-key=file:<path>`, file removed after. |
| `LOGIN_SERVER` | string | `""` | `--login-server` (headscale). |
| `HOSTNAME` | string | inventory hostname | `--hostname`. |
| `ACCEPT_DNS` | bool | `false` | `--accept-dns`. |
| `ACCEPT_ROUTES` | bool | `false` | `--accept-routes`. |
| `ADVERTISE_TAGS` | list | `[]` | `--advertise-tags`. |
| `SSH` | bool | `false` | `--ssh` (Tailscale SSH; separate from OpenSSH over the tailnet, which is skhostfw's `SSH_ALLOW_FROM`). |
| (extra var) `sktailnet_relogin` | bool | `false` | NOT a vault key (the playbook refuses `RELOGIN` in the vault). `-e sktailnet_relogin=true` for one run allows a logout and a fresh login when the login server or the tags changed. `sk-estate` has no flag for it; QUICKSTART "Move to another tailnet" gives the manual steps. |
| `STATE` | `present`, `absent` | `present` | |

Behaviour: when `BackendState` is `Running` on the same login server, apply changes
with `tailscale set`, never a fresh `up`. In `url` mode, start the login, read
`AuthURL` from `tailscale status --json`, and fail the play with the single line
`SKTAILNET_NEEDS_LOGIN url=<url>`; `sk-estate` turns that into exit 75 and the agent
relays the URL. Facts file `/var/lib/sktailnet/facts.json` (0644):
`{"backend_state", "ipv4", "ipv6", "dns_name", "login_server"}`.

Enforcement for `private` is built by SE-01 (skfence knobs), SE-05 (router rule) and
SE-04 (anti-spoof); SE-03 owns the role, the tailnet profile end to end and the lab
proof against headscale. In the lab without Cloudflare, private names resolve through
the test client's `--resolve` or headscale `dns.extra_records`.

### 4.4 SE-04: skhostfw (host firewall)

New role `v1/ansible/optional/skhostfw`, triad with `# skstacks: every-node`. Vault
`optional/group_vars/<env>/skhostfw-<env>_vault.yml`, map `skhostfw:`.

| Key | Type | Default | Meaning |
|---|---|---|---|
| `PUBLIC_TCP_PORTS` | list of int | `[]` | Open to everyone, for host processes (input) and published container ports (forward, matched on `ct original proto-dst`). Starter: `[80, 443]` in `direct`, `[]` otherwise. |
| `SSH_PORT` | int | `22` | |
| `SSH_ALLOW_FROM` | `any`, `tailnet` | `any` | `tailnet`: SSH only on the tailnet interface. The play refuses unless sktailnet's facts say `Running`. |
| `TAILNET_INTERFACE` | string | `tailscale0` | |
| `TAILNET_ENABLED` | bool | `false` | `sk-estate` sets it to `tailscale.enabled`. True: the anti-spoof rules and the tailnet port rules are rendered. They are rendered whenever this is true, not when the interface exists: the unit runs before `tailscale0` does, and `iifname` is a string match that needs no interface. |
| `TAILNET_CIDRS` | list | `[<tailnet-v4-range>, <tailnet-v6-range>]` | Anti-spoof: dropped in prerouting (priority raw) when they arrive with `iifname != TAILNET_INTERFACE`. |
| `TAILNET_TCP_PORTS` | list of int | `[80, 443]` | The only new TCP connections accepted on the tailnet interface (input, and forward by `ct original proto-dst`), besides SSH and `EXTRA_ALLOW`. |
| `TRUSTED_INTERFACES` | list | `[lo, docker0, docker_gwbridge, "br-*"]` | New connections from these are accepted. Never the tailnet interface (the play refuses it): a tailnet includes shared-in devices and can carry traffic forwarded by any node. |
| `BRIDGE_POLICY` | `open`, `restricted` | `open` | `restricted`: only `lo` is accepted wholesale on the input hook; containers reach the host only on the `BRIDGE_ALLOW` ports (default DNS); new bridge connections are dropped before the SSH, `PUBLIC_TCP_PORTS` and `EXTRA_ALLOW` accepts. Opt-in. |
| `EXTRA_ALLOW` | list of `{proto, port, from}` | `[]` | `from`: `any`, `tailnet` (the tailnet interface only) or a CIDR. |
| `STATE` | `present`, `absent` | `present` | `absent` deletes the table and the unit. |

Files: `/etc/skhostfw/skhostfw.nft` (root 0600, starts with `table inet skhostfw`,
`delete table inet skhostfw`, then the full table, so `nft -f` is atomic and
re-runnable) and `/etc/systemd/system/skhostfw.service` (oneshot, `RemainAfterExit`,
`Before=network-pre.target`, `ExecStop` deletes the table). Chains: `prerouting`
(raw, anti-spoof), `input` and `forward` at `filter - 10`: established and related
accepted, trusted interfaces accepted, ICMP and ICMPv6 accepted, DHCP replies accepted
explicitly (`udp sport 67 udp dport 68`, and `ip6 saddr fe80::/10 udp sport 547 udp
dport 546`: a reply from a server to a broadcast or multicast request is not reliably
matched by conntrack as related, so established and related alone is not enough),
SSH per `SSH_ALLOW_FROM`, UDP 41641 (Tailscale direct) accepted, `PUBLIC_TCP_PORTS`
accepted, on the tailnet interface `TAILNET_TCP_PORTS` accepted, `EXTRA_ALLOW` per
its `from`, every other new connection dropped. This closes 8082, the Swarm ports
(2377, 7946, 4789), host apps and any later published port to the outside and to
tailnet peers. Never edits Docker's chains or
`DOCKER-USER`, never `flush ruleset`; the play warns when `nftables.service` is enabled
with a `flush ruleset` config, and when UFW is active.

### 4.5 SE-05: skapp (bring your own app)

New role `v1/ansible/optional/skapp`: `deploy_skapp-{dev,staging,prod}.yml`, the
shared validator `app_schema.py` (standard library only, imported by `sk-estate` and
run by the play), README, SOP. One run deploys one app:
`-e skapp_app=<name> -e skapp_apps_dir=<instance>/apps` (`-e skapp_state=absent`
removes its stack or route and keeps its data). Vault
`optional/group_vars/<env>/skapp-<env>_vault.yml`:

```yaml
skapp:
  CLOUDFLARED: false            # true: <label>.<DOMAIN> (D1)
  CLUSTERNAME: ""               # default inventory cluster_name
  DOMAIN: ""                    # default inventory domain
  PRIVATE_CLIENT_CIDRS: ["<tailnet-v4-range>", "<tailnet-v6-range>"]
  DEFAULT_MIDDLEWARE: default@file
  SSO_MIDDLEWARE: authentik@file
  PRIVATE_MIDDLEWARE: private-allowlist@file
  HOST_GATEWAY: ""              # default: the docker_gwbridge gateway, read at deploy time
  TAILNET_ONLY: false           # true: sso -> private-sso, public refused (tailnet profile)
  apps:
    notes:
      secrets: {DB_PASSWORD: "..."}   # values for the app's `secrets` names
```

App file `apps/<name>.yml` (`app_schema.validate(data, stem) -> list[str]`; empty
means valid):

| Field | Type | Default | Rule |
|---|---|---|---|
| `schema` | int | `1` | must be 1 |
| `name` | string | required | `^[a-z][a-z0-9-]{0,30}[a-z0-9]$`, equals the file stem, not reserved (`sso`, `traefik`, `www`, `capauth`, any framework role name) |
| `kind` | `container`, `host` | `container` | |
| `image` | string | required for container, forbidden for host | pinned by the framework rule (`v1/tests/test_no_latest_images.py`): no `latest`, no major-only tag; a digest is recommended and its absence is a `doctor` warning |
| `port` | int | required | 1 to 65535; container port, or the host port for `host` |
| `visibility` | `sso`, `public`, `private`, `private-sso` | `sso` | see the mapping table |
| `hostname` | string | `name` | one DNS label; the FQDN follows D1 |
| `health` | string | none | a path starting with `/`; becomes the Traefik load balancer health check and a `doctor` probe |
| `env` | map string to string | `{}` | keys `^[A-Z_][A-Z0-9_]*$`; a key that looks like a secret (`password`, `secret`, `token`, `key`) is refused: use `secrets` |
| `secrets` | list of string | `[]` | container only; names; values from `skapp.apps.<name>.secrets` in the vault. Each becomes a Swarm secret `skapp-<name>-<env>-<var>-<hash>` mounted at `/run/secrets/<VAR>`, and the service gets `<VAR>_FILE=/run/secrets/<VAR>` (the `_FILE` convention many images follow), so no value appears in `docker service inspect`. |
| `secret_env` | bool | `false` | container only; opt-in for an image without `_FILE` support: the values are also set as plain `<VAR>` environment entries, which `docker service inspect` shows (section 7). |
| `volumes` | list of string | `[]` | `<subdir>:<container path>[:ro]`; host side always `/var/data/skapp-<env>/<name>/<subdir>`; `subdir` `^[a-z0-9][a-z0-9._-]*$`; container only |
| `command` | list of string | none | container only; must not contain a secret value |
| `replicas` | int | `1` | 0 to 3, container only |
| `resources` | `{cpus, memory}` | `{cpus: "0.50", memory: "512M"}` | limits |

Unknown keys are refused. `ports` is never accepted: apps are reached only through the edge.

`container` wiring: stack `skapp-<name>-<env>`, service `app`, network
`cloud-public-<env>` only (or, with the opt-in `skapp.NETWORK_MODE: per_app`, only the app's own
`skapp-<name>-<env>-edge` network, which Traefik joins through `skfence.EXTRA_NETWORKS`), labels `traefik.enable`, `traefik.swarm.network`, router
`skapp-<name>` (`rule`, `entrypoints=websecure`, `tls=true`, `tls.certresolver=main`,
`middlewares`), service port, health check labels, resource limits,
`restart_policy: any`.

`host` wiring: no Swarm service. The play writes
`/var/data/config/skfence-<env>/dynamic/skapp-<name>.yml` (file provider, same dir as
sksec's `sksec.yml`): the router as above and a service `http://<HOST_GATEWAY>:<port>`.
The process should listen on the `docker_gwbridge` gateway address (the
`HOST_GATEWAY` the play read; `sk-estate app add --kind host` prints it). That address
is reachable only from containers when skhostfw is on (Linux accepts a packet for any
local address on any interface, so without the firewall a LAN neighbour with a route to
that address can reach it), so then the edge and its gate are the only way in from outside the
node (a container on the node still reaches it unless `BRIDGE_POLICY: restricted`, and then only
Swarm containers on `docker_gwbridge` do);
`host_apps.bind` warns whenever a host app exists and the firewall is disabled. A
process on `127.0.0.1` only is unreachable from the edge, and `doctor` says so
(`host_apps.bind` fails). A process on `0.0.0.0` or `::` works but `host_apps.bind`
warns: with skhostfw on it is closed to outside and tailnet peers, without skhostfw it
is open to them and bypasses the gate.

Visibility mapping:

| Visibility | Router rule | Middlewares, in order | In tunnel ingress | DNS (section 4.2) |
|---|---|---|---|---|
| `public` | `Host(x)` | `default@file` | yes | door target |
| `sso` | `Host(x)` | `default@file`, `authentik@file` | yes | door target |
| `private` | `Host(x) && (ClientIP(c1) \|\| ...)` | `private-allowlist@file`, `default@file` | never | tailnet address |
| `private-sso` | as `private` | `private-allowlist@file`, `default@file`, `authentik@file` | never | tailnet address |

Effective visibility, decided in the play from its own vault so the app file never
changes, by one function both the play and `sk-estate` call:
`app_schema.effective_visibility(visibility, tailnet_only, private_cidrs) -> (str | None, str | None)`,
returning `(effective, None)` or `(None, error)`. The rules: with `TAILNET_ONLY: true` (set by `sk-estate` in the `tailnet` profile), `sso`
becomes `private-sso`, `private` stays, and `public` is refused; with
`PRIVATE_CLIENT_CIDRS: []` (set by `sk-estate` in `direct` without Tailscale),
`private` and `private-sso` are refused. `sk-estate` (SE-06b) imports the same
function when it writes `skdoor.HOSTS`, so DNS and ingress always match the router;
there is no second copy of the rules.

How `tools/sk_estate` imports a module from `v1/ansible/optional/skapp/`: it is not a
package path, so `sk_estate/framework.py` (SE-06a) resolves the framework root as
`Path(os.environ.get("SK_ESTATE_FRAMEWORK_ROOT", Path(__file__).resolve().parents[2]))`
(the same pattern as `FRAMEWORK_ROOT` in `tools/skstacks_deploy.py`) and loads
`<root>/v1/ansible/optional/skapp/app_schema.py` with
`importlib.util.spec_from_file_location("skstacks_app_schema", path)`. In an instance
`sk-estate` runs from `<instance>/framework/tools/`, so the root is the
`framework/` submodule at `framework_ref`, the same tree the play runs. In tests
(`tools/test_sk_estate_*.py`, CI `tools-tests`, a full checkout) the root is the
repo checkout itself; tests that need a fake schema set `SK_ESTATE_FRAMEWORK_ROOT`.
The play runs the same file as `python3 {{ playbook_dir }}/app_schema.py`.

skfence must not let `EXTRA_DYNAMIC_FILES` overwrite a host app's route: SE-01 adds an
`extra_dynamic_reserved_prefixes` input to
`v1/ansible/shared/tasks/render_extra_dynamic_files.yml` (default `[]`, so
skfenceha's rendering and checks are unchanged), and skfence's plays pass
`[skapp-]` only when the new knob `skfence.SKAPP_ROUTES_ENABLED` is true (default `false`;
the starter template sets it). With the knob unset, skfence passes `[]` and an existing
instance renders exactly as today, so there is no behaviour change for existing estates
(rule 8). With it set, a dest named `skapp-*.yml` is refused. Before deploying, the play checks
that skfence's rendered `middlewares.yml` defines every middleware the router names
and refuses otherwise. Sample app: `templates/config-repo/starter/apps/hello.yml.example`,
`image: traefik/whoami:v1.12.0@sha256:c4717a8d1f0134a7444e24f881160e033991f23027c6c5a9a3f8fd22e70d1d44`
(multi-arch, verified), `port: 80`, `visibility: sso`.

### 4.6 SE-07: the starter profile in the template

Files: `templates/config-repo/starter/` only, plus one new section in
`templates/config-repo/README.md`. `CONFIG_SCHEMA` stays `1` (the multi-node shape
does not change; the starter versions itself with `estate.yml: schema`). No file is
named `*_vault.yml.example` (the drift job would demand an encrypted sibling), and no
RFC 1918 literal appears (scrub-check).

```
templates/config-repo/starter/
  README.md                   # what sk-estate generates, the layout below, settings to role vars
  estate.yml.example          # every key below, with defaults and comments
  answers.yml.example         # init --answers example (section 4.7)
  apps/hello.yml.example      # the sample app
  vault-examples/<svc>-prod.vault-example.yml   # plaintext placeholders, one per role vault sk-estate renders
```

Instance directory that `init` creates (default `/srv/estate`, root 0700, a git repo):

```
estate.yml                  # settings, plaintext, no secrets; the user edits this
apps/<name>.yml             # app files; the user edits these
secrets.vault.yml           # ansible-vault: every secret (generated and supplied), source of truth
framework/                  # git submodule at framework_ref
CONFIG_SCHEMA               # 1
v1/ansible/shared/hosts     # GENERATED single-host inventory
v1/ansible/core/group_vars/prod/{skfence,sksec}-prod_vault.yml                     # GENERATED, encrypted
v1/ansible/optional/group_vars/prod/{sksso,skdoor,sktailnet,skhostfw,skapp}-prod_vault.yml   # GENERATED, encrypted
.gitignore                  # .sk-estate/
.sk-estate/state.json       # resumability state
.sk-estate/venv/            # controller venv
.sk-estate/runs/<UTC>-<cmd>/  # logs, 0700
```

The vault password file lives outside the instance: `/etc/sk-estate/<cluster_name>.vault-pass`, root 0600.

Generated files carry a header saying they are rewritten by `sk-estate up` from
`estate.yml`, `apps/` and `secrets.vault.yml`; a role vault is re-encrypted only when
its plaintext changed. Inventory:

```ini
[<cluster>-managers]
<hostname -s> ansible_connection=local ansible_python_interpreter=<instance>/.sk-estate/venv/bin/python

[<cluster>:children]
<cluster>-managers

[<cluster>:vars]
domain=<domain>
cluster_name=<cluster_name>

[swarm_managers:children]
<cluster>-managers

[swarm_workers]
```

`estate.yml` schema (`schema: 1`):

| Key | Type | Default | Rule |
|---|---|---|---|
| `schema` | int | required | 1 |
| `domain` | string | required | the Cloudflare zone apex, lowercase, at least two labels |
| `cluster_name` | string | required | `^[a-z][a-z0-9-]{1,30}$` |
| `env` | string | `prod` | only `prod` |
| `profile` | `tunnel`, `tailnet`, `direct` | `tunnel` | |
| `hostnames` | `flat`, `cluster` | `flat` | `tunnel` requires `flat` |
| `framework_ref` | string | the tag `sk-estate` runs from | a released `skstacks-v*` tag |
| `vault_password_file` | path | `/etc/sk-estate/<cluster_name>.vault-pass` | |
| `acme_email` | string | required | |
| `sso.admin_email` | string | required | bootstrap admin |
| `sso.image` | string | the pin in `sk-estate` | `ghcr.io/goauthentik/server:<ver>@sha256:<digest>`, chosen by SE-07 from the version the lab's sksso stage runs |
| `cloudflare.tunnel_source` | `api`, `token` | `api` | tunnel profile only |
| `cloudflare.account_id` | string | `""` | |
| `cloudflare.dns_proxied` | bool | `false` | direct only |
| `tailscale.enabled` | bool | a file without the key: `true` (tunnel, tailnet), `false` (direct). `init` always writes it: `false` for a new tunnel or direct estate unless the answers turn Tailscale on (D13), `true` for tailnet | must be `true` for tailnet |
| `tailscale.login` | `authkey`, `url` | `authkey` | |
| `tailscale.login_server` | string | `""` | |
| `tailscale.hostname` | string | `""` | |
| `tailscale.accept_dns` | bool | `false` | |
| `ssh.tailnet_only` | bool | `false` | requires `tailscale.enabled` |
| `tls.ca_bundle` | absolute path | `""` (the system trust store) | a CA bundle on the estate host. `sk-estate doctor` passes it to curl as `--cacert` for its local SSO API query (`sso.bootstrap_retired`), so an edge certificate from an internal or staging CA verifies. The file may be missing when you validate; doctor then fails that check and names the setting. Never `-k`. Unset keeps the system trust store, and a certificate it does not know leaves the check SKIPPED |
| `firewall.enabled` | bool | `true` | must be `true` in `tailnet` (exit 65 otherwise): there `sso.<domain>` is private by DNS and the firewall only, because the sksso router has no `ClientIP` rule |
| `public_address.ipv4` / `.ipv6` | string | `""` | direct: required, or `auto` (the default route's address) |
| `private_client_cidrs` | list | `[<tailnet-v4-range>, <tailnet-v6-range>]` | |
| `swarm.default_addr_pool` | CIDR | `""` (Docker's `10.0.0.0/8`) | passed to `docker swarm init --default-addr-pool`; required when a host address or route is inside `10.0.0.0/8` (preflight `net.subnets`) |
| `dashboard.label` | string | `traefik` | one label |
| `sso.label` | string | `sso` | one label; the login host is `<label>.<domain>`. Must differ from `dashboard.label` and may not be a name the framework reserves (`traefik`, `www`, `capauth`, a role name). An app or `hostname` that would take the login host is refused by `app add`, `up`, `doctor` and preflight. Unset keeps `sso`, and every rendered file is unchanged. A value other than `sso` is passed to the sksso role as `SSO_LABEL` (needs a framework release that has it) |
| `overrides` | map role to map | `{}` | non-secret role keys merged last (advanced) |

`secrets.vault.yml` keys: `cloudflare_api_token` (skdoor and the tool only: Tunnel
Edit in tunnel mode, Zone DNS Edit, Zone Read), `cloudflare_acme_token` (skfence only:
Zone DNS Edit on the one zone, nothing else), `cloudflare_tunnel_token` (token
mode), `tailscale_auth_key` (authkey mode), `sksso_postgres_password`,
`sksso_secret_key`, `sksso_bootstrap_password`, `sksso_bootstrap_token`,
`skapp: {<app>: {<VAR>: <value>}}`. Never regenerated once present.

How settings become role keys (the generated vaults), main entries:

| Role | Keys set by sk-estate |
|---|---|
| skfence | `ACME_ENABLED: true`, `CLOUDFLARE_EMAIL`, `CLOUDFLARE_DNS_API_TOKEN` (= `cloudflare_acme_token`, never the API token), `CROWDSEC_ENABLED` (false until the shield step is done), `SSO_MIDDLEWARE_ENABLED: true`, `SHARED_CHAINS_ENABLED: true`, `DASHBOARD_AUTH_MODE: sso`, `DASHBOARD_HOST`, `DASHBOARD_CLIENT_CIDRS` (= `private_client_cidrs` when Tailscale is on), `PRIVATE_CLIENT_CIDRS`, `DROP_FORWARDED_HEADERS` (the seven headers of D3), `SKAPP_ROUTES_ENABLED: true`; tunnel: `TRUSTED_PROXIES`, `EXTRA_NETWORKS` |
| sksec | `ALLOWLIST_CIDRS`; tunnel: `BOUNCER_TRUSTED_PROXIES` |
| sksso | `CLUSTERNAME`, `DOMAIN`, `CLOUDFLARED` (flat), `placement_use_worker_constraint: false`, `IMAGE`, `postgres_user`, `postgres_password`, `authentik_secret_key`, `router_middlewares: [default@file]`, `api_token`, `extra_env` (bootstrap email, password, token) |
| skdoor | `MODE` (`tunnel` or `dns`), `TUNNEL_SOURCE`, `CLOUDFLARE_API_TOKEN` (= `cloudflare_api_token`), `TUNNEL_TOKEN`, `HOSTS`, `PRIVATE_ADDRESS_*`, `PUBLIC_ADDRESS_*` |
| sktailnet | `LOGIN_MODE`, `AUTH_KEY`, `LOGIN_SERVER`, `HOSTNAME`, `ACCEPT_DNS` |
| skhostfw | `PUBLIC_TCP_PORTS`, `SSH_ALLOW_FROM`, `TAILNET_ENABLED` (= `tailscale.enabled`) |
| skapp | `CLOUDFLARED`, `PRIVATE_CLIENT_CIDRS` (`[]` in direct without Tailscale), `TAILNET_ONLY` (tailnet), `apps.<name>.secrets` |

Why the token split: skfence's socket proxy runs with `SERVICES: 1` and `SECRETS: 1`,
so anything that reaches it can read the environment in service specs, including
`CLOUDFLARE_DNS_API_TOKEN`. The internet-facing edge therefore only ever holds a token
that can edit DNS in one zone; the token that can create and change tunnels stays in
skdoor's stack and the tool.

Framework hosts in `skdoor.HOSTS`: `sso.<domain>` is `public` in `tunnel` and `direct`
(Authentik guards its own pages) and `private` in `tailnet`. In `tailnet` that label
means private by DNS and firewall only: the sksso router (`sksso.yml.j2`) has no
`ClientIP` rule, so `firewall.enabled` is mandatory there (skhostfw with
`PUBLIC_TCP_PORTS: []` leaves 443 open only on the tailnet interface). A later card
may add `sksso.ROUTER_CLIENT_CIDRS` (default `[]`, rendering unchanged, so no rule-8
impact) as defence in depth; worth doing, not needed for the starter; the dashboard host is
`private-sso` when Tailscale is on, `sso` otherwise; then every app with its effective
visibility.

Swapping profiles is a settings change plus `up --execute`: the door step switches
`MODE` (removes the connector stack, deletes the CNAMEs it created, writes A records),
the firewall and edge re-render, Traefik restarts.

### 4.7 SE-06a, SE-06b, SE-06c: the sk-estate tool

Layout: `tools/sk-estate` (bash shim, same shape as `tools/skstacks-deploy`) and the
package `tools/sk_estate/` (`cli.py`, `answers.py`, `settings.py`, `secrets.py`,
`vault.py`, `instance.py`, `preflight.py`, `cloudflare_ro.py`, `state.py`, `up.py`,
`steps/`, `doctor.py`, `status.py`, `apps_cmd.py`, `down.py`, `authentik/`,
`requirements/`). Tests beside the tool as `tools/test_sk_estate_<area>.py`. The tool
runs on the system `python3` (3.12 or later) with the standard library plus PyYAML;
anything else lives in the controller venv. CI `tools-tests` installs only pytest and
PyYAML, so tests use fakes on `PATH` (`ansible-vault`, `ansible-playbook`, `docker`,
`tailscale`, `nft`, `systemctl`) and a loopback HTTP server for Cloudflare, as
`tools/test_skstacks_deploy.py` does.

Subcommands and flags (every subcommand takes `--instance DIR`, default
`$SK_ESTATE_INSTANCE` or `/srv/estate`, and `--json`):

| Command | Writes | Flags | Owner |
|---|---|---|---|
| `init` | the instance directory only | `--answers FILE`, `--update` (allow changed answers, keep secrets), `--framework-ref TAG` | SE-06a |
| `preflight` | nothing | `--check ID` (repeatable) | SE-06a |
| `up` | the host, with `--execute`; plan otherwise | `--execute`, `--only STEP` (repeatable), `--from STEP` | SE-06b |
| `doctor` | nothing (except the reversible ban probe) | `--check ID`, `--no-outside` | SE-06c |
| `status` | nothing | | SE-06c |
| `app add NAME` | `apps/NAME.yml` | `--kind`, `--image`, `--port`, `--visibility`, `--health`, `--hostname`, `--force` | SE-06c |
| `app list` | nothing | | SE-06c |
| `app secret set NAME VAR` | `secrets.vault.yml` | value on stdin only | SE-06c |
| `down` | the host, with `--execute` | `--execute`, `--teardown-cloudflare` | SE-06c |
| `reveal sso-admin-password` | nothing | refuses unless stdout is a TTY; never with `--json` | SE-06c |

`up` without `--execute` reads local state (state file, `docker info`, `nft list`,
`tailscale status`, read-only Cloudflare GETs) and renders into the run directory to
show diffs; it writes nothing else. This differs from `skstacks-deploy`'s
zero-subprocess dry run on purpose: a plan without reading the host would be guesswork.

Every command requires root (exit 77): the instance is root 0700 and the vault
password file lives in `/etc/sk-estate/`.
`init` needs `git`, `python3 -m venv` and PyYAML on the system Python (the tool reads
YAML before any venv exists); when missing it exits 69 naming
`apt-get install -y git python3-venv python3-yaml`. `init` creates the controller venv (ansible-vault
is needed to encrypt), from `tools/sk_estate/requirements/` (pinned
`ansible-core==2.21.3`, PyYAML, the Docker SDK, `requests`, the packages in
`v1/ansible/requirements-controller.txt`, and a pinned `community.docker` and
`community.general` collection file).

Answers file (`init --answers FILE`, YAML). Secrets are never inline: each comes from
a `*_file` path or an environment variable; an inline secret key is refused (exit 64).

```yaml
domain: example.com
cluster_name: estate
profile: tunnel                    # tunnel | tailnet | direct
hostnames: flat
acme_email: admin@example.com
sso:
  admin_email: admin@example.com
  admin_password_file: ""          # optional; else generated (reveal with sk-estate reveal)
cloudflare:
  api_token_file: /root/cf-token   # or env SK_ESTATE_CLOUDFLARE_API_TOKEN; tunnel, DNS, zone read
  acme_token_file: /root/cf-acme   # or env SK_ESTATE_CLOUDFLARE_ACME_TOKEN; DNS edit, one zone
  tunnel_source: api
  tunnel_token_file: ""            # token mode; or env SK_ESTATE_CLOUDFLARE_TUNNEL_TOKEN
# tailscale:                       # optional add-on (D13); left out, Tailscale stays off
#   enabled: true
#   login: authkey
#   auth_key_file: /root/ts-key    # or env SK_ESTATE_TAILSCALE_AUTH_KEY
ssh: {tailnet_only: false}
public_address: {ipv4: "", ipv6: ""}
sample_app: true
```

`init` twice with the same answers gives the same tree (vaults compared decrypted)
and keeps every secret; different answers without `--update` exit 65.

Exit codes:

| Code | Meaning |
|---|---|
| 0 | success; `doctor`: no check failed (warnings allowed) |
| 1 | a step or check failed; the output names the next action; state saved |
| 64 | usage error (bad flag, inline secret, malformed answers) |
| 65 | invalid data (`estate.yml`, an app file, answers that contradict the instance) |
| 69 | host unsupported or a prerequisite missing (OS, arch, Python, git, venv) |
| 70 | internal error |
| 75 | try again later: another run holds the lock, or a human action is pending (`needs_human` says which) |
| 77 | not root |
| 78 | no instance at `--instance` (run `init`) |

JSON output (`--json`, one object on stdout, nothing else on stdout):

```json
{"tool": "sk-estate", "version": "<framework tag or commit>", "command": "doctor",
 "instance": "/srv/estate", "ok": false, "exit_code": 1,
 "summary": {"pass": 18, "warn": 1, "fail": 1, "skip": 2},
 "checks": [{"id": "gate.closed", "status": "fail", "title": "...", "detail": "...",
             "next_action": "...", "evidence": {}}],
 "steps": [{"id": "edge", "status": "done", "changed": false, "verified": true,
            "detail": "...", "next_action": null}],
 "needs_human": null,
 "next_action": "..."}
```

`checks` for `preflight` and `doctor`, `steps` for `up` and `down` (statuses
`planned`, `skipped`, `done`, `changed`, `failed`, `pending`), and for `status`
additional keys `profile`, `hosts` (`[{name, visibility, url}]`), `services`
(`[{name, replicas}]`), `login` (`{url, username, password_hint}`), `backups`.
`needs_human` is `{"kind": "tailscale_login", "url": "..."}` and the like. No secret
ever appears in JSON or logs.

`up` steps, in order (`--only` and `--from` take these ids):

| Id | Action | Verified means |
|---|---|---|
| `preflight` | the preflight checks | no `fail` |
| `host.packages` | apt: `ca-certificates curl gnupg git python3-venv python3-yaml nftables logrotate` | `dpkg -s` each |
| `controller` | venv and collections | `ansible-playbook --version` equals the pin; collections listed |
| `render` | inventory and role vaults from settings, apps, secrets | decrypt round trip equals intent; `ansible-inventory --list` parses |
| `docker` | vendor apt repo, `docker-ce`, enabled | `docker info` server 25.0 or later |
| `swarm` | `docker swarm init --advertise-addr <default route IPv4>` (plus `--default-addr-pool` when `swarm.default_addr_pool` is set) if inactive | one node, manager, active |
| `datadir` | `/var/data/{config,runtime,logs}` root 0755 | present |
| `tailnet` | sktailnet (when enabled) | `Running`, address in `private_client_cidrs`; exit 75 on a pending login |
| `firewall` | skhostfw (when enabled) | table present and equal to the rendered file; the SSH rule covers the current session |
| `edge` | skfence (`CROWDSEC_ENABLED: false` on first install) | `skfence-prod_traefik` 1/1; `:8082/ping` OK; HTTPS on 127.0.0.1 answers |
| `shield` | sksec | crowdsec 1/1; the Traefik bouncer pulled within two intervals |
| `gate` | sksso | server, worker, postgres, redis running; `curl -k --resolve sso.<domain>:443:127.0.0.1 https://sso.<domain>/-/health/live/` gives 200 through the edge (DNS does not exist yet at this step; `-k` because certificates are `doctor`'s `tls.certs`) |
| `gate.admin` | add the bootstrap admin to `skadmin` (D11) | membership query true |
| `edge.final` | skfence with `CROWDSEC_ENABLED: true` (and its portal tile) | `default` chain names the bouncer; a `default@file` route answers, not 403 |
| `door` | skdoor (`tunnel` or `dns`) | connector 1/1 and `ready`; API status healthy; ingress and DNS equal the plan |
| `apps` | skapp per app file; app stacks without a file are removed | per app: running (or host port listening) and the edge answers per visibility |
| `verify` | the fast `doctor` subset | no `fail` |

Resumability: `.sk-estate/state.json`

```json
{"schema": 1, "framework_commit": "...", "updated_at": "...",
 "steps": {"edge": {"status": "done", "fingerprint": "sha256:...", "finished_at": "...",
                    "attempts": 1, "last_error": null}},
 "facts": {"tailnet_ipv4": "...", "tailnet_ipv6": "...", "public_ipv4": "...", "swarm_node_id": "..."},
 "pending_human": null}
```

A step is skipped when it is `done`, its fingerprint (sha256 of the role's rendered
plaintext vars, the framework commit and the step's code version) is unchanged and
its verification passes; otherwise it runs again. Every step is idempotent, so a
killed run is resumed by running `up --execute` again. Lock: `fcntl.flock` on
`.sk-estate/lock`.

`preflight` checks (read only): `os.supported`, `arch.supported`, `python.version`,
`host.root`, `cpu.count`, `ram.total`, `disk.free`, `ports.free` (80, 443, 8082),
`time.sync`, `net.outbound` (Docker Hub, ghcr.io, download.docker.com, github.com,
api.cloudflare.com, the ACME directory, the Tailscale package repo and control or
login server), `net.subnets` (fail when: a host route or address overlaps
`172.16.0.0/16` or the `docker_gwbridge` range; a host route or address overlaps
`10.0.0.0/8`, the Swarm default pool that holds the ingress network `10.0.0.0/24`,
and `swarm.default_addr_pool` is unset, or overlaps that pool when set; any address or
route on an interface other than the tailnet one lies inside `private_client_cidrs`,
as on a carrier-grade NAT ISP or with NetBird, since such a peer would pass the private
rule), `net.tun` (`/dev/net/tun` exists, when Tailscale is enabled; fails in an LXC
without it), `docker.existing` (absent, or 25.0 or later and not part of a
multi-node swarm), `firewall.ufw` (warn when active), `cf.api_token` (active, has the
scopes the profile needs), `cf.acme_token` (active, can list DNS records in the zone;
fails when it equals the API token), `cf.zone`,
`cf.tunnel_access` (tunnel and api), `cf.dns_access`, `dns.conflicts` (planned names
that already have a record the kit does not own), `tailscale.control`, `apps.private_network`
(a `private` or `private-sso` app without Tailscale or an explicit `private_client_cidrs`
fails, since `up` refuses it; added with D13).
Thresholds for `ram.total`, `cpu.count` and `disk.free` come from SE-08's
measurements (docs/starter-estate/REQUIREMENTS.md): warn below 3.5 GiB RAM, fail below 3 GiB; warn below 4
CPUs, fail below 2; warn below 20 GiB free, fail below 10 GiB.

`doctor` checks: `swarm.single_node`, `services.replicas`, `images.pinned` (a running
image with a floating tag fails; images the framework builds locally,
`skfence-<env>-error-pages:src-<hash>` and the other `-error-pages` sidecars, are exempt
with the same predicate as `v1/tests/test_no_latest_images.py`), `pins.framework` (submodule at `framework_ref`),
`tls.certs` (every host serves a valid, non-self-signed certificate for its name,
more than 14 days left), `edge.dashboard_private`, `gate.sso_up`, `gate.closed` (an
unauthenticated request to every `sso` app gets a redirect to `sso.<domain>`),
`gate.admin_group` (the admin group has a member), `sso.bootstrap_retired` (warns while
`AUTHENTIK_BOOTSTRAP_PASSWORD` or `_TOKEN` is still in the SSO service specs: set
`overrides.sksso.BOOTSTRAP_RETIRED: true`, run `up --from gate`, retire the token; sksso README), `public.listed` (lists every public
app), `private.refused_from_tunnel` (from a probe container on `cloud-door-<env>`:
forged `Host` of each private name, 404), `private.ingress_clean` (live ingress has no
private name and ends with the 404 rule), `private.reachable_tailnet`,
`tunnel.healthy`, `dns.records`, `shield.bouncer_live`, `shield.ban_enforced` (tunnel:
add a decision for a `192.0.2.x` address, send a request from the probe container
with that address in `X-Forwarded-For`, expect 403, delete the decision, expect the
normal answer; direct: the same from the public address; tailnet: skip),
`shield.real_ip` (the access log records the forwarded address), `ports.listening`
(no unexpected listener off loopback), `firewall.active`, `ssh.exposure`,
`host_apps.bind` (fail on loopback only, warn on `0.0.0.0` or `::`),
`secrets.files` (vault password file 0600, vaults encrypted, rendered env files not
world readable; lists apps with `secret_env: true`), `time.sync`, `disk.free`, `backups.status` (warns with
what is not backed up). Probe containers reuse the pinned Traefik image (it has
`wget`); no new image.

## 5. Supported hosts

Ubuntu 24.04 LTS (Python 3.12) and Debian 13 (Python 3.13), x86_64 and aarch64.
Debian 12 is out (fact 15). 32-bit ARM is out.

Every image the starter runs has an arm64 build (registry manifests checked
2026-12-03; the pinned digests are multi-arch indexes):

| Image | Platforms |
|---|---|
| `traefik:v3.7.23@sha256:a40377...` | amd64, arm64, arm, ppc64le, s390x |
| `tecnativa/docker-socket-proxy:v0.5.0` | amd64, arm64, arm, 386, ppc64le, s390x |
| `ldez/traefik-certs-dumper:v2.11.4@sha256:a34b27...` | amd64, arm64, arm, 386 |
| `python:3.15-slim` (error-pages base, built locally) | amd64, arm64, and others |
| `crowdsecurity/crowdsec:v1.8.3@sha256:37c8e8...` | amd64, arm64, arm, 386 |
| `postgres:18.6@sha256:e3d24f...`, `postgres:18.7-bookworm@sha256:194e55...` | amd64, arm64, and others |
| `redis:8.10.3@sha256:1f8829...` | amd64, arm64, and others |
| `ghcr.io/goauthentik/server` (2024.4.2 and current releases) | amd64, arm64 |
| `cloudflare/cloudflared:2026.12.2@sha256:1984c6...` | amd64, arm64 |
| `traefik/whoami:v1.12.0@sha256:c4717a...` | amd64, arm64, arm |

The CrowdSec bouncer plugin is vendored Go source run by Traefik's interpreter, so it
has no architecture. Docker and Tailscale publish arm64 apt packages for both distros.

## 6. Who owns which file

| Card | Owns (creates or is the only editor) |
|---|---|
| SE-00 | `docs/starter-estate/DESIGN.md` |
| SE-01 | `v1/ansible/core/skfence/**`; the `extra_dynamic_reserved_prefixes` input in `v1/ansible/shared/tasks/render_extra_dynamic_files.yml` (default `[]`) and the `SKAPP_ROUTES_ENABLED` knob that turns it on (default `false`); `v1/tests/fixtures/skfence-legacy/**`; new `v1/tests/test_skfence_*` files; `v1/tests/render/vars/skfence.*.yml`; the `### skfence` section of the catalog |
| SE-02 | `v1/ansible/optional/skdoor/**`; `v1/tests/test_skdoor_*`; `v1/tests/fixtures/skdoor/**`; `v1/tests/render/vars/skdoor.*`; `v1/ansible/shared/networks` (regenerated for `cloud-door-*`); `### skdoor` catalog section |
| SE-03 | `v1/ansible/optional/sktailnet/**`; its tests and render vars; `### sktailnet` |
| SE-04 | `v1/ansible/optional/skhostfw/**`; its tests and render vars; `### skhostfw` |
| SE-05 | `v1/ansible/optional/skapp/**` (including `app_schema.py`); its tests, render vars and fixtures; `### skapp` |
| SE-07 | `templates/config-repo/starter/**`; the new starter section of `templates/config-repo/README.md`; a test that the examples validate (`scripts/tests/`) |
| SE-06a | `tools/sk-estate`; `tools/sk_estate/{__init__,cli,answers,settings,secrets,vault,instance,preflight,cloudflare_ro,framework}.py`; `tools/sk_estate/requirements/`; their tests; the `## sk-estate` section skeleton in `tools/README.md` |
| SE-06b | `tools/sk_estate/{up,state}.py`, `steps/`, `authentik/`; their tests |
| SE-06c | `tools/sk_estate/{doctor,status,apps_cmd,down}.py`; their tests |
| SE-10 | `docs/starter-estate/QUICKSTART.md`; the agent runbook in `AGENTS.md`; README pointers; the catalog's "At a glance" table and intro list; the service list in `v1/README.md` |
| SE-11 | `tools/sk_estate/backup.py` and its tests |
| SE-12 | `docs/starter-estate/SECURITY-REVIEW.md` |

Shared files and how they merge:

- `CHANGELOG.md`: each behaviour PR adds its own `### ` subsection at the end of the
  topmost section (`## Unreleased`, or the release being cut), with an
  **Instance action** line, and never edits another card's text. On a rebase conflict
  keep both. `tools/changelog_placement.py` checks placement.
- `docs/v1-service-catalog.md`: each card edits only its own `### <role>` section;
  SE-10 adds the table rows after the roles merge.
- `tools/README.md`: SE-06a writes the section with the subheadings `### init`,
  `### preflight`, `### up`, `### doctor, status, app, down`, `### exit codes and JSON`;
  each SE-06 card fills its own.
- `tools/sk_estate/cli.py`: SE-06a registers every subcommand with a stub that exits
  70; SE-06b and SE-06c replace only their own dispatch lines.
- This document: a later card may correct its own section in its PR, with a dated note.

## 7. Known limits (to document, not hide)

- `X-Forwarded-For` behind the tunnel: Cloudflare appends the visitor, so the leftmost
  entries are visitor-controlled. CrowdSec and the bouncer read the rightmost trusted
  entry; an app that reads the leftmost entry can be fooled.
- skapp secrets are versioned (`skapp-<name>-<env>-<var>-<hash>`); the play removes the
  versions no service uses any more after a rotation, as skdoor does.
- Cloudflare's free plan caps a proxied request body at 100 MB and times out an origin
  response after 100 seconds. Large uploads and long requests belong on `tailnet` or a
  `direct` server.
- Cloudflare terminates TLS for tunnel traffic and sees it in clear. The client
  address comes from Cloudflare's `X-Forwarded-For`; the trust boundary is Cloudflare.
- Certificates are issued per hostname, and Certificate Transparency logs publish
  every name, private ones included. Choose names that reveal nothing.
- The SSO cookie is scoped to the whole zone. Use a domain dedicated to the estate.
- `sso` means members of the admin group (default `skadmin`). Wider access needs an
  app-specific provider, which the kit does not create yet.
- skfence's default security headers include a Content Security Policy that applies to
  every skapp app; an app that loads third-party scripts or fonts is blocked until
  `skfence.SECURITY_HEADERS` is set.
- One node: no high availability; a reboot or Docker upgrade is downtime.
- Backups: only sksso's local database dump; nothing leaves the machine until SE-11.
- `private` trusts the whole tailnet. That includes devices shared into it from other
  tailnets and anything another node forwards: a node with Funnel or `tailscale serve`
  proxying to this host makes internet traffic arrive from a tailnet address and pass
  the private rule. Restrict who may reach this host's 80 and 443 with tailnet access
  rules, and do not share this node out.
- An app with `secret_env: true` has its secret values in its service spec, readable
  with `docker service inspect` by anyone with Docker access on the host.
- skfence's socket proxy can read service specs, so the ACME token (DNS edit on one
  zone) is readable by anything that reaches it. That is why it is separate from the
  tunnel token.
- The SSO server and worker run as host uid 1000 (no `user:` in the sksso template, no userns-remap),
  so any process running as that uid can read their environment and files, including the signing
  secret key.
  Accepted for the starter; see the QUICKSTART limits for when it matters and what to do instead.
- Add-on roles without `CLOUDFLARED` cannot use flat hostnames on the starter.
- Port 8082 (Traefik metrics and ping) is published on every interface; skhostfw
  closes it to the outside.
- Debian 12 and 32-bit ARM are not supported.
- Tunnel ingress set in the Cloudflare dashboard (token mode without Tunnel Edit) is not
  verified by `doctor`.

## 8. Needs owner decision

- Tailnet range literals versus the estate denylist: the CI denylist pattern that keeps
  real tailnet addresses out of the public tree also rejects the generic tailnet range
  literals, which `skhostfw`, `skapp`, `skfence` examples and the starter template need as
  defaults. Proposed: the denylist owner narrows that pattern so the two exact generic
  range strings pass while any host address in the block still fails, and the literals
  live in one shared vars file the roles read. Until then, PRs that carry the literals
  stay red on `scan`.

1. **skfence's dashboard default.** Without `DASHBOARD_AUTH_HASH`, skfence serves its
   dashboard and API to anyone who reaches it (fact 3); skfenceha fixed the same case on
   2026-11-09. Changing skfence's default changes existing estates, so this design does
   not: `DASHBOARD_AUTH_MODE` unset means `legacy`. The starter sets `sso`. Default
   taken: keep `legacy`; recommend a separate PR that flips the default to `lan` like
   skfenceha, with an instance action.
2. **Republishing the config template.** Merging SE-07 turns `config-template-drift`
   red until `skstacks-config-template` is regenerated and pushed by hand. Default
   taken: SE-07 merges with that one job red and an owner republishes right after.

## 9. Lab checks this design depends on

Each is a done criterion for the named card:

- Traefik's `ClientIP` and an `ipAllowList` without strategy ignore `X-Forwarded-For`
  with `trustedIPs` set (SE-03: forged `Host`, SNI and `X-Forwarded-For` through the
  tunnel stub all get 404).
- The connector's address seen by Traefik is on `cloud-door-<env>` (SE-02: the access
  log `ClientAddr`, the connection's remote address, is inside the door subnet for a
  request through the tunnel. `ClientHost` comes from `X-Forwarded-For` and only
  proves the header is trusted, so it is not the check).
- Forged forwarded headers through the tunnel are dropped or overwritten (SE-01: the
  `X-Forwarded-Uri` and `X-Forwarded-Proto` tests in section 4.1).
- skhostfw on the tailnet interface: from a tailnet peer, 80 and 443 open and 8082,
  2377, 7946, 4789 and a `0.0.0.0` host listener closed; DHCPv4 and DHCPv6 leases renew
  with the table loaded (SE-04).
- A tailnet client's address survives host-mode DNAT (SE-03).
- The Authentik login renders under skfence's CSP (SE-01).
- skhostfw's drop of a published port wins over Docker's accept, before and after a
  Docker restart and a reboot (SE-04, with an outside scan).
- Authentik bootstrap variables create `akadmin` on the pinned version (SE-06b).
