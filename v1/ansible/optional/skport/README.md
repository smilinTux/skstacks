# SKPort (Portainer)

Portainer CE, a web UI for managing this Docker Swarm cluster.

## Overview

SKPort deploys Portainer Community Edition as a single-replica service
constrained to a manager node. It never mounts `/var/run/docker.sock`
directly: it reaches the Swarm API over `DOCKER_HOST` through whichever
socket-proxy service is already running (`skfence-<env>_socket-proxy` on a
single-node cluster, `skfenceha-<env>_socket-proxy` on an HA cluster). The
deploy playbook auto-detects which one is present at deploy time and has no
hard dependency on either name existing in advance; it falls back to
`skfence` if neither is found yet, matching that stack's default name.

There is no Portainer Agent service. Portainer's own recommended
distributed-agent model is unnecessary here because socket-proxy already
gives it cluster-wide visibility without an agent on every node.

## Prerequisites

- `skfence` or `skfenceha` deployed (provides `cloud-socket-proxy-<env>` and
  the `socket-proxy` service).
- `cloud-public-<env>` network present (created by the Traefik stack).

## Security

- **No Docker socket bind mount.** Docker access is via the socket-proxy
  pattern only (see Overview).
- **No baked admin password.** `skport.env.j2` deliberately sets no
  `ADMIN_PASSWORD`; a literal default would mean every instance that forgets
  to override it shares the same credential. Instead this fails closed onto
  Portainer's own first-run setup: the first browser to reach the UI within
  5 minutes of the container starting is prompted to create the admin
  account interactively. If nobody visits in time, Portainer requires a
  container restart to retry initial setup rather than silently exposing an
  open instance.
- TLS is terminated at Traefik (`tls.certresolver=main`); Portainer itself
  serves plain HTTP on 9000 internally.

## Deployment

```bash
ansible-playbook -i envs/prod/inventory.ini \
  framework/v1/ansible/optional/skport/deploy_skport-prod.yml \
  -e target_manager_group=swarm_managers \
  --vault-password-file ~/.vault_pass_env/.<instance>_prod_vault_pass
```

Swap `prod` for `staging` or `dev` (and the matching playbook/vault
password/inventory) for the other environments.

## Configuration (vault)

```yaml
skport:
  CLUSTERNAME: "skstack01"
  DOMAIN: "example.com"
  portainer_version: "2.45.4"   # exact Portainer CE LTS release (may carry @sha256:...); never a moving tag
  TZ: "America/New_York"
  TRAEFIK_MIDDLEWARES: ""       # optional, router middleware chain (default default-no-crowdsec@file)
```

`portainer_version` defaults to `2.45.4@sha256:18616fff...` (Portainer CE, the tag pinned to its multi-arch index digest; bump deliberately), the
tag, so a fresh deploy never pulls a moving `:latest` image.

## Networks

| Network | Purpose |
|---|---|
| `cloud-public-<env>` | Traefik ingress (framework-shared subnet) |
| `cloud-socket-proxy-<env>` | Access to skfence/skfenceha's socket-proxy (framework-shared subnet) |
| `skport-<env>` | Service-local overlay, allocated from the reserved `172.16.250.0/24`-`172.16.254.0/24` band |

## Verification

```bash
docker service ls | grep skport
docker service logs skport-<env>_portainer --tail 50
curl -I https://skport.<cluster>.<domain>
```

## API router (raw status codes for machine traffic)

The router chain usually ends in `error-pages@file`, which replaces any backend 4xx/5xx with an HTML page and
replays the original method there, so API clients never see the app's own status or JSON error. `skport[-env]-api` carries the
machine paths (`/api/`) through the same chain with each error-pages-bearing chain swapped for its
no-error-pages form; anything else in the chain (CrowdSec, SSO, custom middlewares) is kept. Vault key
`API_MIDDLEWARES` replaces the derived chain whole. `default-no-error-pages@file` carries CrowdSec (when the edge has
`CROWDSEC_ENABLED`) but not `default@file`'s optional IP allowlist: set `API_MIDDLEWARES` if the main chain relies on it. See "API routers" in
`docs/v1-service-catalog.md`.
