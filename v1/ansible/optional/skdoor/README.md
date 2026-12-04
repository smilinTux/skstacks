# skdoor

The Cloudflare side of an estate's door. In `MODE: tunnel` it creates (or adopts by
token) a remotely managed Cloudflare Tunnel, puts its ingress list, writes the DNS
records and runs the `cloudflared` connector as a Swarm service on its own overlay
network. In `MODE: dns` it only writes DNS records (A/AAAA to the public address or
the tailnet address), for estates that are reached directly or over a tailnet.

Opt-in and new: nothing in the framework runs it unless its playbook runs. It has no
web UI and no Traefik router of its own.

Full operating procedure: [SOP.md](./SOP.md). Design contract:
`docs/starter-estate/DESIGN.md` section 4.2 and decisions D1 to D4.

## Quickstart

```bash
# 1. A Cloudflare API token with the scopes below, in the vault (never on a command line).
# 2. The hosts the estate serves, each with a visibility (see "Hosts and visibility").
# 3. Deploy:
ansible-playbook -i <inventory> v1/ansible/optional/skdoor/deploy_skdoor-prod.yml
# 4. Wire the edge to trust the door (see "Wiring the edge"), then redeploy skfence and sksec.
# Tear down (connector, then only what skdoor created):
ansible-playbook -i <inventory> v1/ansible/optional/skdoor/deploy_skdoor-prod.yml -e skdoor_state=absent
```

## Start here

1. [Token scopes](#cloudflare-token-scopes): one token for the tunnel and DNS.
2. [Vault keys](#vault-keys): `HOSTS` is the one list that drives ingress and DNS.
3. [Wiring the edge](#wiring-the-edge): without it every visitor looks like the connector.
4. [Free plan limits](#cloudflare-free-plan-limits): 100 MB bodies, 100 s timeout.

## How it works

```mermaid
flowchart LR
  V[visitor] -->|HTTPS| CF[Cloudflare edge]
  CF -->|tunnel| C[cloudflared<br/>skdoor-env_cloudflared]
  C -->|cloud-door-env overlay<br/>https, SNI = hostname| T[Traefik<br/>skfence-env_traefik:443]
  T --> A[apps, sso gate]
  P[tailnet peer] -->|DNS-only A/AAAA<br/>to the tailnet address| T
```

1. `cf_api.py apply` (standard library only, run on the deploy manager) looks up the
   zone, verifies the token, finds or creates the tunnel named `TUNNEL_NAME`, fetches
   the connector token into a root-only file, puts the ingress list when it differs and
   writes the DNS records. Everything it created is listed in the record file.
2. The connector stack `skdoor-<env>` runs `cloudflared tunnel run --token-file
   /run/secrets/tunnel_token`: the token is a Swarm secret, never an argument and never
   in the service environment (both are visible in `docker service inspect`).
3. The connector reaches Traefik over `cloud-door-<env>`, which only it and Traefik
   join. Traefik sees every tunnel request coming from an address in that subnet, which
   is what the edge trusts and what a private router never matches.

## Cloudflare token scopes

`CLOUDFLARE_API_TOKEN` is a custom API token (My Profile, API Tokens, Create Token),
limited to one account and one zone:

| Permission | Why | Needed in |
|---|---|---|
| Account / Cloudflare Tunnel / Edit | create the tunnel, read its connector token, put its ingress, delete it on teardown | `tunnel` |
| Zone / DNS / Edit | create, update and delete the estate's DNS records | both modes |
| Zone / Zone / Read | find the zone id and its account id | both modes |

An account-owned token works too (it is verified under the account). The token is used
only by `cf_api.py`, through the environment variable `CF_API_TOKEN` of a `no_log` task.

**The ACME token is a different token.** skfence's certificate resolver needs its own
token with Zone / DNS / Edit on the one zone and nothing else (skfence
`CLOUDFLARE_DNS_API_TOKEN`). Never give skfence this one: skfence's socket proxy can read
service specs, so whatever token skfence holds is readable by anything that reaches it,
and this one can create and delete tunnels.

## Vault keys

Vault `optional/group_vars/<env>/skdoor-<env>_vault.yml`, map `skdoor:`. An estate that
does not run this playbook is unaffected.

| Key | Type | Default | Meaning |
|---|---|---|---|
| `MODE` | `tunnel`, `dns` | `tunnel` | `tunnel`: tunnel, ingress, DNS and the connector. `dns`: DNS records only, no stack. |
| `TUNNEL_SOURCE` | `api`, `token` | `api` | `api`: skdoor creates the tunnel and fetches its connector token on every deploy (never stored in the vault). `token`: you created the tunnel in the dashboard and paste its token. |
| `CLOUDFLARE_API_TOKEN` | secret | required | See [Cloudflare token scopes](#cloudflare-token-scopes). |
| `TUNNEL_TOKEN` | secret | required with `token` | The dashboard's connector token. skdoor reads the tunnel id (and account) from it. |
| `TUNNEL_NAME` | string | `skdoor-<CLUSTERNAME or cluster_name>-<env>` | The idempotency key of the tunnel (`api`). |
| `ZONE` | string | `DOMAIN` (or the inventory `domain`) | The Cloudflare zone; every host must be inside it. |
| `ACCOUNT_ID` | string | `""` | Empty: taken from the zone (or from `TUNNEL_TOKEN`). |
| `HOSTS` | list of `{name, visibility}` | `[]` | Every name the estate serves and its effective visibility: `public`, `sso`, `private`, `private-sso`. |
| `ORIGIN_SERVICE` | string | `https://skfence-<env>_traefik:443` | Where the connector sends tunnel traffic (Traefik by Swarm DNS). |
| `PRIVATE_ADDRESS_V4` / `PRIVATE_ADDRESS_V6` | string | `""` | Target of the `private` and `private-sso` records (the node's tailnet addresses). Required when a private host exists. |
| `PUBLIC_ADDRESS_V4` / `PUBLIC_ADDRESS_V6` | string | `""` | Target of `public` and `sso` records in `dns` mode. |
| `DNS_PROXIED` | bool | `false` | `dns` mode: proxy `public` and `sso` records through Cloudflare. |
| `ADOPT_DNS` | bool | `false` | Allow taking over records skdoor did not create (see [DNS ownership](#dns-records-and-ownership)). |
| `CLOUDFLARED_IMAGE` | string | `cloudflare/cloudflared:2026.11.2@sha256:55c7e3e8...` | Pinned multi-arch image (amd64, arm64). Must be a tag that is not `latest`, or a digest. |
| `REPLICAS` | int | `1` | Connector replicas. |
| `PLACEMENT_CONSTRAINTS` | list | `["node.role == manager"]` | Where the connector runs. |
| `STATE` | `present`, `absent` | `present` | `absent` tears down. `-e skdoor_state=absent` does the same for one run. |
| `CLUSTERNAME`, `DOMAIN` | string | inventory | Only used for the defaults above. |

Network override (flat, per env, like every role): `skdoor_<env>_networks`. The defaults
are `cloud-door-prod` `172.16.196.0/24`, `cloud-door-staging` `172.16.197.0/24`,
`cloud-door-dev` `172.16.198.0/24` (`v1/ansible/shared/networks`).

Minimal tunnel vault:

```yaml
skdoor:
  CLOUDFLARE_API_TOKEN: "<token>"
  HOSTS:
    - {name: app.example.com, visibility: public}
    - {name: sso.example.com, visibility: sso}
    - {name: notes.example.com, visibility: private}
  PRIVATE_ADDRESS_V4: "198.51.100.10"
```

## Hosts and visibility

| Visibility | Tunnel ingress | DNS in `tunnel` mode | DNS in `dns` mode |
|---|---|---|---|
| `public`, `sso` | listed, in `HOSTS` order | `CNAME <tunnel id>.cfargotunnel.com`, proxied | `A`/`AAAA` to `PUBLIC_ADDRESS_*` (`DNS_PROXIED`) |
| `private`, `private-sso` | **never listed** | `A`/`AAAA` to `PRIVATE_ADDRESS_*`, DNS only | same |

The ingress is one rule per `public` or `sso` host, each to `ORIGIN_SERVICE` with
`originServerName` set to the hostname (so Traefik's certificate for that name verifies),
then a catch-all `http_status:404`. A private name is never in it, so Cloudflare has no
route for it even if someone points a record at the tunnel. Names use one label under
the zone on the free plan (`app.example.com`, not `app.cluster.example.com`): the free
certificate only covers `*.example.com` (DESIGN D1).

## DNS records and ownership

skdoor writes only records it created or adopted. The record file
`/var/data/config/skdoor-<env>/cloudflare-record.json` (root, 0600, no secrets) lists the
zone, the tunnel (with `created_by_kit`) and every DNS record id skdoor owns. Every record
it writes carries the comment `managed by skdoor <TUNNEL_NAME>`.

- A name that already has a record skdoor did not create (same type, or a CNAME next to
  an A/AAAA) stops the run with an error, before anything is changed. Remove it, or set
  `ADOPT_DNS: true` to take it over: skdoor then updates a record of the type it wants in
  place, deletes the A/CNAME records that conflict with it at that name, and lists the
  taken-over record in the record file with `adopted: true`.
- `ADOPT_DNS` never makes room for a CNAME below the zone apex: a tunnel CNAME at
  `app.example.com` cannot sit next to any other record there (A, AAAA, TXT, MX, ...), so
  skdoor refuses and changes nothing until you remove those records by hand. It only
  takes over an existing CNAME at such a name.
- At the zone apex (a tunnel host equal to `ZONE`, which Cloudflare flattens),
  `ADOPT_DNS: true` **replaces the apex A and AAAA records** with the tunnel CNAME. MX,
  TXT and the other apex records stay.
- A host removed from `HOSTS`, or one whose visibility changed, has its old records
  deleted (only the ones in the record file).
- A tunnel named `TUNNEL_NAME` that is not in the record file is refused: skdoor did not
  create it. Delete it, pick another name, or use `TUNNEL_SOURCE: token` with its token.

## Teardown

`-e skdoor_state=absent` (or `STATE: absent`) removes the connector stack and its token
secrets, then `cf_api.py teardown` deletes the record file's DNS records and, only when
the record says `created_by_kit: true`, the tunnel's connections and the tunnel. A tunnel
from a pasted token stays; if skdoor wrote its ingress, the ingress is reset to the single
`http_status:404` rule. Adopted records (`adopted: true`) are deleted like created ones:
they point at this estate's door, and their old content is not kept, so restore it by hand
if the name must keep serving. A record skdoor neither created nor adopted is never
deleted by teardown; the only foreign records skdoor ever deletes are the conflicting A,
AAAA or CNAME records an `ADOPT_DNS` apply replaced (above). The `cloud-door-<env>`
network stays (Traefik is attached to it).

## Pasted token without Tunnel Edit

With `TUNNEL_SOURCE: token` and an API token that lacks Account / Cloudflare Tunnel /
Edit, skdoor cannot set the ingress. The run still succeeds, writes DNS, and prints the
hostnames to enter by hand in the dashboard (Networks, Tunnels, the tunnel, Public
hostnames): each to `https://skfence-<env>_traefik:443` with Origin Server Name set to the
hostname, then nothing else (remove any hostname not in the printed list). `status`
reports the ingress as not verified.

With a pasted token and Tunnel Edit, skdoor replaces the tunnel's whole ingress list and
warns first, naming the hostnames it removes: do not share the tunnel with anything else.

## Wiring the edge

A tunnel visitor reaches Traefik from the connector's address on `cloud-door-<env>`.
Until the edge trusts that subnet, Traefik drops Cloudflare's `X-Forwarded-For`, every
visitor looks like the connector, and CrowdSec can ban nobody. On a starter estate
`sk-estate` writes these; on a hand-built estate set them yourself (prod shown; use the
staging or dev subnet for those envs):

```yaml
skfence:
  TRUSTED_PROXIES: ["172.16.196.0/24"]          # the door subnet, nothing wider
  EXTRA_NETWORKS: [{name: cloud-door-prod, subnet: "172.16.196.0/24"}]
  DROP_FORWARDED_HEADERS: [X-Forwarded-Host, X-Forwarded-Uri, X-Forwarded-Method,
                           X-Forwarded-Prefix, X-Forwarded-Port, X-Forwarded-Server, X-Real-Ip]
sksec:
  BOUNCER_TRUSTED_PROXIES: ["172.16.200.0/24", "172.16.242.0/24", "172.16.196.0/24"]  # cloud-public, sksec, door
  ALLOWLIST_CIDRS: ["127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"]  # plus your tailnet's ranges
```

Add the tailnet's IPv4 and IPv6 prefixes to `ALLOWLIST_CIDRS` too (the CGNAT range and
the IPv6 prefix your tailnet uses; see the sktailnet README), so a tailnet peer is never
banned.

`EXTRA_NETWORKS` and `DROP_FORWARDED_HEADERS` are skfence knobs from the starter estate's
edge card; `TRUSTED_PROXIES` already exists. `TRUSTED_PROXIES` is static Traefik config:
redeploy skfence after setting it. Background: sksec README "Behind a tunnel or CDN".

## Cloudflare free plan limits

- A proxied request body is capped at **100 MB**. Bigger uploads fail at Cloudflare.
- Cloudflare waits **100 seconds** for the origin's response, then answers 524.
- Large uploads and long requests belong on a `private` name (tailnet) or a `direct` server.
- **`X-Forwarded-For` behind the tunnel:** Cloudflare appends the visitor to whatever the
  visitor sent, so the leftmost entries are visitor-controlled. Traefik's access log,
  CrowdSec and the bouncer read the rightmost entry the trusted proxy added; an app that
  reads the leftmost entry can be fooled.
- Cloudflare terminates TLS for tunnel traffic and sees it in clear. The trust boundary
  for the client address is Cloudflare.

## Troubleshooting

- `cf_api.py` exit 2: a usage error (spec or token missing); exit 1: an API error or a
  refusal, with the reason in `errors`. Its JSON is printed by the play; it never holds a
  token.
- Read only, any time, on the manager:
  `CF_API_TOKEN=... python3 /var/data/skdoor-<env>/cf_api.py status --spec
  /var/data/config/skdoor-<env>/cloudflare-spec.json --record
  /var/data/config/skdoor-<env>/cloudflare-record.json` (export the token from a file or
  your password manager, never type it into the command).
- Connector `0/1`: `docker service ps --no-trunc skdoor-<env>_cloudflared`, then its logs.

## Related projects / See also

- [SOP.md](./SOP.md): full procedure, architecture, tests, runbooks.
- `v1/ansible/core/skfence` (the edge) and `v1/ansible/core/sksec` README "Behind a tunnel or CDN".
- `v1/ansible/shared/networks`: the overlay subnet registry.
- Cloudflare docs: Tunnel API, `cloudflared` run parameters.
