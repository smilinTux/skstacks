# skmem-pg: one Postgres for vectors, BM25 text search and a graph

| | |
|---|---|
| **Status** | `built` |
| **Pick** | PostgreSQL 17 (PostgreSQL License) with pgvector `0.8.7` (PostgreSQL License), ParadeDB pg_search `0.24.0` (AGPL-3.0) and Apache AGE `PG17/v1.7.0-rc0` (Apache-2.0), in one image |
| **Runner-up** | ParadeDB's own Postgres distribution (pg_search and pgvector, no AGE) |
| **Role** | [`v1/ansible/optional/skmem-pg`](../../v1/ansible/optional/skmem-pg/) (no README yet; see the [service catalog](../v1-service-catalog.md#skmem-pg)) |
| **Last reviewed** | 2026-12-03 |

## What this slot is for

The shared store behind agent memory (skmemory): semantic search over
embeddings, BM25 keyword search, and a knowledge graph per agent, all
derived from flat files and rebuildable from them. Agents and their tools
are the consumers. It replaces three separate services the estate used
before: a vector database ([skvector](./skvector.md), Qdrant), a graph
database ([skgraph](./skgraph.md), FalkorDB, now retired) and keyword search
done outside the database.

## What we required

- **Hybrid retrieval in one query**: vector similarity, BM25 and graph
  neighbours fused, with one transaction and one backup.
- **Rebuildable**: the flat files are the truth; the database is an index.
- **Standard tooling**: `pg_dump`, roles, replication and monitoring that
  operators already know.
- **Footprint**: one container per node.
- **License**: OSI open source; know what is gated.

## Contenders

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| Postgres 17 + pgvector + pg_search + AGE | PostgreSQL, PostgreSQL, AGPL-3.0, Apache-2.0 | 1 container | Postgres roles | One database, one backup, SQL joins across the three arms, openCypher through AGE | Custom image we build; three extension upgrade cycles; AGE is pinned to a release-candidate tag and its newest release (1.8.0) is PG18 only; pg_search HA and replicated BM25 indexes are ParadeDB Enterprise | **Pick** |
| ParadeDB distribution | AGPL-3.0 (pg_search), PostgreSQL License | 1 container | Postgres roles | Upstream-built image with pg_search and pgvector, maintained by the pg_search authors | No graph extension; we would still add AGE ourselves | Runner-up |
| Separate stores (Qdrant + a BM25 engine + a graph DB) | mixed | 3 or more services | per service | Best-of-breed engines, each tuned for its job | Three backups, three upgrade paths, fusion in application code, no cross-arm transaction: the setup this role replaced | Rejected: operational cost |
| Neo4j Community | GPL-3.0 | 1 JVM container | Enterprise only (LDAP, RBAC) | Graph plus vector and full-text indexes in one engine, mature Cypher | Clustering, online backup and RBAC are Enterprise; vector and BM25 are secondary features; JVM footprint | Considered |

## Why the pick

1. **One store, three arms.** Vector, BM25 and graph queries run in the same
   database, so fusion and filters are SQL, and one dump backs up everything.
2. **Rebuildable from flat files** with ordinary Postgres tooling, which is
   what makes a per-node, non-replicated index acceptable.
3. **Footprint.** One container replaces two services (Qdrant and FalkorDB).
4. **Licenses** are open source; the AGPL-3.0 of pg_search is fine for a
   self-hosted index.

Weaknesses we accept, plainly: we own the image build (it compiles AGE from
source on a pinned base digest); AGE is on a release-candidate tag for PG17;
pg_search moves fast (our `0.24.0` against upstream `0.27.1` on 2026-11-24)
and keeps HA features in its Enterprise edition; and each node's database
is not replicated, so a lost node means a rebuild from the flat files.

## When we would switch

To the **ParadeDB distribution** plus AGE if building our own image becomes
a burden, or if ParadeDB ships a graph extension. To **Postgres 18** when
AGE 1.8 and pg_search both ship stable PG18 builds (this needs a dump and
restore). Back to **separate stores** only if one arm outgrows what Postgres
can do on one node.

## Sources

- pgvector (license, tags): https://github.com/pgvector/pgvector
- ParadeDB pg_search (AGPL-3.0, releases): https://github.com/paradedb/paradedb and https://github.com/paradedb/paradedb/releases
- ParadeDB Enterprise (HA, replicated BM25 indexes): https://www.paradedb.com/docs/operate/deploy/enterprise
- Apache AGE releases (PG17/v1.7.0, PG18/v1.8.0): https://github.com/apache/age/releases
- Neo4j editions: https://neo4j.com/docs/operations-manual/current/introduction/
- Our image recipe: [`v1/ansible/optional/skmem-pg/image/Dockerfile`](../../v1/ansible/optional/skmem-pg/image/Dockerfile)
