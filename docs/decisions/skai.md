# skai: AI chat and answer engine

| | |
|---|---|
| **Status** | `built` |
| **Pick** | Open WebUI `v0.13.4` (Open WebUI License: BSD-3-Clause plus a branding clause, not OSI) |
| **Runner-up** | LibreChat |
| **Role** | [`v1/ansible/optional/skai`](../../v1/ansible/optional/skai/README.md) |
| **Last reviewed** | 2026-12-03 |

## What this slot is for

The estate's chat front end for any model behind an OpenAI-compatible
gateway: everyday chat, answers that search the web through
[skpeek](./skpeek.md) and cite sources, uploads and a knowledge base, and
tool calls into our own corpora through [skcorpus](./skcorpus.md). People
(operators, family, staff) use it in the browser and as a PWA. It replaces
ChatGPT, Claude.ai and Perplexity subscriptions for day-to-day use, with
models chosen by the gateway, not by the UI.

## What we required

- **Native OIDC** with group-to-role mapping, so Authentik decides who is an
  admin and who may use which corpus.
- **Retrieval built in**: embeddings through an OpenAI-compatible endpoint
  ([skembed](./skembed.md)), pgvector storage, hybrid search and reranking.
- **Web search through SearXNG**, and **OpenAPI tool servers** with per-group
  access grants.
- **Configurable by environment only**, so a redeploy is reproducible.
- **License**: OSI open source preferred; source-available called out.
- **Swarm fit**: app plus Postgres; no local model runtime required.

## Contenders

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| Open WebUI | Open WebUI License (BSD-3 plus branding clause since v0.6.6, 2025) | app plus Postgres (pgvector) | OIDC (one provider), OAuth, LDAP, trusted header, SCIM: all free | Most complete feature set: RAG with hybrid search and reranking, SearXNG and 30 other search backends, OpenAPI tool servers, role mapping from OIDC groups, very active | Not OSI: branding may not be removed above 50 users in 30 days without a paid license; settings sprawl; fast-moving releases | **Pick** |
| LibreChat | MIT | app plus MongoDB, Meilisearch, RAG API (pgvector) | OIDC, SAML, LDAP, social logins, passkeys: all free | MIT, strong multi-provider chat, agents and MCP, enterprise-grade auth | More services to run (MongoDB, Meilisearch); RAG is a separate service and less configurable | Runner-up |
| AnythingLLM | MIT | 1 container (embedded vector store) | no native OIDC, SAML or LDAP; a one-time token passthrough only | Simple workspaces over documents, desktop app | No real SSO; weaker as a shared multi-user service | Rejected: no SSO |
| LobeHub (LobeChat) | LobeHub Community License (Apache-2.0 plus restrictions on derivatives) | app plus Postgres, S3 for files | OIDC providers via Better Auth, including Authentik | Polished UI, plugin market, knowledge base | Custom license: distributing a modified version needs a commercial license; more services | Considered |

## Why the pick

1. **Feature fit.** Open WebUI does every job this slot has (gateway chat,
   cited web search through SearXNG, hybrid RAG on pgvector, per-corpus tool
   servers with group grants) in one app.
2. **SSO.** Native OIDC with role and group mapping from Authentik, free.
3. **Environment-only configuration.** The role sets
   `ENABLE_PERSISTENT_CONFIG=false`, so every setting comes from the vault on
   every start.
4. **Footprint.** One app container and one Postgres.

Be clear about the license: since v0.6.6 (2025) Open WebUI is under its own
license. It is BSD-3 plus a clause that forbids removing or replacing the
"Open WebUI" branding, unless the deployment has 50 or fewer end users in any
rolling 30 days, or you have written permission or an enterprise license.
The framework does not rebrand it, so an estate is fine; an MSP that wants to
white-label it for a large client is not.

## When we would switch

To **LibreChat** if Open WebUI's license tightens further (for example a
lower user threshold or paywalled features), if an instance must be
white-labelled for many users, or if SAML becomes a requirement. Revisit if
Open WebUI's release pace keeps breaking the env names the role sets.

Our pin is `v0.13.4`; upstream released `v0.13.5` on 2026-11-25.

## Sources

- Open WebUI license and history (MIT, BSD-3, Open WebUI License): https://github.com/open-webui/open-webui/blob/main/LICENSE and https://docs.openwebui.com/license
- Open WebUI SSO: https://docs.openwebui.com/features/authentication-access/auth/sso
- Open WebUI releases: https://github.com/open-webui/open-webui/releases
- LibreChat (MIT, moved to the LibreChat-AI organisation) and its auth docs: https://github.com/LibreChat-AI/LibreChat and https://www.librechat.ai/docs/configuration/authentication
- AnythingLLM (MIT) and configuration (Simple SSO passthrough): https://github.com/Mintplex-Labs/anything-llm and https://docs.anythingllm.com/configuration
- LobeHub license and auth: https://github.com/lobehub/lobehub/blob/main/LICENSE and https://lobehub.com/docs/self-hosting/auth
