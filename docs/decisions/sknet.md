# sknet: network flow visibility

| | |
|---|---|
| **Status** | `built` |
| **Pick** | Akvorado `2026.10.1` (AGPL-3.0), softflowd exporters, optional ntopng Community `7.0` live view (GPL-3.0) |
| **Runner-up** | ElastiFlow |
| **Role** | [`v1/ansible/optional/sknet`](../../v1/ansible/optional/sknet/README.md) |
| **Last reviewed** | 2026-12-03 |

## What this slot is for

Who talks to whom, how much, and over which link: flow records (NetFlow v9
or IPFIX) from gateways and hosts, kept for weeks and searchable by
address, port, network, site and AS. Operators use it to find what filled
an uplink, spot unexpected traffic, and plan capacity. It replaces flow
features of commercial firewalls and SaaS flow analytics, and gives a lab
the kind of view a carrier NOC has.

## What we required

- **Flow collection** from cheap exporters (softflowd on any Linux host),
  unsampled, with enrichment (interface names, network names, ASN, country).
- **Retention with a disk budget** on one node's local disk.
- **A query UI** for ad-hoc questions, not just fixed dashboards.
- **License**: OSI open source, with flow collection in the free edition.
- **SSO**: forward auth is fine; the UI is admin-only and mesh-only.
- **Swarm fit**: stateful services pinned to one node; UDP collectors in host
  mode so exporter addresses survive.

## Contenders

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| Akvorado | AGPL-3.0 | orchestrator, inlet, outlet, console, plus Kafka and ClickHouse (role caps the stack near 3.4 GB) | none; forward auth | Built for exactly this: fast ClickHouse-backed exploration, Sankey and time series by any field, enrichment, regular calendar-versioned releases, public demo | Kafka and ClickHouse to operate; small core team; heavy for a tiny site | **Pick** |
| ElastiFlow | Proprietary (free Basic license) | collector plus Elasticsearch or OpenSearch and its dashboards | via the search stack | Polished dashboards, SNMP and threat enrichment, many vendor fields | Not open source; Basic tier capped at 4,000 records/s and 25 SNMP devices; needs a search cluster | Runner-up |
| ntopng (alone) | GPL-3.0 Community; Pro and Enterprise commercial | 1 process, packet capture | LDAP and OIDC need Pro | Excellent live view of hosts and flows from packet capture; we ship it as the optional live view | Community caps at 256 hosts and 8 interfaces and collects no exported flows (needs nProbe and Pro); ClickHouse history is Enterprise | Considered: used beside the pick |
| pmacct | GPL-2.0 and ISC | daemons (nfacctd, sfacctd) writing to a database or Kafka | n/a (no UI) | Very flexible collector and aggregator, BGP and BMP aware | No UI: you build storage and dashboards yourself; last tagged release v1.7.9 in 2024 | Rejected: a toolkit, not a product |

## Why the pick

1. **Flow analytics in the open source edition.** Collection, enrichment,
   long retention and the exploration UI are all AGPL-3.0, with no caps.
2. **Query model.** ClickHouse answers "top talkers by AS over the last month"
   in seconds, which is the question this slot exists for.
3. **Swarm fit.** The role pins Kafka, ClickHouse and the Akvorado services to
   one node's local disk with a disk budget and TTLs (30 days raw, 90 days
   aggregated by default).
4. **Live view kept separate.** ntopng Community does the "right now" view on
   the gateway, a job it is good at, without needing its paid flow features.

Weaknesses we accept: two stateful backends (Kafka and ClickHouse) for one
tool, about 3.4 GB of RAM limits, and a project with a small core team.

## When we would switch

To **ElastiFlow** only if an instance already runs an OpenSearch cluster and
stays under the free tier. Revisit if Akvorado's maintenance slows, or if a
lighter ClickHouse-only collector appears that keeps the same UI. A site that
needs only a live view can run the ntopng half alone.

Our pin is `2026.10.1`; upstream released `v2026.12.0` on 2026-12-02.

## Screenshots

![Akvorado home page with flow rate, exporters and top AS charts](./img/sknet/akvorado-demo-home.webp)

Public demo at https://demo.akvorado.net/ (synthetic data), captured
2026-12-03.

![Akvorado visualize page, traffic by source AS as stacked areas](./img/sknet/akvorado-demo-visualize.webp)

Public demo at https://demo.akvorado.net/visualize, captured 2026-12-03.

## Sources

- Akvorado repo, license and releases: https://github.com/akvorado/akvorado and https://github.com/akvorado/akvorado/releases
- Akvorado demo: https://demo.akvorado.net/
- ntopng editions and licensing: https://www.ntop.org/guides/ntopng/versions_and_licensing.html
- ntopng releases (7.0, 2026-09-22): https://github.com/ntop/ntopng/releases
- ElastiFlow pricing and tiers: https://www.elastiflow.com/pricing
- pmacct: https://github.com/pmacct/pmacct
- softflowd: https://github.com/irino/softflowd
