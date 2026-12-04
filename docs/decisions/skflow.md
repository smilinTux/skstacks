# skflow: code-first workflow engine

| | |
|---|---|
| **Status** | `built` |
| **Pick** | Windmill `1.882.0` (AGPL-3.0 source; prebuilt CE images also carry proprietary code, free within CE limits) |
| **Runner-up** | Kestra |
| **Role** | [`v1/ansible/optional/skflow`](../../v1/ansible/optional/skflow/README.md) |
| **Last reviewed** | 2026-12-03 |

## What this slot is for

The cluster's shared engine for jobs written as code: Python, TypeScript
and Bash scripts composed into flows, with schedules, webhooks, retries, run
history and approval steps that pause a flow until a person resumes it.
Tenant stacks (document pipelines, agents, Nextcloud webhooks) call it over
the network, one workspace each. It replaces cron scripts scattered over
hosts and hand-rolled queue workers. Click-built app glue belongs to
[skorch](./skorch.md) (n8n).

## What we required

- **Code first, many languages**, each script a reviewable file, with a UI
  for runs, logs and approvals.
- **Human steps**: suspend and resume with a form or an approval link.
- **Workers that scale out** on Swarm, with tagged worker pools.
- **SSO** for people, while webhooks stay reachable.
- **License**: OSI open source preferred; open core called out.
- **Footprint**: Postgres plus the engine; no Kafka or Elasticsearch.
- **Upstream health**: active releases.

## Contenders

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| Windmill | AGPL-3.0 source; CE images include proprietary parts; EE features paid | Postgres, server, workers (1 per vCPU, 1 to 2 GB each) | OAuth/OIDC sign-in in CE for at most 10 users; SAML, SCIM and more SSO users are Enterprise | Scripts in 20+ languages become UIs and API endpoints, flows with approvals, fast workers, near-daily releases | CE caps (50 users, 10 SSO users, 3 workspaces, 30-day job retention); workspace error handlers, audit logs and Prometheus metrics are Enterprise; one-company upstream | **Pick** |
| Kestra | Apache-2.0 core; Enterprise edition paid | 1 JVM plus Postgres | Basic auth in OSS; OIDC, LDAP and RBAC are Enterprise | Declarative YAML flows, large plugin catalog, scripts in any language via containers, good UI | Heavier JVM; SSO and secrets managers paywalled; flows are YAML wrappers around scripts | Runner-up |
| Temporal | MIT | 4 server services (one process in Compose) plus Postgres | Web UI OIDC free | Durable execution, the strongest guarantees for long-running code | An SDK, not a script runner: no ad-hoc scripts, forms or approvals UI; more to operate | Considered |
| Apache Airflow | Apache-2.0 | scheduler, DAG processor, API server, metadata DB, plus workers | OAuth, OIDC and LDAP free (FAB auth manager) | Mature, huge provider catalog, foundation governed | Batch-DAG oriented, Python only, heavy for a small estate, no human-in-the-loop steps | Considered |
| Prefect | Apache-2.0 | server plus DB (Redis for HA) | Basic auth only self-hosted; SSO on paid Cloud | Pythonic, good observability of runs | Python only; SSO and RBAC only on the paid plan | Rejected: Python only |

## Why the pick

1. **Fits the jobs we run.** Multi-language scripts, flows with approval
   steps and webhooks, each script exposed as an API endpoint: the pattern
   our tenants use.
2. **Swarm fit.** Server and worker are the same image with a different
   mode; worker pools scale by replica count and tags; only Postgres holds
   state.
3. **Upstream health.** Releases almost daily, quick security fixes.
4. **SSO** through Authentik's OAuth works in CE for a small team.

Weaknesses we accept, plainly: the prebuilt CE image is not pure AGPL (it
includes proprietary code under Windmill's own terms, free to use within the
CE limits, not to resell or host as a service); CE allows SSO for only 10
users; and workspace error handlers are Enterprise, so every flow needs its
own failure step. The release cadence also means our pin falls behind fast
(`1.882.0` here, `1.896.0` upstream on 2026-12-02).

## When we would switch

To **Kestra** if Windmill's CE limits start to bind (more than 10 SSO users,
more than 3 workspaces), if its license tightens, or if the instance needs a
pure Apache-2.0 stack. To **Temporal** for a tenant that needs durable,
long-running workflows in application code (it would sit beside Windmill,
not replace it).

## Screenshots

![Windmill run history with sample script and flow runs](./img/skflow/runs.webp)

Our local test instance, `ghcr.io/windmill-labs/windmill:1.882.0` with
`postgres:17.12-alpine`, sample scripts and runs only, captured 2026-12-03.

![Windmill flow editor with two script steps and a suspend step](./img/skflow/flow.webp)

A sample flow in the same local test instance, captured 2026-12-03.

## Sources

- Windmill license (AGPL source, proprietary CE parts, Apache clients): https://github.com/windmill-labs/windmill/blob/main/LICENSE
- Windmill pricing and CE limits (users, SSO users, workspaces): https://www.windmill.dev/pricing
- Windmill self-hosting and sizing: https://www.windmill.dev/docs/advanced/self_host
- Windmill releases: https://github.com/windmill-labs/windmill/releases
- Kestra pricing (Enterprise features) and Docker Compose install: https://kestra.io/pricing and https://kestra.io/docs/installation/docker-compose
- Temporal self-hosting security and deployment: https://docs.temporal.io/self-hosted-guide/security and https://docs.temporal.io/self-hosted-guide/deployment
- Airflow authentication (FAB auth manager): https://airflow.apache.org/docs/apache-airflow-providers-fab/stable/auth-manager/webserver-authentication.html
- Airflow releases (3.4.0, 2026-11-06): https://github.com/apache/airflow/releases
- Prefect security settings and pricing: https://docs.prefect.io/v3/advanced/security-settings and https://www.prefect.io/pricing
