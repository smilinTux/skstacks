# skmon: metrics, logs, dashboards and alerts

| | |
|---|---|
| **Status** | `built` |
| **Pick** | VictoriaMetrics `v1.155.0` + vmalert (Apache-2.0), Grafana Loki `3.7.10` (AGPL-3.0), Grafana `13.3.1` (AGPL-3.0), Grafana Alloy `v1.21.3` (Apache-2.0), Alertmanager `v0.35.0` (Apache-2.0) |
| **Runner-up** | Prometheus + Grafana + Loki (with Thanos or Mimir for long retention) |
| **Role** | [`v1/ansible/optional/skmon`](../../v1/ansible/optional/skmon/README.md) |
| **Last reviewed** | 2026-12-03 |

## What this slot is for

The estate's observability: host, container and Swarm metrics, logs from
every node, dashboards, and alerts that reach an operator in under a minute
through a channel that does not depend on the estate itself. Operators use
it daily; [skpulse](./skpulse.md) answers "is it up" from outside and
[skhealth](./skhealth.md) is the dependency-free safety net. It replaces a
hosted monitoring SaaS (Datadog, Grafana Cloud, New Relic).

## What we required

- **Alerting that keeps working when storage stalls**: every stateful part on
  local disk on one node, no shared filesystem on the alert path.
- **Footprint**: a small estate cannot spend several GB of RAM on monitoring.
- **Standard interfaces**: PromQL, Prometheus exposition and remote write,
  LogQL, so exporters and dashboards from the ecosystem just work.
- **SSO**: Grafana by native OIDC against Authentik; the rest behind forward
  auth.
- **License**: OSI open source; no feature we rely on behind a paywall.
- **One agent per host** for metrics and logs, not three.
- **Upstream health**: active, multi-maintainer projects.

## Contenders

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| VictoriaMetrics + Loki + Grafana + Alloy | Apache-2.0 (VM, Alloy), AGPL-3.0 (Loki, Grafana) | single-node VM and Loki, Grafana, vmalert, Alertmanager; the role reserves about 0.9 GB of RAM and caps the stack near 3 GB | Grafana generic OAuth/OIDC free; forward auth for vmui and Alertmanager | Low RAM and disk per series, PromQL compatible (MetricsQL), long retention on one node, one agent for metrics and logs | Two query languages (MetricsQL and LogQL); VM downsampling, multi-retention and backup automation are Enterprise; Loki is weak at full-text search over unlabeled logs | **Pick** |
| Prometheus + Thanos or Mimir | Apache-2.0 (Prometheus, Thanos), AGPL-3.0 (Mimir) | Prometheus alone is light; Thanos or Mimir add several services and object storage | n/a (Grafana in front) | The reference implementation, LTS releases (3.13 LTS to 2027-07), CNCF governance | More RAM per active series than VM; long retention or HA needs Thanos or Mimir and an S3 bucket | Runner-up |
| OpenSearch (or Elasticsearch) + Dashboards | Apache-2.0 (OpenSearch); Elasticsearch AGPL-3.0, SSPL or ELv2 | JVM cluster, several GB of heap | OpenSearch Security plugin (OIDC, SAML, LDAP); Elastic SSO is paid | Best full-text log search and analytics | Heavy; metrics are second class; Elastic's SSO and alerting are subscription features | Rejected: footprint |
| SigNoz | MIT core, `ee/` under an enterprise license | ClickHouse plus collector plus app | Google login free; SAML and OIDC are Enterprise | Metrics, logs and traces in one OpenTelemetry-native UI | ClickHouse to run; SSO paywalled; own query and dashboard model instead of the Grafana ecosystem | Considered |
| Netdata | GPL-3.0 agent; dashboard UI under the closed NCUL1 since v2.0 | agent per host, optional parent | SSO only on paid Netdata Cloud tiers | Per-second metrics, zero-config auto-detection, great for one host | The modern UI is not open source; fleet view and SSO lean on Netdata Cloud | Rejected: license and cloud lean |
| Beszel | MIT | hub (PocketBase) plus a small agent per host | OAuth/OIDC free | Very light, simple, good for a small lab of a few hosts | Host and container basics only: no PromQL, no log store, no custom exporters | Considered: for small labs |

## Why the pick

1. **Footprint and retention.** Single-node VictoriaMetrics keeps 90 days of
   estate metrics on one node's local disk in a fraction of what Prometheus
   needs, without Thanos or an S3 bucket.
2. **Compatibility.** It scrapes and answers PromQL, so every exporter,
   alert rule and Grafana dashboard from the Prometheus world works; moving
   back to Prometheus is a config change, not a rewrite.
3. **One agent.** Grafana Alloy collects metrics and ships logs per host,
   replacing node-exporter, cAdvisor and Promtail.
4. **SSO and license.** Grafana's generic OIDC is free and works with
   Authentik; everything we use is open source.

Weaknesses we accept: the stack is several services to understand, not one;
Grafana and Loki are AGPL-3.0 (fine for self-hosting, worth knowing if you
modify and serve them to others); VictoriaMetrics keeps some features
(downsampling, per-tenant retention, vmbackupmanager) in its Enterprise
edition, and we do without them.

## When we would switch

To **Prometheus** (with Thanos or Mimir for retention) if VictoriaMetrics
changes its license or moves features we use into Enterprise, or if an
instance needs strict PromQL behaviour. Consider **OpenSearch** for an
instance whose main need is full-text log investigation, and **Beszel** for a
lab of a few hosts where this stack is more than the job needs.

Pins move: upstream was VictoriaMetrics `v1.157.0`, Loki `3.7.11`, Grafana
`13.3.2` and Alloy `v1.22.0` on the review date; `pins.yml` keeps a 14-day
soak rule.

## Screenshots

![vmui query page on the VictoriaMetrics public playground](./img/skmon/vmui-play.webp)

Public demo at https://play.victoriametrics.com/select/0/vmui/, captured
2026-12-03 (vmui is the same UI the role publishes behind forward auth).

## Sources

- VictoriaMetrics releases and license: https://github.com/VictoriaMetrics/VictoriaMetrics/releases
- VictoriaMetrics Enterprise features: https://docs.victoriametrics.com/victoriametrics/enterprise/
- Loki and Grafana relicensing to AGPL-3.0 (2021): https://grafana.com/blog/2021/04/20/grafana-loki-tempo-relicensing-to-agplv3/
- Grafana authentication (generic OAuth free; SAML Enterprise): https://grafana.com/docs/grafana/latest/setup-grafana/configure-access/configure-authentication/
- Grafana Alloy releases: https://github.com/grafana/alloy/releases
- Prometheus release cycle and LTS: https://prometheus.io/docs/introduction/release-cycle/
- Thanos: https://github.com/thanos-io/thanos and Mimir: https://github.com/grafana/mimir
- OpenSearch authentication backends: https://docs.opensearch.org/latest/security/authentication-backends/authc-index/
- Elasticsearch AGPL option (2024): https://www.elastic.co/blog/elasticsearch-is-open-source-again
- SigNoz pricing (Enterprise SSO): https://signoz.io/pricing/
- Netdata UI license (NCUL1) and pricing: https://app.netdata.cloud/LICENSE.txt and https://www.netdata.cloud/pricing/
- Beszel: https://beszel.dev/guide/what-is-beszel and https://github.com/henrygd/beszel
