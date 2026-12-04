# skport: web UI for the Swarm cluster

| | |
|---|---|
| **Status** | `built` |
| **Pick** | Portainer CE `2.45.4` LTS (Zlib) |
| **Runner-up** | Komodo |
| **Role** | [`v1/ansible/optional/skport`](../../v1/ansible/optional/skport/README.md) |
| **Last reviewed** | 2026-12-03 |

## What this slot is for

A browser view of the cluster for operators: services, tasks, logs, nodes,
networks, secrets and configs, with the ability to restart or scale a service
without a shell on a manager. Ansible stays the way services are deployed;
this slot is for looking and for small interventions. It replaces running
`docker service ...` over SSH for every question.

## What we required

- **Swarm support**: services, stacks, nodes, configs and secrets, not only
  single-host Compose.
- **No raw Docker socket**: it must work through the socket-proxy that
  skfence or skfenceha already runs (`DOCKER_HOST`), with no agent on every node.
- **SSO**: OIDC with Authentik, or forward auth in front.
- **License**: open source; any paid tier called out.
- **Footprint**: one container on a manager.
- **Upstream health**: an LTS line with security fixes.

## Contenders

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| Portainer CE | Zlib (CE); Business Edition is commercial | 1 container, BoltDB file | OAuth (custom provider) works in CE; automatic team membership from claims is Business only | Most complete Swarm UI, LTS line (2.45.4, 2026-11-18), works over a socket-proxy without its agent | Open core: RBAC roles beyond admin and user, registry management, GitOps auto-updates and more are Business Edition; first-run admin setup must happen within 5 minutes of start | **Pick** |
| Komodo | GPL-3.0 | Core + periphery agents + MongoDB-compatible DB (FerretDB on Postgres works) | Free OIDC, GitHub, Google | Fully open, Swarm support since v2.0 (2026-03): nodes, services, stacks, configs, secrets; builds, deploys and alerts | Swarm support is new; wants an agent (periphery) on hosts; overlaps with what Ansible already does here | Runner-up |
| Swarmpit | EPL-1.0 | App + CouchDB + InfluxDB + agent per node | None native | Swarm-only by design, clean service views | 1.10 (2026-04) was the first release in six years; needs a global agent | Rejected: upstream cadence |
| Dockge | MIT | 1 container | None | Simple Compose stack editor | Compose only, no Swarm support | Rejected: no Swarm |
| Yacht | MIT | 1 container | None | Simple templates UI | Dormant; README says it has not been updated in a while | Rejected: abandoned |

## Why the pick

1. **Swarm coverage**: Portainer CE shows and manages everything Swarm has
   (services, tasks, logs, nodes, configs, secrets) better than any open
   alternative today.
2. **No socket on the UI container**: it talks to the Docker API through the
   existing socket-proxy, auto-detected at deploy time, with no Portainer
   agent on every node.
3. **Footprint**: one container and a small data directory.
4. **Upstream health**: an LTS release line with regular security releases.

Weaknesses we accept: Portainer is open core, and the Business Edition holds
fine-grained RBAC, OAuth group-to-team sync, registry management and GitOps
updates (a free Business licence covers three nodes). In CE, SSO users all
land with the same default role. Anyone with Portainer admin can do anything
the socket-proxy allows, so keep the proxy's write permissions narrow and
the UI behind SSO.

## When we would switch

- To **Komodo** if Portainer moves more CE features into Business, or its
  CE licence changes, once Komodo's Swarm support has a few releases of
  track record. Komodo is also the pick for an estate that wants its builds
  and deploys driven from the same UI.
- Revisit Swarmpit only if its release cadence recovers.

## Sources

- Portainer: https://github.com/portainer/portainer, releases
  https://github.com/portainer/portainer/releases, release notes
  https://docs.portainer.io/release-notes, roles (BE)
  https://docs.portainer.io/admin/user/roles, features
  https://www.portainer.io/features, free Business licence
  https://www.portainer.io/take-3
- Authentik with Portainer (CE OAuth, BE-only group sync):
  https://integrations.goauthentik.io/hypervisors-orchestrators/portainer/
- Komodo: https://github.com/moghtech/komodo, v2.0.0
  https://github.com/moghtech/komodo/releases/tag/v2.0.0, docs https://komo.do/docs/intro
- Swarmpit: https://github.com/swarmpit/swarmpit/releases
- Dockge: https://github.com/louislam/dockge
- Yacht: https://github.com/SelfhostedPro/Yacht
