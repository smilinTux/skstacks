# skorch: low-code workflow automation

| | |
|---|---|
| **Status** | `built` |
| **Pick** | n8n `2.49.5` (Sustainable Use License 1.0, not OSI; enterprise files under the n8n Enterprise License) |
| **Runner-up** | Activepieces |
| **Role** | [`v1/ansible/optional/skorch`](../../v1/ansible/optional/skorch/README.md) |
| **Last reviewed** | 2026-12-03 |

## What this slot is for

Glue between apps without writing a service: "when a form is submitted,
add a row and post to chat", webhooks in, API calls out, schedules, and
LLM steps with tools. Operators and power users build flows in a visual
editor. It replaces Zapier, Make and IFTTT. Code-first jobs with run
history, approvals and many workers belong to [skflow](./skflow.md)
(Windmill) instead.

## What we required

- **Integrations**: hundreds of ready nodes plus a generic HTTP node and
  code steps, so most flows need no custom code.
- **Visual editor** that non-developers can read and change.
- **AI steps**: agent and LLM nodes against an OpenAI-compatible gateway.
- **License**: OSI open source preferred; source-available accepted only
  for internal use, and stated plainly.
- **SSO**: native OIDC preferred; forward auth acceptable if webhooks stay
  public (the role keeps `/webhook`, `/api` and `/rest` on an API router).
- **Swarm fit**: Postgres-backed, a few containers.
- **Upstream health**: active, large community.

## Contenders

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| n8n | Sustainable Use License (source-available); `.ee.` files under an enterprise license | app plus Postgres (SQLite possible); our role adds Redis and a dump sidecar | SAML and LDAP on paid Business, OIDC on paid Enterprise; none in the free edition | Largest node library, strong AI agent nodes, code steps in JS and Python, very active (213k stars) | Not open source: internal business or personal use only, no reselling or hosting for others; SSO, log streaming and Git sync are paid | **Pick** |
| Activepieces | MIT core, `packages/ee` under a separate license | 4 containers (app, worker, Postgres, Redis); 2 vCPU and 4 GB stated | SAML and OIDC on paid plans only | MIT core, clean builder, pieces written in TypeScript, growing fast | Smaller library; edition must be chosen at install; SSO still paid | Runner-up |
| Node-RED | Apache-2.0 | 1 Node.js process | `adminAuth` with any Passport OAuth or OIDC strategy, free | Truly open source, light, great for IoT and MQTT, OpenJS Foundation project | Low-level flows, few SaaS connectors, no built-in multi-user, history or credentials vault like n8n's | Considered |
| Huginn | MIT | web plus worker plus MySQL or Postgres | local accounts only | Agents that watch the web and act, MIT | Ruby, dated UI; release cadence only resumed in August 2026 after four years without one | Rejected: weak SaaS integration story |

## Why the pick

1. **Integrations and AI steps.** n8n has the most ready nodes and the most
   complete agent and tool nodes, which is what most flows on an estate need.
2. **Upstream health.** Very active, with security fixes landing within days.
3. **Swarm fit.** One app container on Postgres; the role pins it by digest
   and backs Postgres up with a rebuilt dump sidecar.
4. **License fits our use.** The Sustainable Use License allows use for an
   operator's own internal business and personal use, which is how the
   framework deploys it.

Be clear about the license before you deploy: n8n is **not open source**.
You may not offer n8n to third parties as a service, resell it, or charge
for a product whose value is n8n itself. If your instance serves clients,
read the license or buy a license. SSO is paid, so the role relies on n8n's
own owner and member accounts behind the instance's Traefik chain.

## When we would switch

To **Activepieces** if n8n tightens its license further, if an instance needs
to host flows for clients, or if a consumer needs SSO without a paid plan
and Activepieces opens it. To **Node-RED** for device and MQTT automation
(it is a better fit there, not a replacement).

n8n's own versions: our pin `2.49.5`; 2.x is at `2.50.6` (2026-12-02) and the
3.x line went stable with `3.4.1` (2026-11-26). Plan the 3.x move as a major
upgrade.

## Screenshots

![n8n editor showing a sample five-node workflow](./img/skorch/editor.webp)

Our local test instance, `n8nio/n8n:2.49.5`, an imported sample workflow
against `example.com`, captured 2026-12-03.

## Sources

- n8n license (Sustainable Use License, enterprise exclusion): https://github.com/n8n-io/n8n/blob/master/LICENSE.md
- n8n SSO and LDAP (paid tiers): https://docs.n8n.io/hosting/securing/set-up-sso/ and https://docs.n8n.io/user-management/ldap/
- n8n pricing and feature tiers: https://n8n.io/pricing/
- n8n releases: https://github.com/n8n-io/n8n/releases
- Activepieces license (MIT core, EE folder): https://github.com/activepieces/activepieces/blob/main/LICENSE
- Activepieces pricing (SSO tiers) and Docker install sizing: https://www.activepieces.com/pricing and https://www.activepieces.com/docs/install/options/docker-compose
- Node-RED security (adminAuth strategies): https://nodered.org/docs/user-guide/runtime/securing-node-red
- Node-RED releases (5.0.10, 2026-11-17): https://github.com/node-red/node-red/releases
- Huginn (MIT, releases resumed 2026-08-27): https://github.com/huginn/huginn/releases
