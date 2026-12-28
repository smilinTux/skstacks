# skmesh (Netbird)

Self-hosted WireGuard mesh VPN (Netbird: management, signal, relay,
dashboard, Postgres) with optional bundled coturn, fronted by Traefik. Users
log in either with NetBird's own embedded IdP (`AUTH_MODE: standalone`,
default) or through this cluster's Authentik SSO (`AUTH_MODE: authentik`).
An optional service with `dev` and `prod` playbooks (the dev one exists for
test clusters; hostnames get the usual `-dev` suffix).

## Dashboard image

`skmesh.DASHBOARD_IMAGE` (optional) lets an instance pin its own dashboard
image instead of the framework default. This exists because an instance
already running a private, branded dashboard fork (for example
`ghcr.io/smilintux/skmesh`) would otherwise have that image silently
swapped out from under it on the next deploy from this framework - the
default is deliberately not the only option.

Default (unset): the upstream `netbirdio/dashboard` release paired with the
pinned NetBird version, tag plus digest (`v2.103.1` for NetBird 0.85.2; see
`src/config/skmesh/skmesh.yml.j2`). This is not
pullable from a private fork's own registry, so an instance that depends
on one (see "Instance notes" below) must set `DASHBOARD_IMAGE` explicitly;
this framework does not ship or publish that fork's image.

## Authentication (`AUTH_MODE`)

`skmesh.AUTH_MODE` picks where users log in. Default: `standalone`.

| | `standalone` (default) | `authentik` |
|---|---|---|
| IdP | NetBird's embedded IdP (Dex), served by management at `https://<skmesh host>/oauth2` | the cluster's sksso (Authentik), application `AUTHENTIK_APP_SLUG` (default `skmesh`) |
| users | local email/password users kept by NetBird | Authentik users (password today, whatever Authentik's flows allow later) |
| first login | the dashboard's setup page creates the owner (`POST /api/setup`, open until an owner exists: do it right after the first deploy) | the first Authentik user to log in becomes the owner |
| needs | nothing else | sksso deployed, `sksso.api_token` registered (sksso README), `IDP_MANAGER_PASSWORD`, `SSO_HOST_IP` |
| CLI login | PKCE via `http://localhost:53000/` (Dex `netbird-cli` client) | PKCE via `http://localhost:53000`; device code flow with `DEVICE_AUTH_FLOW: true` |

Why `standalone` is the default: it is the only mode that works with no
other stack and no one-time setup, which is what a framework default should
be (and it is NetBird's own default since v0.62). `authentik` is a
deliberate opt-in because it needs sksso and its automation token. An
instance whose vault predates `AUTH_MODE` and carries
`NETBIRD_AUTH_CLIENT_ID` (it was Authentik-wired) must set `AUTH_MODE`
explicitly: the deploy refuses to guess, so it never silently moves an
Authentik install onto a different user store.

**`authentik` mode is automated.** Before the stack starts (NetBird
management exits at startup if its issuer's discovery document is missing),
the deploy runs `tasks/authentik.yml`: from a throwaway container on
`sksso-<env>`'s overlay network it calls the Authentik API with
`sksso.api_token` (read from sksso's vault) and creates or updates, all
idempotent and drift-correcting:

- OAuth2/OpenID provider `<AUTHENTIK_APP_SLUG>`: public client
  `NETBIRD_AUTH_CLIENT_ID` (default `skmesh`), PKCE, `sub` = the user's
  numeric id (NetBird's Authentik IdP manager looks users up by it;
  `AUTHENTIK_SUB_MODE` overrides it, see below),
  redirect URIs `https://<skmesh host>/nb-auth`, `/nb-silent-auth`, the
  site root `https://<skmesh host>/` (the dashboard's main login sends it) and
  `http://localhost:53000`, scopes openid, email, profile, offline_access
  and goauthentik.io/api, the default self-signed signing key;
- application `<AUTHENTIK_APP_SLUG>` with that provider;
- service account `IDP_MANAGER_USERNAME` (default `skmesh-idp-manager`) in a
  group whose role grants only `authentik_core.view_user`, with an
  app-password token whose key is `IDP_MANAGER_PASSWORD`;
- with `DEVICE_AUTH_FLOW: true`, the default brand's device code flow, only
  if the brand has none (never overwritten).

The application also gets a real logo: `src/config/skmesh/icon.png`
(NetBird's upstream icon, see `shared/third_party/dashboard-icons/NOTICE.md`)
is copied to sksso's media volume as `application-icons/sk/netbird.png` and
set as `meta_icon`. Override with `AUTHENTIK_TILE_ICON_FILE` /
`AUTHENTIK_TILE_ICON_NAME`, or fall back to a `fa://fa-...` glyph with
`AUTHENTIK_TILE_ICON` if the copy ever fails.

**`AUTHENTIK_SUB_MODE` (keep what a live instance started with).** NetBird
stores each user under the token's `sub`. An instance whose provider was
created by hand, or before this provisioner, may use Authentik's default
`hashed_user_id`; forcing `user_id` there makes the owner's next login a new
user without the owner role. Check the NetBird user ids first: 64 hex
characters means `hashed_user_id`, set `AUTHENTIK_SUB_MODE: hashed_user_id`.
With hashed ids the IdP manager logs `user ... not found in IDP` (it looks
users up by numeric id); logins and roles are unaffected.

**`AUTHENTIK_EXTRA_REDIRECT_URIS` (custom dashboard builds).** The provider
gets `/nb-auth`, `/nb-silent-auth`, the site root `https://<host>/` and
`http://localhost:53000`, strict. A custom dashboard build that returns to
another path lists it in `AUTHENTIK_EXTRA_REDIRECT_URIS`, otherwise every
redeploy drops it and login stops with "Redirect URI Error".

**Application bindings.** If the `skmesh` application has policy bindings
(for example an admin group), bind the `IDP_MANAGER_USERNAME` group too.
Otherwise Authentik answers the IdP manager's client_credentials login with
`invalid_grant` and management logs `unable to get authentik token,
statusCode 400`.

The tile opens in a new tab like every other portal tile
(`skmesh.AUTHENTIK_TILE_OPEN_IN_NEW_TAB`, default `true`; Authentik's own default
is false). The deploy sets it on create and puts it back if it drifts.

Every secret goes in on stdin; the task is `no_log` and the provisioner
prints status lines only. Management reaches `sso<-env>.<base>` through an
`extra_hosts` entry to `SSO_HOST_IP` (the edge), and the dashboard's
`AUTH_*` settings are rendered from the same values as `management.json`.
If sksso's certificate is signed by a private CA, give management that CA
with `EXTRA_CA_CERT` (PEM); it is mounted into `/etc/ssl/certs/`.

If `sksso` enforces CSRF-trusted origins, add this stack's `skmesh.*`
hostname to `sksso.csrf_extra_origins` in sksso's vault so login redirects
are not rejected.

`DISABLE_PROMPT_LOGIN` (default `true`): NetBird otherwise sends `prompt=login` on the
SSO flow, and Authentik then asks for the password twice (seen on the iOS app: a login,
a second login, then the authorize). Set `false` to force a fresh login every time.

## Traefik middlewares (`TRAEFIK_MIDDLEWARES`)

`skmesh.TRAEFIK_MIDDLEWARES` (list or comma string, default empty) sets the
middlewares of every skmesh HTTP router: management API, management gRPC, oauth2
(standalone mode only), signal, relay and dashboard. Empty renders no middlewares
label, exactly as before. Typical use, with sksec deployed first:

```yaml
skmesh:
  TRAEFIK_MIDDLEWARES:
    - crowdsec-bouncer@file
```

What happens when CrowdSec is unavailable depends on sksec's `BOUNCER_MODE`
(sksec README, "Bouncer mode"):

- `plugin` (the default since v2.26.39): `crowdsec-bouncer@file` is the CrowdSec
  bouncer plugin inside Traefik, in stream mode. With the default
  `BOUNCER_UPDATE_MAX_FAILURE: -1` it fails open: a LAPI outage keeps the last
  decision list enforced and never refuses traffic, so peers keep reaching
  management, signal and the relay. A whole number N there fails closed after N
  failed pulls instead.
- `forwardauth` (the fallback container): fails closed. If the bouncer is down,
  peers cannot reach management, signal or the relay through Traefik, and logins
  fail.

In both modes a ban is enforced: a peer or operator address that CrowdSec bans is
refused like any other client. Put the operators' and the peers' usual ranges in
`sksec.ALLOWLIST_CIDRS`. Peers already connected keep their WireGuard tunnels.

## Reverse proxy trust (`TRUSTED_PROXIES`)

Peers reach management through Traefik, so management reads the client address
from `X-Forwarded-For` (or `X-Real-Ip`). NetBird only does that for connections
from `ReverseProxy.TrustedPeers`, and since NetBird v0.79 an empty `TrustedPeers`
means every source (`0.0.0.0/0` and `::/0`). The framework used to render
`TrustedPeers: ["0.0.0.0/0"]`, so any client (one connecting straight to the
published gRPC port 33073, for example) could send its own `X-Forwarded-For` and
claim any address as the peer's connection IP, which geolocation posture checks
read. NetBird's
upgrade notes ("reverseProxy.trustedPeers") say to set both `trustedHTTPProxies`
and `trustedPeers` to the reverse proxy's address or network.

`management.json` therefore renders `TrustedPeers` and `TrustedHTTPProxies` as the
same list:

- unset (default): the `cloud-public-<env>` subnet from the play's network list
  (`skmesh_<env>_networks`, default `172.16.200.0/24` in prod, `172.16.202.0/24`
  in dev; `shared/networks`). That is the overlay the Traefik routers reach
  management on (`traefik.swarm.network`). A connection from anywhere else is
  taken at its own address, and its forwarded headers are ignored.
- `skmesh.TRUSTED_PROXIES` (list of CIDRs) replaces it, for an estate whose
  `cloud-public-<env>` was created with another subnet (check with
  `docker network inspect cloud-public-<env> --format '{{range .IPAM.Config}}{{.Subnet}}{{end}}'`)
  or that sits behind a tunnel or CDN (add the edge's ranges, so its hop in
  `X-Forwarded-For` is skipped too).

`TrustedHTTPProxiesCount` stays 0: NetBird walks `X-Forwarded-For` from the right
and takes the first address outside the list, which with Traefik's default (it
replaces `X-Forwarded-For` from an untrusted client) is the real client. The play
refuses a list that is empty, is not CIDRs, or holds a `/0`. management restarts
on every skmesh deploy, so a change applies on the next one.

```yaml
skmesh:
  TRUSTED_PROXIES:
    - 172.16.200.0/24
```

## 503 while a backend is down (Traefik fallback router)

While a skmesh service has no running task (a redeploy, a crash loop, a node
drain), Swarm drops its Traefik labels and the skmesh host falls through to the
fence's priority-1 catch-all, which answers 403. A NetBird client maps a 403 on
GetServerKey to gRPC PermissionDenied, leaves its retry loop and stays in
`NeedsLogin` until someone runs `netbird up` on it by hand.

So the playbook also renders `src/config/skmesh/traefik-unavailable.yml.j2` to
`/var/data/config/<fence>-<env>/dynamic/skmesh-<env>.yml` for each fence
(`skfence`, `skfenceha`) whose dynamic directory exists on the manager. It is one
file-provider router for the whole skmesh host at priority 2 (above the
catch-alls, below every skmesh label router) to a load balancer with no servers,
so the host answers **503** whenever no label router matches. Clients map that to
Unavailable and keep retrying. Nothing changes while the services run. The
fallback carries no middlewares (no `default@file` chain, no error pages), so a
down dashboard shows Traefik's bare "no available server" 503 instead of the
catch-all's 403 page. No fence directory on the manager: nothing is written
(deploy the fence first, then skmesh). Removing skmesh does not delete the file;
remove it by hand.

On skfenceha the `dynamic/` directory is shared NFS, and a write from one manager
does not wake the file watch on the others. On every run the play therefore
touches the skfenceha copy on every manager in the target manager group
(`target_manager_group`, default `swarm_managers`), so each traefik-worker loads
it, the VIP holder included. A manager that is down or refuses does not stop the
deploy: after the stack deploy the play prints a WARNING naming each manager it
missed, with the `touch` command to run there by hand. The fences reserve the name `skmesh-<env>.yml`: an
`EXTRA_DYNAMIC_FILES` entry with that `dest` is refused.

The peer-side safety net for peers that already went to `NeedsLogin` is
skpatch-hosts' opt-in `skpatch_hosts_netbird_keepup` timer.

## TURN / STUN

Set `skmesh.DEPLOY_COTURN: true` to run coturn as part of this stack;
leave it `false` (default) if the cluster already runs a shared TURN
server (e.g. eturnal, or another app's coturn) that Netbird's `TURNConfig`
should point at instead.

### Bundled coturn

coturn joins Swarm's predefined `host` network (a swarm service ignores
`network_mode`), so it binds 3478 (tcp+udp), 5349 (TLS+DTLS, with
`TURN_TLS`) and its relay range directly on the node, sees real client
addresses and needs no per-port mapping. It reads
`/var/data/config/skmesh-<env>/turnserver.conf` (rendered, 0640, holds the
secret; nothing secret is on the command line or in its env), starts as
root to read that and the TLS key, and runs as `nobody`. It never relays to
private, loopback, link-local, CGNAT or documentation ranges
(`denied-peer-ip`), so a TURN client cannot use it to reach this host or the
LAN; `TURN_ALLOWED_PEER_IPS` re-opens specific ranges. `external-ip` is
rendered as the bare public address on purpose: the `<public>/<private>`
form makes coturn whitelist the private address as a peer, which would open
this node's own LAN address (sshd and anything else listening) to every TURN
client. An explicit `COTURN_EXTERNAL_IP: <public>/<private>` is kept as
given, with that consequence. Management hands out
TURN REST credentials minted from `TURN_SECRET` (`TURN_TIME_BASED_CREDENTIALS`
defaults to true with `DEPLOY_COTURN`; coturn's `use-auth-secret` refuses the
static `TURN_USER`/`TURN_PASSWORD`). Other clients, such as Nextcloud Talk
(skhub `TALK_SIGNALING: internal`), use the same secret.

```yaml
skmesh:
  DEPLOY_COTURN: true
  TURN_DOMAIN: turn.<base>             # default turn.<base>; must resolve to the public address
  COTURN_EXTERNAL_IP: 203.0.113.10     # public address the router forwards to this node
  COTURN_RELAY_IP: 192.0.2.9           # optional: this node's LAN address (relay-ip; external-ip stays the bare public IP, see below)
  TURN_MIN_PORT: 49152                 # relay range, udp
  TURN_MAX_PORT: 49999
  TURN_TLS: true                       # 5349 TLS/DTLS with the Traefik certificate for TURN_DOMAIN
  # TURN_TLS_DUMP_DIR: /var/data/runtime/skfence-<env>/certs   (default: skfence's dumper output, <domain>/ inside)
  # COTURN_PLACEMENT_CONSTRAINTS: ["node.role == manager"]                   (default; global on matching nodes)
```

With `TURN_TLS` the dashboard service carries a router for `TURN_DOMAIN`
whose only job is to make Traefik obtain and renew that certificate
(`service=noop@internal`, it serves nothing); skfence's
`traefik-certs-dumper` writes it under `TURN_TLS_DUMP_DIR/<TURN_DOMAIN>/`. coturn mounts the dumper's root (the dumper recreates the domain directories on every dump, and a missing bind source is rejected), and
waits for the files at start and restarts itself when they change
(`COTURN_CERT_CHECK_S`, default 600).

Router forwards to the node: 3478 tcp+udp, 5349 tcp+udp, the relay range
udp. Host firewall: the same. The relay range may sit inside the kernel's
ephemeral range (coturn only binds a relay port while an allocation holds
it); keep it inside whatever the router forwards. `TURN_DOMAIN` must not be
proxied by a CDN (TURN is not HTTP).

To use a shared TURN server that authenticates with a shared secret
(coturn `use-auth-secret` + `static-auth-secret`, eturnal `secret`, the
"TURN REST API" scheme that Nextcloud Talk also uses):

```yaml
skmesh:
  TURN_URI: "turn:<turn-host>:3478"          # default: turn:turn.<base>:3478
  STUN_URIS: ["stun:<stun-host>:3478"]       # default: [stun:turn.<base>:3478]
  TURN_TIME_BASED_CREDENTIALS: true          # default: false (static TURN_USER/TURN_PASSWORD)
  TURN_SECRET: "<that server's shared secret>"
```

Management then hands each peer HMAC-SHA1, time-limited TURN credentials
(`CredentialsTTL` 12h) derived from `TURN_SECRET`; `TURN_USER` and
`TURN_PASSWORD` are unused and may be omitted. The other app's credentials
are untouched: both derive from the same secret. Point `STUN_URIS` at a
STUN server that sees the client's real source address: a TURN server
published through Docker Swarm's ingress routing mesh answers STUN with the
ingress SNAT address, which is useless as a server-reflexive candidate.

## Relay

The NetBird relay listens on `:33080` inside the stack and is routed by
Traefik at `PathPrefix(/relay)` on the `skmesh` host (the WebSocket path
NetBird clients dial). Set `NETBIRD_RELAY_ENDPOINT` to
`rels://skmesh.<base>:443` (keep the `rels://` scheme: TLS ends at Traefik).
Peers whose relay support is on use the relay, not TURN relay candidates,
for traffic that cannot go peer to peer.

## Images

`MANAGEMENT_IMAGE`, `SIGNAL_IMAGE`, `RELAY_IMAGE`, `POSTGRES_IMAGE` and
`POSTGRES_BACKUP_IMAGE` (optional) override the framework defaults, e.g. to
pin `tag@sha256:digest`.

Defaults: NetBird `0.85.2` (management, signal, relay) and dashboard
`v2.103.1`, each pinned as `tag@sha256:<multi-arch index digest>`.

**Upgrading from 0.82/0.83 to 0.85.2.** The 0.84.x and 0.85.x release notes list
no manual step for a self-hosted server: management adds a column by automatic
migration, and the new signal/relay peer authentication is opt-in (it needs a
signing key, so `NB_AUTH_SECRET` keeps working). Dashboard v2.102.1 only adds an
optional assistant endpoint; v2.103.1 adds an Exit Nodes page (hidden unless
`EXIT_NODES_ENABLED`) and a ca-certificates CVE fix. Take a database dump first, then redeploy.

**Upgrading from 0.80.0 to 0.82.0.** The 0.81.x and 0.82.0 release notes list
no breaking change and no manual step (0.82.0 adds a separate access-log store
that by default follows the main store). Take a database dump first, then
redeploy. Done on two live instances (from 0.79.0 and from 0.80.0) 2026-11-08.

**Upgrading from 0.79.0 (framework v2.26.5 and older).** The NetBird 0.80.0
release notes list no breaking change and no manual step. Management's
automatic schema migration at start adds a `public_id` column (indexed) to
the policies, routes and network resources tables: additive, nothing is
rewritten. Take a database dump first (the `postgres-db-backup` sidecar's
latest dump, or `pg_dump` by hand), then redeploy. Rolling back to 0.79.0
leaves the extra columns in place, which 0.79.0 ignores.

## Required instance vars (vault)

`skmesh-prod_vault.yml` (see the framework README's "Instance contract" for
the lookup path):

```yaml
skmesh:
  # REQUIRED - no framework default, these are estate-specific
  CLUSTERNAME: "<your-cluster-name>"
  DOMAIN: "<your-domain>"
  NETBIRD_DATASTORE_ENC_KEY: "CHANGE_ME"   # openssl rand -base64 32
  NETBIRD_RELAY_AUTH_SECRET: "CHANGE_ME"   # openssl rand -base64 32
  POSTGRES_PASSWORD: "CHANGE_ME"           # openssl rand -base64 32
  TURN_PASSWORD: "CHANGE_ME"               # openssl rand -base64 32 (unused with TURN_TIME_BASED_CREDENTIALS)
  TURN_SECRET: "CHANGE_ME"                 # openssl rand -base64 32, or the shared TURN server's secret
  TURN_USER: ""                            # unused with TURN_TIME_BASED_CREDENTIALS
  COTURN_EXTERNAL_IP: ""
  NETBIRD_RELAY_ENDPOINT: ""     # e.g. rels://skmesh.yourdomain.com:443

  # optional
  AUTH_MODE: standalone          # standalone (default) | authentik, see "Authentication"
  # authentik mode (required there, unused in standalone)
  IDP_MANAGER_PASSWORD: ""       # openssl rand -hex 32: the IdP manager's app password
  SSO_HOST_IP: ""                # IP where the management container reaches sksso (the edge)
  # authentik mode, optional
  NETBIRD_AUTH_CLIENT_ID: skmesh # OIDC client id (public client)
  AUTHENTIK_APP_SLUG: skmesh     # application/provider slug; issuer https://sso<-env>.<base>/application/o/<slug>/
  AUTHENTIK_APP_NAME: SKMesh
  IDP_MANAGER_USERNAME: skmesh-idp-manager
  DEVICE_AUTH_FLOW: false        # true: device code flow for headless `netbird up` (sets the brand's flow if unset)
  SSO_HOST: ""                   # default sso<-env>.<base>
  EXTRA_CA_CERT: ""              # PEM of a private CA in front of sksso
  AUTHENTIK_INTERNAL_URL: ""     # default http://sksso-<env>_server:9000
  AUTHENTIK_NETWORK: ""          # default sksso-<env>
  AUTHENTIK_VAULT_FILE: ""       # default: sksso's vault beside this one
  AUTHENTIK_AUTHORIZATION_FLOW: default-provider-authorization-implicit-consent
  AUTHENTIK_AUTHENTICATION_FLOW: ""  # login flow for skmesh only, e.g. capauth-authentication
                                  # (sksso CAPAUTH_ENABLED: password form + CapAuth button,
                                  # or CapAuth only with CAPAUTH_PASSWORD_LOGIN: false);
                                  # empty = the brand's default login
  AUTHENTIK_INVALIDATION_FLOW: default-provider-invalidation-flow
  AUTHENTIK_SIGNING_KEY: "authentik Self-signed Certificate"
  PROVISIONER_IMAGE: ""          # default python:3.13.15-alpine pinned by digest
  CLOUDFLARED: false             # true: BASE_DOMAIN = DOMAIN (no cluster prefix)
  DEPLOY_COTURN: false           # true to bundle coturn in this stack (see "Bundled coturn")
  TURN_DOMAIN: ""                # default turn.<base>
  TURN_TLS: false                # 5349 TLS/DTLS with the Traefik certificate
  COTURN_RELAY_IP: ""            # node LAN address for relay-ip (external-ip stays the bare public IP)
  DASHBOARD_IMAGE: ""            # pin your own dashboard image; default: upstream netbirdio/dashboard (see "Dashboard image" above)
  TURN_URI: ""                   # default turn:turn.<base>:3478 (see "TURN / STUN")
  STUN_URIS: []                  # default [stun:turn.<base>:3478]
  TURN_TIME_BASED_CREDENTIALS: false   # default true with DEPLOY_COTURN
  MANAGEMENT_IMAGE: ""           # SIGNAL_IMAGE, RELAY_IMAGE, POSTGRES_IMAGE, POSTGRES_BACKUP_IMAGE likewise
  TRUSTED_PROXIES: []            # CIDRs management trusts X-Forwarded-For from; empty = cloud-public-<env> subnet (see "Reverse proxy trust")
  TURN_MAX_PORT: "65535"
  TURN_MIN_PORT: "49152"
  TURN_REALM: "skmesh."
  TURN_SERVER_NAME: "inventory_hostname"
  TZ: "UTC"

# optional - override this cluster's skmesh overlay network (default shown
# is this framework's reserved range; must stay unique per
# v1/tests/test_unique_subnets.py)
skmesh_prod_networks:
  - name: "skmesh-prod"
    subnet: "172.16.243.0/24"
  - name: "cloud-public-prod"
    subnet: "172.16.200.0/24"
# dev: skmesh_dev_networks, default skmesh-dev 172.16.244.0/24 + cloud-public-dev
```

## Deployment

```bash
ansible-playbook -i envs/prod/inventory.ini \
  framework/v1/ansible/optional/skmesh/deploy_skmesh-prod.yml \
  -e target_manager_group=swarm_managers \
  --vault-password-file ~/.vault_pass_env/.<instance>_prod_vault_pass
```

## HA estate links (two meshes, two bridges)

Join two separate skmesh estates through **two** WireGuard bridges on two gateway pairs,
behind one NetBird HA route per direction. Allowlist by host name, a 10 s self-heal on every
gateway, and an alert per link state change. Measured: a live bridge withdrawn under load lost
0 of 600 pings. Full pattern, failure matrix and failover drill:
[docs/ha-estate-links.md](docs/ha-estate-links.md). Code: `src/estate-link/`.

## Pending-approval alerts

When the NetBird account requires user approval (the account setting `extra_user_approval_required`, set in NetBird
itself, not by this role), a new SSO user lands as `pending_approval` until someone approves them at
`https://<skmesh-host>/team/users`. An instance can watch for that with a small scheduled job (Windmill, cron, anything)
that reads `GET /api/users` and posts newly pending users to a chat room. The framework does not ship such a job: the
room, its token and the people in it are the instance's own, so the script lives in the instance repo.

What the job needs:

- A read-only service user (role `auditor` is enough for `GET /api/users`) and its personal access token, sent as
  `Authorization: Token <pat>`. Keep the token in the instance vault and the job's secret store, never in the repo.
  If there is no owner session to create the token from the dashboard, NetBird's own code defines the format:
  PAT = `nbp_` + 30 char base62 secret + 6 char base62 crc32 of the secret, stored as `base64(sha256(plain))`, with an
  expiry. Management reads these from the store, so inserting a row needs no restart.
- The skmesh public URL as configuration, not a literal in the script.
- State, so it posts once per newly pending user (plus, if wanted, one reminder later) and forgets a user once they
  are approved, blocked or deleted, and a failure handler that posts at most once an hour.

## Upgrading Postgres to 18

Framework default (pinned `tag@sha256:digest`): `postgres:18.7-alpine` for the server, `postgres:18.7-bookworm` for the dump sidecar. Earlier releases ran Postgres 16.
**Postgres 18 cannot open a Postgres 16 data directory, and an upgrade is never automatic.**

What the framework does for you:

- **Fail-closed guard.** Before the stack deploy, `shared/tasks/postgres_major_guard.yml` reads
  `PG_VERSION` under `/var/data/runtime/skmesh-<env>/postgres` and stops the play when the data on disk is another major than the
  image to deploy. The running stack is left untouched. Fresh installs (no `PG_VERSION`) pass.
- **New data layout.** 18+ images keep the cluster in `/var/lib/postgresql/<major>/docker` and declare
  `VOLUME /var/lib/postgresql`. For an 18+ image the compose file therefore mounts the data
  directory at `/var/lib/postgresql` (a fresh install persists at `/var/data/runtime/skmesh-<env>/postgres/18/docker`). A
  pinned older image keeps the old mount target `/var/lib/postgresql/data`. Never mount
  `/var/lib/postgresql/data` under an 18 image: the real data would land on an anonymous volume.
  The guard is also what stops an 18 image from initialising an empty database beside old files.
- **Keep your current major.** Pin both images in the vault and redeploy; nothing else changes:

  ```yaml
  skmesh:
    POSTGRES_IMAGE: "postgres:16.15-alpine@sha256:<digest>"
    POSTGRES_BACKUP_IMAGE: "postgres:16.15@sha256:<digest>"   # the dump sidecar should match the server major
  ```

Upstream support: NetBird management uses a plain GORM/pgx Postgres store with no version-specific features; its docs do not name a supported Postgres major and its examples use 16, so this move is not vendor-tested. Run the restore, then watch the management logs for store errors before declaring done. Pin to the old major if anything misbehaves.

PG18 defaults worth knowing (no action needed): `initdb` enables data checksums by default (a
dump-and-restore creates a checksummed cluster, a small CPU cost); `io_method` defaults to `worker`
(asynchronous I/O through background workers, no `io_uring` unless you set it, and no memory limit
change is needed); `md5` password hashes still work but log a deprecation warning, re-set the
password to move to SCRAM. `PGTEMP` in the compose file is not a Postgres setting and is ignored.

### Runbook: dump and restore (16 to 18)

Plan for a short outage (the mesh control plane (NetBird management; peers keep their existing tunnels meanwhile) is down from step 2 to step 6). All commands run on the swarm
manager; `<env>` is your environment, `<stack>` is `skmesh-<env>`.

1. **Dump from the running 16.** Stop the writers first so the dump is consistent, then dump the
   whole cluster with the old server's own tools:

   ```bash
   docker service scale <stack>_management=0
   C=$(docker ps -q -f name=<stack>_postgres)
   docker exec "$C" pg_dumpall -U netbird > /var/data/skmesh-<env>/database-dump/pre-pg18.sql
   ls -l /var/data/skmesh-<env>/database-dump/pre-pg18.sql
   tail -n 2 /var/data/skmesh-<env>/database-dump/pre-pg18.sql   # must end "PostgreSQL database cluster dump complete"
   ```

   The file holds password hashes: keep it `0600` and delete it once the upgrade is verified.
2. **Stop the stack and move the old data aside** (this is your rollback copy, do not delete it yet):

   ```bash
   docker stack rm <stack>
   mv /var/data/runtime/skmesh-<env>/postgres /var/data/runtime/skmesh-<env>/postgres.pg16
   mkdir -p /var/data/runtime/skmesh-<env>/postgres && chown 999:999 /var/data/runtime/skmesh-<env>/postgres
   ```

3. **Pin nothing and deploy.** With the default image, run the usual deploy for `skmesh`. The guard
   sees an empty directory (fresh install) and passes; the 18 image initialises `/var/data/runtime/skmesh-<env>/postgres/18/docker`
   from the credentials in the stack's `postgres.env`/vault. Wait for the `postgres` service to report healthy.
4. **Stop the app again, drop the fresh database, restore.** Step 3 started NetBird management too, and it ran its
   migrations on the empty 18 cluster, so a restore on top collides with that schema (not only the
   bootstrap role). The backup sidecar would also dump the empty interim database if it fired now.
   Stop both, drop the fresh database, then restore the whole dump:

   ```bash
   docker service scale <stack>_management=0 <stack>_postgres-db-backup=0
   C=$(docker ps -q -f name=<stack>_postgres)
   docker exec "$C" psql -U netbird -d postgres \
     -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = 'netbird' AND pid <> pg_backend_pid()" \
     -c 'DROP DATABASE "netbird"'
   ```

   Then restore into the new cluster:

   ```bash
   C=$(docker ps -q -f name=<stack>_postgres)
   docker exec -i "$C" psql -U netbird -d postgres < /var/data/skmesh-<env>/database-dump/pre-pg18.sql 2> /tmp/restore.err
   grep -v "already exists" /tmp/restore.err | head    # anything else here needs a look
   ```

   An `already exists` error for the bootstrap role is expected: `initdb` created it. The dump
   re-creates the database itself, so an error about its tables means the drop above did not run.
5. **Verify:** `docker exec "$C" psql -U netbird -c "SHOW server_version" -c "SHOW data_checksums"`, then bring the
   writers back (`docker service scale <stack>_management=1 <stack>_postgres-db-backup=1`) and check the the mesh control plane (NetBird management; peers keep their existing tunnels meanwhile) health endpoint and a real login or request.
6. **Clean up** after a few days of good operation: remove `/var/data/runtime/skmesh-<env>/postgres.pg16` and the dump file.

**Rollback.** The old directory is untouched. `docker stack rm <stack>`, move `/var/data/runtime/skmesh-<env>/postgres` aside,
move `/var/data/runtime/skmesh-<env>/postgres.pg16` back to `/var/data/runtime/skmesh-<env>/postgres`, pin `skmesh.POSTGRES_IMAGE` and `skmesh.POSTGRES_BACKUP_IMAGE` to the 16 image
(see above), redeploy. Data written after the upgrade is not carried back; restore it from a dump if needed.

Order matters: if the deploy runs before step 2 the guard stops it with the message that names this
section. That is the intended behaviour, not a fault.

## Data directories

A deploy creates this role's data directories only when they are missing. It
never changes the owner, group or mode of an existing one, because the service
that writes it owns it after the first start. If a directory has the wrong
owner, fix it by hand once.
