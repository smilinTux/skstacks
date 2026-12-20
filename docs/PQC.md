# Post-quantum TLS in SKStacks

**Maturity tier for the TLS leg SKStacks terminates: T4 (transport) for key exchange,
T0 (classical) for certificates.** Tiers are defined in the sk-standards
[CRYPTOGRAPHY_STANDARD](https://github.com/smilinTux/sk-standards/blob/main/standards/CRYPTOGRAPHY_STANDARD.md).
This page says what SKStacks protects out of the box, how to configure and verify it, and
which legs are still classical.

## What you get out of the box

Every HTTPS connection that skfence or skfenceha (Traefik) terminates negotiates its TLS 1.3
key exchange as **X25519MLKEM768**: classical X25519 combined with ML-KEM-768
(FIPS 203). It is a hybrid, so the session key stays secret as long as either half holds.
That is the defence against "harvest now, decrypt later": traffic recorded today cannot be
decrypted later by a quantum computer that breaks X25519.

Clients that cannot do ML-KEM (OpenSSL older than 3.5, older browsers and HTTP libraries)
still connect, over classical X25519 or P-256. Current Chrome, Edge, Firefox and Safari,
Go 1.24+, and OpenSSL 3.5+ clients get the hybrid.

| Surface | Key exchange | Authentication | Status |
|---|---|---|---|
| Client to Traefik (skfence, skfenceha) | X25519MLKEM768 (FIPS 203 hybrid), classical fallback | ECDSA or RSA certificate (ACME) | hybrid-pq key exchange, classical signatures |
| CDN edge to Traefik (for example Cloudflare, origin leg) | hybrid when the CDN offers it to origins | CDN origin certificate | depends on the CDN; verify it (below) |
| Traefik to containers on the swarm overlay | plain HTTP inside the overlay | none | see "Still classical" |

## Configuration

The TLS options file (`dynamic/tls.yml`, from `src/config/<role>/dynamic-tls.yml.j2`) writes
`curvePreferences` into every TLS option (`default`, `modern`, `intermediate`, and skfenceha's
`old`). The default list is:

```yaml
curvePreferences: [X25519MLKEM768, X25519, CurveP256, CurveP384, CurveP521]
```

Go already offers X25519MLKEM768 by default, so writing the list does not change today's
handshakes. It makes the post-quantum group a reviewed setting, so a later toolchain or
config change cannot drop it without a diff and a failing test
(`v1/tests/test_tls_curve_preferences.py`).

Instance knobs (`skfence.*` and `skfenceha.*` alike):

| Variable | Default | Effect |
|---|---|---|
| `TLS_CURVE_PREFERENCES` | the list above | Replaces the list in every TLS option. `[]` writes no list, leaving Traefik's (Go's) own default. |

Add the NIST-curve hybrids if clients need them (some FIPS-mode stacks offer only these):

```yaml
skfence:
  TLS_CURVE_PREFERENCES: [X25519MLKEM768, SecP256r1MLKEM768, SecP384r1MLKEM1024, X25519, CurveP256, CurveP384]
```

**Traefik version:** every name must be one the running Traefik knows, or Traefik rejects the
whole TLS option. `X25519MLKEM768` needs Traefik v3.5 or newer; `SecP256r1MLKEM768` and
`SecP384r1MLKEM1024` need v3.7.10 or newer. The framework pins v3.7.23. An instance that
overrides `TRAEFIK_IMAGE` with an older Traefik must set `TLS_CURVE_PREFERENCES: []`.

## Verify it (the self-report)

`scripts/pqc-tls-check.sh` makes a real handshake and prints the group the server chose. It
exits 1 if any endpoint is not hybrid, so it works as a gate after a deploy:

```console
$ scripts/pqc-tls-check.sh www.example.org api.example.org:8443
www.example.org:443  X25519MLKEM768  hybrid-pq
api.example.org:8443  X25519MLKEM768  hybrid-pq
```

It needs OpenSSL 3.5 or newer; set `$OPENSSL` to another binary or a container wrapper if the
system one is older. Behind a CDN, the public name shows the CDN edge. To check the origin leg,
run it from a host the origin accepts, with `origin-address:443=www.example.org`.

```mermaid
flowchart LR
  B["Browser / client"] -->|"TLS 1.3, X25519MLKEM768<br/>(hybrid, FIPS 203)"| E["CDN edge (optional)"]
  E -->|"origin leg: hybrid if the CDN offers it<br/>verify with pqc-tls-check"| T["Traefik<br/>skfence / skfenceha"]
  B -.->|"direct, no CDN"| T
  T -->|"plain HTTP on the swarm overlay"| S["service containers"]
  N["Nodes, admin, backups"] ---|"mesh VPN (WireGuard): classical<br/>unless a PQ pre-shared key is added"| T
```

## Internal links (opt-in)

Links between services matter only where they can leave a host (a multi-node swarm schedules
unpinned services anywhere, and the overlay then carries the traffic between nodes). Two of them
have opt-in TLS; the per-link assessment is in the
[skpods README](../v1/ansible/optional/skpods/README.md#internal-links-and-tls).

| Link | Knob | Key exchange when on |
|---|---|---|
| Nextcloud, cron and dumps to Postgres | `skpods.DB_TLS` | X25519MLKEM768 on a Postgres 18+ image (`ssl_groups`); classical P-256 on Postgres 17 and older, which accept a single curve |
| Nextcloud to Garage S3 | `skstor.S3_TLS` with `skpods.S3_NETWORK`, `skpods.S3_TLS_CA_CERT` | X25519MLKEM768 (pinned Caddy sidecar, Go runtime); see the [skstor README](../v1/ansible/optional/skstor/README.md#s3-over-tls-skstors3_tls) |

The client end needs OpenSSL 3.5+ as well (the upstream `nextcloud:*-apache` image has it).
Redis, ClamAV and Traefik to Nextcloud stay plain inside the overlay; pin them to one node with
`DATA_NODE` instead. Verify a Postgres leg with
`openssl s_client -starttls postgres -connect postgres:5432 -groups X25519MLKEM768`.

## Still classical (scope every claim to the surfaces above)

- **Certificates and TLS signatures.** WebPKI has no post-quantum certificates yet; ACME
  issues ECDSA or RSA. That is a future-forgery risk, not a harvest-now-decrypt-later one.
- **The swarm overlay.** Traffic from Traefik to containers is plain HTTP inside the overlay.
  Overlay encryption, where enabled, is IPsec keyed by Docker's classical control plane.
- **Mesh VPNs.** WireGuard (Tailscale, NetBird) uses Curve25519. It gains post-quantum
  protection only through a pre-shared key from a PQ key exchange (NetBird: Rosenpass today,
  an X25519 + ML-KEM-1024 exchange announced but not released as of 2026-12).
- **Application tokens.** OIDC and JWT signatures (RS256, ES256) are classical.
- **Data at rest** uses AES-256 and needs no change for quantum resistance.

## Postgres majors and the hybrid key exchange

A database link can offer X25519MLKEM768 only from **Postgres 18**, whose `ssl_groups` takes a
list of groups. Postgres 17 and older accept exactly one classical curve (`ssl_ecdh_curve`) and
reject `ssl_groups` as an unknown parameter. The client end needs a TLS stack that offers the
hybrid too (OpenSSL 3.5+, Go 1.24+, or a JDK whose JSSE lists it), and so does the server: the
server image must link OpenSSL 3.5+ (alpine 3.22+ or Debian 13 "trixie"; Debian 12 "bookworm"
images ship OpenSSL 3.0, which has no ML-KEM). Moving a server to 18 is a prerequisite, not an
encrypted link by itself: a link is TLS only where its role has a TLS knob.

Every Postgres server the framework runs, with the client stack checked against the pinned image
(2026-12):

| Role | Default server image | Server TLS library | Data mount | Major guard | DB TLS knob | Client TLS stack | Status |
|---|---|---|---|---|---|---|---|
| skpods | `postgres:18.7-alpine` | OpenSSL 3.5.9 | follows the image major | yes, before any file is rendered | `skpods.DB_TLS` | Nextcloud (Debian, OpenSSL 3.5); `pgdump` alpine, OpenSSL 3.5.9 | on 18 (moved from 17.7, [runbook](../v1/ansible/optional/skpods/README.md#upgrading-postgres-to-18)) |
| skgit | `postgres:18.6` (Debian 13) | OpenSSL 3.5.7 | follows the image major | yes | none | Forgejo 17.0.4, Go 1.26.12 `crypto/tls` | on 18 |
| skmesh | `postgres:18.7-alpine` | OpenSSL 3.5.9 | follows the image major | yes | none (`sslmode=disable`) | NetBird management 0.83.2, Go 1.26.10 | on 18 |
| sksso | `postgres:18.6` (Debian 13) | OpenSSL 3.5.7 | follows the image major | yes | none | Authentik (psycopg and libpq; the image is instance-pinned, not checked) | on 18 |
| skorch | `pgvector/pgvector:pg18` (Debian 12) | **OpenSSL 3.0.22: cannot offer the hybrid** | follows the image major | yes | none | n8n 2.50.16, Node 26.15, OpenSSL 3.5.10 | on 18; the hybrid needs the `-trixie` variant (same major, but a glibc change, so reindex) |
| skflow | `postgres:18.7-alpine` | OpenSSL 3.5.9 | follows the image major | yes, before any file is rendered | none (`sslmode=disable`) | Windmill 1.882.0 links OpenSSL 3.5.7 (also ships rustls; which one its Postgres driver uses is not checked) | on 18 (moved from 17.12, [runbook](../v1/ansible/optional/skflow/README.md#upgrading-postgres-to-18)) |
| skbom | `postgres:18.7-alpine` | OpenSSL 3.5.9 | follows the image major | yes, before any file is rendered | none | Dependency-Track 4.14.7, Temurin JRE 25.0.5: JSSE offers X25519MLKEM768 first (handshake against a hybrid-only Postgres checked) | on 18 (moved from 17.12, [runbook](../v1/ansible/optional/skbom/README.md#upgrading-postgres-to-18)) |
| skai | `pgvector/pgvector:0.8.7-pg18-trixie` (Debian 13) | OpenSSL 3.5.7 | follows the image major (`PGDATA` left to the image on 18) | yes, before any file is rendered | none | Open WebUI v0.13.4 (psycopg and libpq, not checked) | on 18 (moved from `0.8.7-pg17-bookworm`, [runbook](../v1/ansible/optional/skai/README.md#upgrading-postgres-to-18)) |
| skgallery | `ghcr.io/immich-app/postgres:14-vectorchord0.4.3-pgvectors0.2.0` | not checked | fixed `/var/lib/postgresql/data` | no | none | Immich v3.4.2, Node 24.22, OpenSSL 3.5.9 | 14, held: Immich publishes 18 images, but its release compose pins this 14 image (pgvecto.rs); it moves only with Immich |
| skmem-pg | `smilintux/skmem-pg:pg17-bm25-age` (own build on pgvector bookworm) | OpenSSL 3.0.22 | fixed `/var/lib/postgresql/data` | no | none (loopback) | skmemory | 17, held: no 18 build of pg_search and Apache AGE in our image yet |
| v2 sksso (swarm) | `postgres:18-alpine` | OpenSSL 3.5 (alpine) | `PGDATA` pinned to the old path | n/a | none | Authentik | on 18 |
| v2 skdata (stub) | `postgres:17-alpine` | n/a | named volume | n/a | none | n/a | 17, stands in for skmem-pg |
| v2 sksso (k8s) | the Authentik Helm chart's bundled PostgreSQL | chart-managed | chart-managed | n/a | none | Authentik | chart-managed, not pinned here |

"Follows the image major": an 18+ image mounts the data directory at `/var/lib/postgresql`
(PGDATA `/var/lib/postgresql/18/docker`), an older pinned image at `/var/lib/postgresql/data`.
The major guard (`v1/ansible/shared/tasks/postgres_major_guard.yml`) reads `PG_VERSION` and stops
the deploy when the data on disk is another major, so an existing instance that does nothing keeps
running its old major. Majors move only by each role's dump-and-restore runbook. The official 18
images also refuse to start beside an older data directory
([docker-library/postgres#1259](https://github.com/docker-library/postgres/pull/1259)); the guard
stops the play earlier, before `docker stack deploy` replaces a healthy old task with one that
cannot start.

Verified locally for skpods (2026-12-06): a `postgres:17.7-alpine` cluster dumped, restored into
`postgres:18.7-alpine` by the runbook (row counts and sums equal), then served TLS 1.3 with
`ssl_groups=X25519MLKEM768:X25519:prime256v1`; `openssl s_client -groups X25519MLKEM768` (OpenSSL
3.5.10) reported `Negotiated TLS1.3 group: X25519MLKEM768`, `psql` with `sslmode=verify-full`
connected to a server offering only that group, and a P-256-only client was refused. This covers
the key exchange only; the certificates and signatures stay classical.

## Claims

Allowed, scoped to this surface: "SKStacks negotiates post-quantum hybrid TLS key exchange
(X25519 + ML-KEM-768, FIPS 203) on every HTTPS endpoint it terminates, verified per endpoint
with `pqc-tls-check`." Not allowed: "quantum-proof", "quantum-safe", "end-to-end
quantum-resistant" (the legs above are classical), or any claim about certificates or
signatures. The rules are the sk-standards honest-claim rules.

## See also

- [skfence README](../v1/ansible/core/skfence/README.md) and [skfenceha README](../v1/ansible/core/skfenceha/README.md)
- sk-standards: [CRYPTOGRAPHY_STANDARD](https://github.com/smilinTux/sk-standards/blob/main/standards/CRYPTOGRAPHY_STANDARD.md),
  [CRYPTO_AGILITY_STANDARD](https://github.com/smilinTux/sk-standards/blob/main/standards/CRYPTO_AGILITY_STANDARD.md),
  [UNIFIED_INGRESS_STANDARD](https://github.com/smilinTux/sk-standards/blob/main/standards/UNIFIED_INGRESS_STANDARD.md)
- sksecurity [QUANTUM_RESISTANCE](https://github.com/smilinTux/sksecurity/blob/main/docs/QUANTUM_RESISTANCE.md): the estate crypto inventory
