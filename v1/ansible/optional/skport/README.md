# SKPort (Portainer)

Portainer CE, a web UI for managing this Docker Swarm cluster.

## Overview

SKPort deploys Portainer Community Edition as a single-replica service
constrained to a manager node. It never mounts `/var/run/docker.sock`
directly: it reaches the Swarm API (endpoint passed with `-H`) through the
`socket-proxy` service in its own stack (`skport-<env>_socket-proxy`). That
proxy has the access Portainer needs to manage the cluster, sits on a private
internal overlay network (`skport-<env>_docker-api`) that only Portainer and
the proxy join, and is separate from skfence/skfenceha's proxy, which is
read-only and serves Traefik only. skport therefore has no dependency on
which edge stack is deployed.

There is no Portainer Agent service. Portainer's own recommended
distributed-agent model is unnecessary here because socket-proxy already
gives it cluster-wide visibility without an agent on every node.

## Prerequisites

- `cloud-public-<env>` network present (created by the Traefik stack).

## Security

- **No Docker socket bind mount.** Docker access is via the stack's own
  socket-proxy only (see Overview).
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
  CLUSTERNAME: "cluster1"
  DOMAIN: "example.com"
  portainer_version: "2.45.6"   # exact Portainer CE LTS release (may carry @sha256:...); never a moving tag
  TZ: "America/New_York"
  TRAEFIK_MIDDLEWARES: ""       # optional, router middleware chain (default default-no-crowdsec@file)
```

`portainer_version` defaults to `2.45.6@sha256:5f54937b...` (Portainer CE, the tag pinned to its multi-arch index digest; bump deliberately), the
tag, so a fresh deploy never pulls a moving `:latest` image.

## Upgrading an existing install

Portainer keeps its environment URL in its own database and uses `-H` only when
no environment exists yet. An install that registered the old shared proxy
(`tcp://tasks.<skfence|skfenceha>-<env>_socket-proxy:2375`) must be pointed at the
new one after the skport redeploy: in Portainer, Environments, set the local
environment URL to `tcp://socket-proxy:2375`. Installs that already use
`tcp://socket-proxy:2375` keep working, and fresh installs get it from `-H`.

## Networks

| Network | Purpose |
|---|---|
| `cloud-public-<env>` | Traefik ingress (framework-shared subnet) |
| `skport-<env>_docker-api` | Private internal network between Portainer and its socket-proxy, created by the stack deploy (pinned subnet, override with `skport.DOCKER_API_SUBNET`) |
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

## Data directories

A deploy creates this role's data directories only when they are missing. It
never changes the owner, group or mode of an existing one, because the service
that writes it owns it after the first start. If a directory has the wrong
owner, fix it by hand once.
