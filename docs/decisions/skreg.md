# skreg: private container registry for the cluster

| | |
|---|---|
| **Status** | `built` |
| **Pick** | CNCF Distribution (Registry) `3.1.2` (Apache-2.0) |
| **Runner-up** | Zot |
| **Role** | [`v1/ansible/optional/skreg`](../../v1/ansible/optional/skreg/README.md) |
| **Last reviewed** | 2026-12-03 |

## What this slot is for

Hold images the estate builds itself (app workers, patched images) that
should not go to a public registry, and serve them to every Swarm node. The
consumers are the Docker daemons on the nodes and the operator's build box;
no person browses it. It replaces pushing private images to Docker Hub or
GHCR.

## What we required

- **Swarm fit**: reachable on every node without TLS or `daemon.json`
  changes. The role publishes it through the ingress mesh on port 5000, so
  each node pulls from `127.0.0.1:5000`, which Docker allows as insecure by
  default.
- **Footprint**: one small container; blobs on shared storage.
- **License** and **upstream health**: open source, maintained.
- **Standards**: OCI distribution spec, garbage collection.

## Contenders

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| Distribution (`registry:3`) | Apache-2.0 | 1 container, tens of MB RAM | None (htpasswd or token auth only) | The reference implementation, CNCF Sandbox, minimal, v3 line since 2025-04, active (3.1.3 on 2026-12-03) | No UI, RBAC or retention policies; garbage collection is a manual command run while nothing pushes; no auth in our setup | **Pick** |
| Zot | Apache-2.0 | 1 binary | Free OpenID (GitHub, GitLab), LDAP, htpasswd | OCI-native, built-in GC and retention policies, optional UI and search, CNCF Sandbox | Smaller user base; its extensions add config surface | Runner-up |
| Harbor | Apache-2.0 | About 10 containers, Postgres, Redis; 4 GB RAM minimum, 8 GB recommended | Free OIDC and LDAP | Projects, RBAC, vulnerability scanning, replication, signing; CNCF Graduated | Heavy for a cluster-local cache of a few images | Considered: the choice when people or teams push |
| Forgejo packages (skgit) | GPL-3.0-or-later | Built into skgit | Forgejo's own (OIDC) | No new service; images live next to their repos; per-owner cleanup rules | Ties every node's pulls to the forge's uptime; needs auth and TLS on the pull path; no container-specific GC documented | Considered |

## Why the pick

1. **Simplest pull path**: published on the ingress mesh and pulled over
   loopback by every node, with no certificates or daemon changes.
2. **Footprint**: one tiny container, global mode by default, blobs on the
   shared `/var/data` storage so every replica serves the same content.
3. **Reference implementation**: Distribution defines the behaviour every
   other registry copies; nothing to learn beyond `config.yml`.
4. **License**: Apache-2.0 under the CNCF.

Weaknesses we accept: no authentication at all in this layout, so port 5000
must never be forwarded or tunnelled publicly (pushes from outside go over
an SSH tunnel); no retention, so tags pile up until an operator deletes them
and runs `registry garbage-collect`; no vulnerability scanning (that lives in
[`skbom`](./skbom.md)). Our pin `3.1.2` trails `3.1.3` (2026-12-03).

Doc drift found during this review: the role README still lists
`REGISTRY_VERSION` with default `2.8.3`, and the service catalog row says
`registry:2` floating, while the compose template defaults to
`registry:3.1.2` pinned by digest.

## When we would switch

- To **Zot** when tag retention or GC without a maintenance window becomes
  a chore, or when pushes come from more than one trusted build box and need
  per-user auth.
- To **Harbor** when several teams push images and need projects, RBAC,
  scanning and replication.
- To **Forgejo packages** for images that are release artifacts of a repo
  and should be pulled by people, not only by nodes.

## Sources

- Distribution: https://github.com/distribution/distribution, releases
  https://github.com/distribution/distribution/releases, CNCF
  https://www.cncf.io/projects/distribution/
- Zot: https://github.com/project-zot/zot (v2.1.23, 2026-11-02), examples
  https://github.com/project-zot/zot/tree/main/examples, CNCF
  https://www.cncf.io/projects/zot/
- Harbor: https://github.com/goharbor/harbor/releases (v2.16.0, 2026-11-10),
  prerequisites https://goharbor.io/docs/main/install-config/installation-prereqs/
- Forgejo container registry: https://forgejo.org/docs/latest/user/packages/container/
