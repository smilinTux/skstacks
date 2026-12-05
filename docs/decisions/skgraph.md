# skgraph: standalone graph database (retired)

| | |
|---|---|
| **Status** | `retired` |
| **Pick** | FalkorDB `v4.18.8` (SSPL-1.0 at the time; dual SSPL-1.0 or AGPL-3.0-only since 2026-11-22) |
| **Runner-up** | Apache AGE (now its replacement, inside [skmem-pg](./skmem-pg.md)) |
| **Role** | removed (was `v1/ansible/optional/skgraph`) |
| **Last reviewed** | 2026-12-03 |

## What this slot was for

A graph database for agent memory and corpus knowledge graphs: entities and
relations queried with Cypher (who is connected to whom, what a document
mentions). Consumers were skmemory's graph arm and the graph tools of
[skcorpus](./skcorpus.md). It was the first service published in this
framework.

## Why it was retired

1. **Agent memory moved to one Postgres.** skmemory now keeps vectors, BM25
   text and its per-agent graph (`<agent>_knowledge`) in
   [skmem-pg](./skmem-pg.md), with the graph in Apache AGE. A separate graph
   server became one more service to back up and upgrade for no consumer
   that needed it.
2. **License.** FalkorDB was SSPL-1.0 only from 2022-11-15, which is not an
   OSI license. It became dual SSPL or AGPL-3.0 on 2026-11-22, after the
   decision was made.
3. **Upstream rewrite.** FalkorDB moved its main line to a new Rust engine
   (v6.0.0, 2026-09-29); our pin sat on the v4 line, so staying meant a major
   migration for a service with no remaining core consumer.
4. **Fit.** Redis protocol only, no web UI, and data on shared storage by
   default.

Renovate stopped tracking the image on 2026-11-13; the role itself is
removed in the same series of changes as this record.

**What replaced it:** Apache AGE inside skmem-pg for agent memory. skcorpus
keeps its optional graph tools, pointed at a FalkorDB the instance runs
itself (bring your own); without one, its graph tools are simply absent.

## What we required (originally)

- **Cypher**, so graph queries stay portable.
- **Footprint**: one container.
- **Read-only query mode** for tool servers.
- **Upstream health** and a usable license.

## Contenders (as originally compared, facts refreshed)

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| FalkorDB | SSPL-1.0, then dual SSPL or AGPL-3.0 (2026-11-22) | 1 container, in-memory with RDB and AOF | Redis ACL password | Fast sparse-matrix engine, openCypher, `GRAPH.RO_QUERY` read-only mode | Not OSI licensed while we ran it; Redis protocol only; engine rewrite in 2026 | **Pick** (now retired) |
| Apache AGE | Apache-2.0 | an extension in Postgres | Postgres roles | openCypher in Postgres, joins with relational and vector data, ordinary backups | Slower on deep traversals; extension releases lag Postgres majors | Runner-up (the replacement) |
| Neo4j Community | GPL-3.0 | 1 JVM container | Enterprise only | The reference graph database, best tooling | Clustering, online backup, RBAC and LDAP are Enterprise; heavier | Considered |
| Memgraph | BSL 1.1 (Community) plus an enterprise license | 1 container, in-memory | Enterprise only (LDAP, SAML, OIDC) | Fast in-memory Cypher, good Lab UI | Source-available, not OSI; SSO and HA paywalled | Rejected: license |
| NebulaGraph | Apache-2.0 | metad, storaged and graphd services | own users | Scales out to huge graphs | Last release v3.8.0 on 2024-05-17; nGQL rather than Cypher; heavy | Rejected: stalled upstream, footprint |

## When we would bring it back

If a consumer needs graph traversals that AGE cannot serve fast enough, the
choice would be reopened between FalkorDB (now AGPL-3.0 available) and
Neo4j Community. Nothing on the estate needs that today.

## Sources

- FalkorDB license files and history (AGPL option from 2026-11-22): https://github.com/FalkorDB/FalkorDB
- FalkorDB releases (v6.0.0 2026-09-29, v6.2.1, v4.22.6): https://github.com/FalkorDB/FalkorDB/releases
- Apache AGE releases: https://github.com/apache/age/releases
- Neo4j editions: https://neo4j.com/docs/operations-manual/current/introduction/
- Memgraph license and enterprise features: https://github.com/memgraph/memgraph/blob/master/LICENSE and https://memgraph.com/docs/database-management/enabling-memgraph-enterprise
- NebulaGraph releases: https://github.com/vesoft-inc/nebula/releases
