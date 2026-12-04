# skcorpus: read-only corpus search tool server

| | |
|---|---|
| **Status** | `built` |
| **Pick** | In-house: one-file FastAPI tool server in the role (AGPL-3.0, the framework's license) |
| **Runner-up** | Open WebUI's built-in knowledge base |
| **Role** | [`v1/ansible/optional/skcorpus`](../../v1/ansible/optional/skcorpus/README.md) |
| **Last reviewed** | 2026-12-03 |

## What this slot is for

Lets the [skai](./skai.md) answer engine search our own corpora: text
chunks in Qdrant collections ([skvector](./skvector.md)) or pgvector tables,
and optionally an entity graph, through OpenAPI tools a model can call and
cite (`corpus_search`, `corpus_get`, `graph_entity`, `graph_neighbors`).
Each corpus gets its own tool server, so access grants in skai decide who
may search what. Consumers are models acting for people. Corpora are built
by separate pipelines; skcorpus only reads.

## What we required

- **Read-only by construction**: an allowlist of read calls, read-only keys,
  constant Cypher with parameters only.
- **Per-corpus isolation** that maps to per-group access in skai.
- **Search existing collections**, built elsewhere, without re-ingesting.
- **Coherence checks**: detect a collection whose vectors came from a
  different model than the one embedding queries.
- **Footprint**: tiny; no new database.

## Contenders

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| skcorpus (in-house) | AGPL-3.0 | 1 container, one Python file, digest-pinned base image | bearer token per server | Exactly the tools a model needs, read-only enforced in code, per-corpus prefixes, coherence metrics | Ours to maintain; only Qdrant, pgvector and FalkorDB backends | **Pick** |
| Open WebUI knowledge base | Open WebUI License | built into skai | skai's OIDC | No extra service; upload and search in the UI | Ingests its own copies into its own store; cannot serve large corpora built by external pipelines, or a graph | Runner-up |
| RAGFlow | Apache-2.0 | several services (Elasticsearch or Infinity, MySQL, MinIO, Redis) | own accounts and OAuth | Full ingestion and deep document parsing, 1.0 in 2026-11 | A whole second RAG platform with its own stores; we only need search over what exists | Rejected: footprint and overlap |
| LlamaIndex or Haystack (as a library in our server) | MIT, Apache-2.0 | a dependency | n/a | Rich retrievers and connectors | Large dependency trees for four endpoints; harder to prove read-only | Considered |
| R2R | MIT | app plus Postgres | own users | RAG server with an API | Last release v3.6.5 (2025-06-06), stalled | Rejected: stalled upstream |

## Why we built it

1. **Read-only is a security property, not a setting.** A short file whose
   every outbound call is checked against an allowlist is easy to audit; a
   framework with write paths is not.
2. **The corpora already exist.** Pipelines build and swap collections with
   aliases; frameworks want to own ingestion.
3. **Per-corpus tool servers** map one to one onto skai's access grants.
4. **Footprint.** One small container and no new store.

Weakness we accept: every new backend or tool is code we write and test.
With [skgraph](./skgraph.md) retired, the graph tools need an instance's own
FalkorDB; without one they are simply absent.

## When we would switch

To **Open WebUI's knowledge base** for small corpora that people upload by
hand. Reconsider a framework (LlamaIndex or Haystack) if the tool set grows
past search and neighbours into multi-step retrieval we would otherwise
rewrite.

## Sources

- RAGFlow releases (v1.0.0, 2026-11-06): https://github.com/infiniflow/ragflow/releases
- LlamaIndex: https://github.com/run-llama/llama_index
- Haystack: https://github.com/deepset-ai/haystack
- R2R (last release v3.6.5): https://github.com/SciPhi-AI/R2R/releases
- Open WebUI knowledge and RAG: https://docs.openwebui.com/features/
- Our server: [`v1/ansible/optional/skcorpus/app/skcorpus.py`](../../v1/ansible/optional/skcorpus/app/skcorpus.py)
