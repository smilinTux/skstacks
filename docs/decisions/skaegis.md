# skaegis: CVE detection on hosts

| | |
|---|---|
| **Status** | `built` |
| **Pick** | Wazuh `4.14.10` indexer, manager and dashboard (GPL-2.0 for the 4.x line) |
| **Runner-up** | osquery with Fleet |
| **Role** | [`v1/ansible/optional/skaegis`](../../v1/ansible/optional/skaegis/README.md) |
| **Last reviewed** | 2026-12-03 |

## What this slot is for

The Detect step of the security suite (Defend is [sksec](./sksec.md), Remediate
is skpatch): an agent on every host reports its installed packages, and the
server matches them continuously against published CVEs and shows which hosts
are exposed to what. Operators read the dashboard and the remediation loop
drafts fixes from it. It replaces a hand-kept spreadsheet of "what runs where
and is it patched". It does not patch anything and does not find unknown bugs.

## What we required

- **Agent-based package inventory**, so findings are exact versions, not a
  network scanner's guess from banners.
- **Continuously refreshed CVE feeds** for the distributions we run.
- **SSO**: OIDC login on the dashboard against sksso.
- **License**: OSI open source, no per-agent fees.
- **Swarm fit**: upstream containers, data on a labelled node.
- **Upstream health**: active, security releases, a long-lived major line.
- Room to grow into log analysis and compliance later is a bonus.

## Contenders

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| Wazuh | GPL-2.0 (4.x); on the upcoming 5.0 line the engine is AGPL-3.0 and shared libraries GPL-2.0 or AGPL-3.0 | Heavy: indexer (OpenSearch), manager, dashboard; upstream sizes 1 to 25 agents at 4 vCPU, 8 GiB RAM, 50 GB | OpenID via the indexer security plugin | Vulnerability detection from agent inventory, plus FIM, log analysis, SCA, compliance; one agent for Linux, Windows and macOS; no paid tier for features | Biggest footprint in the stack; the indexer is OpenSearch to operate (heap, shards, snapshots); detection quality depends on the feed for each distribution; license moving toward AGPL in 5.0 | **Pick** |
| osquery + Fleet | osquery Apache-2.0 or GPL-2.0; Fleet MIT core with `ee/` under a commercial license | Fleet server plus MySQL and Redis; light agents | SSO (SAML) in Fleet | SQL over the whole fleet; software inventory with CVE matching; fast-moving (Fleet 4.96.0, 2026-11-24) | Some vulnerability metadata (CVSS, known exploits) is Premium; less built-in compliance and log analysis than Wazuh; three services to run | Runner-up |
| Greenbone Community Edition (OpenVAS) | AGPL-3.0 and GPL-2.0 | Many containers (scanner, gvmd, feeds, Postgres) | No SSO in community edition | Agentless network scanning; about 100,000 community vulnerability tests | Scans from outside, so findings are inferred from banners and probes; community feed lags the commercial feed; heavy and slow to sync | Considered: complementary, for hosts we cannot put an agent on |
| Trivy (and Trivy Operator) | Apache-2.0 | CLI or a Kubernetes operator | n/a | Excellent for images, filesystems and SBOMs; we use it in the image pipeline | Not a host agent; the operator is Kubernetes only; March 2026 supply chain compromise of its releases and GitHub Actions means pinning by digest and verifying | Rejected for this slot: belongs in [skbom](./skbom.md)'s pipeline |

## Why the pick

1. **Exact inventory from an agent.** The manager's vulnerability detector
   matches real package versions, which is what the Remediate step needs.
2. **Everything in the open source release.** No feature or agent count is
   behind a license; Fleet keeps some CVE metadata in Premium.
3. **OIDC against sksso** through the indexer's own security plugin, with the
   group deciding the role.
4. **Room to grow** into log analysis, FIM and compliance without a second
   agent.

Honest weaknesses: it is the heaviest optional role (plan for 8 GiB on the
data node), OpenSearch needs care, we are one patch behind (4.14.11 shipped
2026-11-25), and 5.0 (in release candidates) changes both the architecture and
the license of the engine, so the next major is a real migration and a license
review.

## When we would switch

Fleet, if Wazuh 5.0's AGPL engine or packaging makes the upgrade unattractive,
if 4.x support ends before 5.0 is ready for us, or if the indexer footprint
becomes the limit on small estates. Greenbone gets added (not swapped) when an
estate has devices that cannot run an agent.

## Sources

- Wazuh: <https://github.com/wazuh/wazuh>, license on main <https://github.com/wazuh/wazuh/blob/main/LICENSE> and its history <https://github.com/wazuh/wazuh/commits/main/LICENSE> (engine AGPL from 2026-10-15), 4.14.10 license <https://github.com/wazuh/wazuh/blob/v4.14.10/LICENSE>, releases <https://github.com/wazuh/wazuh/releases> (4.14.11, 2026-11-25; 5.0.0-rc2, 2026-10-30), requirements <https://documentation.wazuh.com/current/quickstart.html>
- osquery: <https://github.com/osquery/osquery> (5.24.1, 2026-10-29); Fleet: <https://github.com/fleetdm/fleet> (fleet-v4.96.0, 2026-11-24), vulnerability processing <https://fleetdm.com/docs/using-fleet/vulnerability-processing>
- Greenbone: <https://github.com/greenbone/openvas-scanner> (v23.53.0, 2026-12-01), community containers <https://greenbone.github.io/docs/latest/22.4/container/index.html>
- Trivy: <https://github.com/aquasecurity/trivy> (v0.77.0, 2026-12-01), compromise write-up <https://www.aquasec.com/blog/trivy-supply-chain-attack-what-you-need-to-know/>, advisory <https://github.com/aquasecurity/trivy/security/advisories/GHSA-69fq-xp46-6x23>
