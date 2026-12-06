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
`SecP384r1MLKEM1024` need v3.7.10 or newer. The framework pins v3.7.19. An instance that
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
