# skdoor: Standard Operating Procedures

Operates the Cloudflare side of an estate's door: a remotely managed Cloudflare Tunnel,
its ingress list, the estate's DNS records, and the `cloudflared` connector stack.
Called by: the operator (the deploy playbook), and on a starter estate by `sk-estate up`
(the `door` step). Companion: [README.md](./README.md) (what it is, token scopes, knobs,
edge wiring, free plan limits). Placeholders: `<env>`, `<inventory>`, `<host>`.

## 1. Overview

**Purpose.** Let visitors reach an estate's public and sso services through Cloudflare
without opening a port, and give private names a DNS record that points at the tailnet,
from one list (`HOSTS`) and one scoped API token.

**Scope, what it owns.** The tunnel named `TUNNEL_NAME` when it created it, the tunnel's
ingress configuration, the DNS records listed in its record file, the `skdoor-<env>`
stack (service `cloudflared`), its `skdoor-<env>-tunnel-token-*` Swarm secrets and the
`cloud-door-<env>` overlay network.

**What it explicitly does NOT do.**

- It does not configure the edge. skfence `TRUSTED_PROXIES`, `EXTRA_NETWORKS`,
  `DROP_FORWARDED_HEADERS` and sksec `BOUNCER_TRUSTED_PROXIES` are set in their own
  vaults (README "Wiring the edge").
- It does not touch a tunnel or DNS record it did not create, unless `ADOPT_DNS: true`
  (records only; a foreign tunnel is never adopted, only used by token).
- It does not issue certificates. skfence's ACME uses its own DNS-only token.
- It does not store the connector token in the vault in `api` mode: it is fetched on
  every deploy.

## 2. Architecture

```mermaid
flowchart TD
  subgraph manager[deploy manager]
    P[deploy_skdoor-env.yml] --> S[cloudflare-spec.json<br/>no secrets]
    P -->|CF_API_TOKEN env, no_log| C[cf_api.py apply]
    C --> R[cloudflare-record.json<br/>what skdoor created]
    C --> K[secrets/tunnel_token 0600]
    K --> SS[Swarm secret<br/>skdoor-env-tunnel-token-sha12]
  end
  C -->|HTTPS| API[Cloudflare API v4]
  SS --> CD[skdoor-env_cloudflared<br/>--token-file]
  CD -->|outbound| EDGE[Cloudflare edge]
  CD -->|cloud-door-env| T[skfence-env_traefik:443]
```

- **Ingress.** One rule per `public` or `sso` host, origin `ORIGIN_SERVICE` with
  `originServerName` = the hostname, then `http_status:404`. Private hosts are never
  listed (DESIGN D2, layer 2).
- **Source address.** Only cloudflared and Traefik join `cloud-door-<env>` (prod
  `172.16.196.0/24`, staging `.197`, dev `.198`), so Traefik sees tunnel traffic from that
  subnet, which is what the edge trusts (DESIGN D3).
- **Idempotency.** Tunnel by `(account, TUNNEL_NAME)`, ingress replaced only when the
  normalized list differs, DNS by `(zone, name, type)` and the record file.

## 3. Build

Nothing to build: the image is the pinned upstream `cloudflare/cloudflared` (multi-arch
index digest in `CLOUDFLARED_IMAGE`'s default), and `cf_api.py` is standard-library
Python copied to `/var/data/skdoor-<env>/cf_api.py` on each deploy.

## 4. Test

```bash
python -m pytest -q v1/tests/test_skdoor_cf_api.py    # cf_api against a loopback fake API
python -m pytest -q v1/tests/test_skdoor_render.py    # stack, deploy script, playbook (real Ansible)
python v1/tests/render/render_playbooks.py --service skdoor   # render gate, every env, base and set
python v1/scripts/networks_registry.py --check        # cloud-door-* registered
```

The fake API (`test_skdoor_cf_api.py`) serves answers built from
`v1/tests/fixtures/skdoor/` and logs every call: idempotency is proved by a second apply
making no write call, ownership by refusals and by teardown leaving foreign records.

## 5. Release / Deploy

1. Vault: `CLOUDFLARE_API_TOKEN`, `HOSTS`, and the private address when a private host
   exists (README "Vault keys").
2. Dry run (read only), on the manager after a first deploy has installed the client:
   `cf_api.py plan --spec ... --record ...` with `CF_API_TOKEN` exported from a file.
3. Deploy: `ansible-playbook -i <inventory> v1/ansible/optional/skdoor/deploy_skdoor-<env>.yml`.
4. Wire the edge (README) and redeploy skfence (static config) and sksec.
5. Verify: `docker service ls --filter name=skdoor-<env>_cloudflared` shows `1/1`;
   `cf_api.py status` shows the tunnel `healthy`, `ingress_matches: true` and every DNS
   row `ok`; a request to a public host returns the app; a private host does not resolve
   to Cloudflare.

Rollback: the connector keeps no state; redeploy the previous framework tag. The record
file is kept across rollbacks.

## 6. Configuration / Usage

All knobs: README "Vault keys". Common changes:

- **Add a host:** append it to `HOSTS`, redeploy. The ingress is replaced and a record
  created.
- **Make a host private:** change its visibility, redeploy. Its CNAME is deleted and an
  A/AAAA to the tailnet address created; the ingress loses it.
- **Rotate the connector token (`api`):** rotate it in the dashboard (or delete and let
  skdoor recreate the tunnel), redeploy. The new token gets a new secret name and the
  service rolls start-first; the old secret is removed once unused.
- **Switch to a pasted token:** `TUNNEL_SOURCE: token`, `TUNNEL_TOKEN: <token>`. A tunnel
  skdoor created before stays in the record until teardown in `api` mode, or is deleted
  in the dashboard.

## 7. API / Reference

`cf_api.py {plan,apply,teardown,status} --spec FILE --record FILE [--token-out FILE]`.
Token in `CF_API_TOKEN`; `CF_API_BASE` (only `https://api.cloudflare.com/...` or a loopback
address) is for tests. Redirects are never followed (they would carry the token), and a
read that answers 429 or 5xx is retried once after a short wait. Output
`{"changed", "actions", "tunnel_id", "errors", "warnings"}` (+ `status`). Exit 0 ok, 1 API
error or refusal, 2 usage. Cloudflare calls: DESIGN 4.2 table.

Record file `/var/data/config/skdoor-<env>/cloudflare-record.json` (0600):
`{"version": 1, "account_id", "zone_id", "zone", "tunnel": {"id", "name",
"created_by_kit", "ingress_written"}, "dns_records": [{"id", "name", "type", "content", "adopted"}], "updated_at"}` (`ingress_written` and `adopted` only when true).

## 8. Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `a tunnel named ... exists but is not in the record file` | A tunnel of that name exists that skdoor did not create (or the record file was lost). | Delete it in the dashboard, set another `TUNNEL_NAME`, or use `TUNNEL_SOURCE: token`. |
| `... already has records skdoor did not create` | A record at that name predates skdoor. | Remove it, or `ADOPT_DNS: true`. |
| `a CNAME cannot sit next to other records below the zone apex` | A public or sso host has other records (A, TXT, MX, ...) at its name. | Remove them by hand; `ADOPT_DNS` does not. Nothing was changed. |
| `HTTP 403` on `cfd_tunnel` | The token lacks Account / Cloudflare Tunnel / Edit. | Fix the token scopes (README). |
| `expected exactly one active zone` | `ZONE` wrong, or the token cannot read it. | Check `ZONE` and Zone / Zone / Read. |
| connector `0/1`, logs show token errors | Secret not readable or wrong token. | `docker service ps --no-trunc skdoor-<env>_cloudflared`; redeploy to refetch the token. |
| every visitor has the same address in the access log | Edge not wired. | README "Wiring the edge". |
| 413 or 524 at Cloudflare | Free plan limits (100 MB, 100 s). | Use a private name or a direct server for that service. |

## 9. Maturity-tier + Version reference

New in the starter estate work (Unreleased). Tested by unit and render tests; the live
checks (connector up against a real tunnel, origin wiring, `ClientAddr` in the door
subnet) run in the starter estate lab pass before the role is called production ready.
Image: `cloudflare/cloudflared:2026.11.2` by digest.
