# skvector: standalone vector database

| | |
|---|---|
| **Status** | `built` (maintained for existing consumers; no longer the vector store for agent memory) |
| **Pick** | Qdrant `v1.17.0` (Apache-2.0) |
| **Runner-up** | pgvector in Postgres (see [skmem-pg](./skmem-pg.md)) |
| **Role** | [`v1/ansible/optional/skvector`](../../v1/ansible/optional/skvector/README.md) |
| **Last reviewed** | 2026-12-03 |

## What this slot is for

A dedicated vector database for embedding search: collections of chunks
with payloads, filtered nearest-neighbour queries over HTTP and gRPC,
snapshots and aliases for nightly rebuilds. Today its consumers are
[skcorpus](./skcorpus.md) corpora and a private project that already keep
their collections here.

**It is no longer the vector store for agent memory.** That moved to
Postgres with pgvector, next to BM25 and the graph in one database: see
[skmem-pg](./skmem-pg.md). The role is maintained so existing consumers keep
working, but a new consumer should start on pgvector unless it needs what
only a dedicated engine gives.

## What we required

- **Filtered vector search** with payloads, at the scale of a few million
  vectors on one node.
- **Snapshots and aliases**, so a corpus can be rebuilt and swapped atomically.
- **Read-only API keys** for consumers that must never write.
- **Footprint**: one container, local disk.
- **License**: OSI open source, no open-core gating of what we use.

## Contenders

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| Qdrant | Apache-2.0 | 1 container (Rust), memory-mapped segments | API keys (read-only keys); web UI behind forward auth | Fast filtered search, quantisation, snapshots, aliases, random sampling, active releases | Another database to back up and upgrade; wants local disk (mmap and WAL suffer on NFS) | **Pick** |
| pgvector | PostgreSQL License | an extension in an existing Postgres | Postgres roles | No extra service; vectors join with relational data, BM25 and graph in one transaction | Tuning HNSW and filtered queries takes care at large scale; fewer vector-specific features (aliases, quantisation choices) | Runner-up (the agent-memory choice) |
| Weaviate | BSD-3-Clause, with enterprise-only code under `wl/` since v1.40.0 (2026-10-07) | 1 container, more RAM | OIDC | Hybrid search and modules built in | Became open core in 2026; heavier | Considered |
| Milvus | Apache-2.0 | standalone needs etcd and MinIO; 8 GB RAM minimum | RBAC, own users | Scales to billions, many index types | Far too heavy for a small estate | Rejected: footprint |
| Chroma | Apache-2.0 | 1 container | token auth | Simplest developer experience, embedded mode | Server mode less proven for multi-tenant service; no release since 1.5.9 (2026-05-05) as the company focuses on its cloud | Rejected: server maturity and pace |

## Why the pick

1. **Best fit for a dedicated engine.** Filtered search, snapshots, aliases
   and read-only keys are exactly what skcorpus relies on.
2. **Footprint.** One Rust container on one node's local disk.
3. **License.** Plain Apache-2.0 with no enterprise directory, unlike
   Weaviate since v1.40.
4. **Upstream health.** Frequent releases.

Why agent memory left it anyway: one Postgres holding vectors, BM25 text and
the graph removes two services, joins the three arms in one query, and is
rebuilt from flat files with ordinary Postgres tooling. For that workload
pgvector is good enough and the operational savings win.

## When we would switch

Move a consumer to **pgvector** (skmem-pg or its own Postgres) when it also
needs relational joins or full-text search, or when it is small enough that
a separate database is not worth running. Retire the role when the last
consumer has moved. Keep Qdrant for a consumer that needs its vector-specific
features at a scale pgvector struggles with.

Our pin is `v1.17.0`; upstream is at `v1.20.3` (2026-12-01). Renovate is
switched off for this role while it is in maintenance, so bumps are manual.

## Sources

- Qdrant repo, license and releases: https://github.com/qdrant/qdrant and https://github.com/qdrant/qdrant/releases
- Qdrant security (API keys, read-only keys): https://qdrant.tech/documentation/guides/security/
- pgvector (license, tags): https://github.com/pgvector/pgvector
- Weaviate license with the `wl/` enterprise directory: https://github.com/weaviate/weaviate/blob/main/LICENSE
- Milvus Docker prerequisites (8 GB minimum): https://milvus.io/docs/prerequisite-docker.md
- Chroma releases and PyPI: https://github.com/chroma-core/chroma/releases and https://pypi.org/project/chromadb/
