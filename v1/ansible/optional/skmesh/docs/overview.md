# skmesh overview

skmesh is the skstacks service for a self-hosted WireGuard mesh: NetBird management, signal, relay and dashboard, with Postgres, optional bundled coturn and Traefik in front. Each estate runs its own skmesh with its own management server, its own users and its own policies. Nothing about one estate's mesh depends on another's.

What the role gives you:

- **Your own control plane.** No third-party coordination service. Peers, keys, routes and policies live in your Postgres.
- **Two login modes.** NetBird's embedded IdP (`AUTH_MODE: standalone`, the default) or this cluster's Authentik SSO (`AUTH_MODE: authentik`).
- **TURN and relay** for peers behind strict NAT, bundled or external.
- **Graceful outages.** While a backend is down, Traefik answers 503, so NetBird clients keep retrying instead of giving up.
- **Pending-approval alerts.** New users waiting for approval can be announced to a chat room by a small job of your own; see the README section "Pending-approval alerts".

Patterns built on it:

- [HA estate links](ha-estate-links.md): two meshes joined by two self-healing WireGuard bridges behind one NetBird HA route. Failover was measured with zero lost pings, and the bridges never merge the meshes.

Deployment, variables and runbooks are in the role [README](../README.md).
