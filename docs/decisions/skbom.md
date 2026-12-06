# skbom: SBOM store and image CVE tracking

| | |
|---|---|
| **Status** | `built` |
| **Pick** | OWASP Dependency-Track `4.14.7` apiserver and frontend (Apache-2.0) |
| **Runner-up** | Grype and Syft in a scheduled pipeline |
| **Role** | [`v1/ansible/optional/skbom`](../../v1/ansible/optional/skbom/README.md) |
| **Last reviewed** | 2026-12-03 |

## What this slot is for

The image half of the skpatch program: every container image an estate runs
gets a CycloneDX SBOM, and a server keeps those SBOMs and re-matches them
against NVD, GitHub advisories and OSV every day, so a CVE published next week
against a library inside an image deployed last month still shows up.
Operators and the remediation automation read it. It replaces a hand-kept
register of "which image has which vulnerable library".

## What we required

- **Continuous matching**: stored SBOMs re-evaluated as feeds change, not a
  one-off scan result.
- **CycloneDX in, API out**: CI and the skpatch flow upload SBOMs and query
  findings over a REST API.
- **Portfolio view** across projects and versions, with policy and
  suppression (audit) state that survives re-scans.
- **SSO**: OIDC for people; API keys for automation.
- **License**: OSI open source, no per-project fees.
- **Swarm fit**: upstream images, Postgres, data on a labelled node.

## Contenders

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| OWASP Dependency-Track | Apache-2.0 | JVM apiserver (several GB of RAM recommended), static frontend, Postgres | OIDC; API keys per team | Purpose-built SBOM platform; continuous analysis from NVD, GHSA, OSV and others; policies, audit trail, notifications; OWASP flagship | Heavy JVM; first start mirrors vulnerability data; 4.x security support ends 2026-12-09 and 5.x (5.2.2, 2026-11-18) is a new architecture with its own upgrade path | **Pick** |
| Grype + Syft (Anchore OSS) | Apache-2.0 | CLIs, no server | n/a | Fast, accurate, Syft writes CycloneDX and SPDX; Grype re-scans a stored SBOM offline in seconds | No store, UI, policy or audit state: you build the history yourself (a database or a findings tool) | Runner-up |
| Trivy (client and server mode) | Apache-2.0 | CLI, optional server for the DB | n/a | Scans images, filesystems, IaC and SBOMs; server mode shares one vulnerability DB | Same gap as Grype (results, not a portfolio); its releases and GitHub Actions were compromised in March 2026, so pin by digest and verify signatures | Considered: used to produce the SBOMs that feed the pick |
| Anchore Enterprise (formerly Anchore Engine) | Commercial (Anchore Engine, Apache-2.0, archived in 2023) | Several services | SSO | Full image policy platform | The open source engine is archived; the maintained product is paid | Rejected: no maintained open source server |

## Why the pick

1. **It is the only open source option that keeps state.** The job is "know
   tomorrow about a CVE in what we deployed today", which needs stored SBOMs
   and re-analysis; the CLIs only answer "what is vulnerable right now".
2. **Standards in, API out.** CycloneDX upload and a REST API fit the skpatch
   flow and CI without glue code.
3. **Apache-2.0 under OWASP**, no paid tier.

Honest weaknesses: the deadline is close. 4.14 is the last 4.x line and its
security support ends on 2026-12-09, so the role must move to 5.x soon (the
role already lets an instance pin `APISERVER_IMAGE` and `FRONTEND_IMAGE`). The
apiserver is also the heaviest JVM in the catalog, and the SBOM upload flow
that feeds it is still planned, so on a fresh estate it starts empty.

## When we would switch

Grype and Syft with a small results store, if Dependency-Track 5.x turns out
too heavy for small estates (5.x splits into more services) or if the project
stalls. A commercial platform only if a consumer needs signed attestations and
policy gates the open source tools cannot give.

## Screenshots

Left out: a useful capture needs a populated portfolio, and the apiserver's
first start downloads the full vulnerability mirror, which a quick throwaway
run does not justify. The upstream docs show the UI:
<https://docs.dependencytrack.org/>.

## Sources

- Dependency-Track: <https://github.com/DependencyTrack/dependency-track>, releases <https://github.com/DependencyTrack/dependency-track/releases> (4.14.7 and 5.2.2, both 2026-11-18), lifecycle <https://endoflife.date/dependency-track> (4.14 security support ends 2026-12-09), changelog <https://docs.dependencytrack.org/changelog/>
- Grype: <https://github.com/anchore/grype> (v0.122.1, 2026-11-18); Syft: <https://github.com/anchore/syft> (v1.57.2, 2026-11-16)
- Trivy: <https://github.com/aquasecurity/trivy> (v0.77.0, 2026-12-01), compromise write-up <https://www.aquasec.com/blog/trivy-supply-chain-attack-what-you-need-to-know/>
- Anchore Engine (archived): <https://github.com/anchore/anchore-engine>
