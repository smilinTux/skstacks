# skpayment: subscription payments gateway for estate apps

| | |
|---|---|
| **Status** | `built` |
| **Pick** | In-house gateway `skpayment.py` `v1.1.0` (FastAPI, one file) over Stripe Checkout, Customer Portal and webhooks |
| **Runner-up** | Lago (usage-based billing) in front of Stripe |
| **Role** | [`v1/ansible/optional/skpayment`](../../v1/ansible/optional/skpayment/README.md) |
| **Last reviewed** | 2026-12-03 |

## What this slot is for

Let people pay a monthly subscription for an app the estate runs (an AI
chat, an API) and have the app enforce what they paid for. Apps call
`POST /checkout/<app>` and `/portal/<app>`; Stripe calls the webhook; on every
subscription change the gateway sets that user's budget and rate limits in
the app's LiteLLM proxy. Consumers are estate apps and their paying users.
Stripe stays the processor and the system of record for money.

## What we required

- **Stripe does the money**: card handling, tax, invoices, dunning and the
  self-service portal stay in Stripe; nothing card-related touches the estate.
- **Entitlements in the app**: a paid tier must become a LiteLLM budget and
  rate limit within seconds of the webhook, with no manual step.
- **Small attack surface**: the service is reachable from the internet and by
  Stripe; every line of it should be reviewable.
- **Safe webhooks**: signature checked, replays refused, Stripe IPs never
  banned by CrowdSec.
- **Footprint**: one container, SQLite.

## Contenders

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| In-house `skpayment.py` + Stripe | Ours; Stripe is a paid service (Billing 0.7% of billing volume) | 1 container, SQLite | Not needed (apps call it; users go to Stripe pages) | One reviewable file, fetched at a pinned ref and verified by sha256; maps Stripe events straight to LiteLLM budgets; two routers keep CrowdSec on the site and off the webhook | We own the code and its bugs (v1.0 accepted unsigned webhooks without a secret; fixed in v1.1.0); flat tiers only, no metered usage billing | **Pick** |
| Lago | AGPL-3.0 | About 7 containers (api, worker, clock, front, PDF), Postgres, Redis | Okta SSO and roles in paid tiers | Real usage-based billing (meter tokens, bill per use), plans, coupons, invoices, Stripe integration | A full billing platform to run and back up for what is today a flat-tier mapping; still needs glue to set LiteLLM budgets | Runner-up |
| Kill Bill | Apache-2.0 | JVM app + Kaui UI + MySQL or Postgres | Own auth | Mature subscription engine with plugins, active (0.25.7, 2026-11-23) | Heavy JVM stack, steep learning curve, far beyond the need | Rejected |
| Stripe Billing and Customer Portal alone | Proprietary service | Hosted | Stripe-hosted | No code to run; portal handles upgrades, cancellations, payment methods | Stripe cannot set a LiteLLM budget: something must still receive webhooks and apply entitlements | Rejected: does not do the in-estate half |

## Why the pick

1. **The gap is small and specific**: Stripe already provides checkout,
   portal, invoices and dunning. What is missing is "subscription changed,
   now change this user's LiteLLM budget", which is one webhook handler.
2. **Attack surface**: one Python file, pulled at a pinned ref and refused
   unless its sha256 matches, run read-only in a minimal digest-pinned image
   (fastapi, uvicorn, httpx only).
3. **Webhook safety**: Stripe signatures verified, replays older than five
   minutes refused, a separate webhook router without CrowdSec or error
   pages, optional Stripe IP allowlist.
4. **Footprint**: one container and a SQLite customer table.

Weaknesses we accept: we maintain the code and must keep it current with
Stripe API changes; tiers are flat, with no metering or proration logic of
our own; a bug in our code once let unsigned webhooks through when the secret
was empty (the deploy now refuses that release).

## When we would switch

- To **Lago** in front of Stripe the day an app needs usage-based pricing
  (bill per token or per request) or invoices that combine several meters.
  LiteLLM's spend logs would feed Lago's events API.
- To **Kill Bill** only for complex catalogs (bundles, add-ons, multiple
  currencies and gateways) that Lago does not cover.
- If Stripe stops being acceptable as processor, this whole slot is
  reopened, not just the gateway.

## Sources

- skpayment app: https://github.com/smilinTux/skpayments
- Stripe Billing pricing and portal: https://stripe.com/billing/pricing
- Lago: https://github.com/getlago/lago (v1.57.0, 2026-11-05), compose
  https://github.com/getlago/lago/blob/main/docker-compose.yml, pricing
  https://www.getlago.com/pricing
- Kill Bill: https://github.com/killbill/killbill/releases (0.25.7, 2026-11-23)
- LiteLLM budgets and rate limits: https://docs.litellm.ai/docs/proxy/users
