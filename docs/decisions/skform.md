# skform: infrastructure as code (Terraform-compatible)

| | |
|---|---|
| **Status** | `built` |
| **Pick** | OpenTofu `1.13.9` (MPL-2.0) |
| **Runner-up** | Terraform (BUSL-1.1) |
| **Role** | [`v1/ansible/optional/skform`](../../v1/ansible/optional/skform/) (no README yet; see the [catalog entry](../v1-service-catalog.md#skform)) |
| **Last reviewed** | 2026-12-03 |

## What this slot is for

Declare cloud and hypervisor resources (VMs, DNS records, buckets, firewall
rules) as code and apply them repeatably. The role is an idle OpenTofu CLI
container that operators and automation drive with `docker exec`, with state
on local disk or in an S3 bucket on [`skstor`](./skstor.md). Ansible then
configures what OpenTofu created. It replaces clicking resources into
provider consoles.

## What we required

- **License**: OSI open source, with no restriction on how the estate or
  its operators use it, including for clients.
- **Ecosystem**: the Terraform provider and module ecosystem (Proxmox,
  libvirt, Cloudflare, Hetzner, AWS) must work unchanged.
- **State**: an S3-compatible backend (Garage on skstor) and local state.
- **Footprint**: a CLI, no server or agent.
- **Upstream health** and **governance**: a neutral foundation, regular
  releases.

## Contenders

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| OpenTofu | MPL-2.0 | Single binary | n/a (CLI) | Drop-in for Terraform configs, providers and modules; Linux Foundation project, CNCF Sandbox since 2025-04; state encryption built in; active (1.13.11, 2026-11-30) | Trails Terraform on some new language features; a few vendor-published providers or modules test against Terraform only | **Pick** |
| Terraform | BUSL-1.1 since v1.6 (2023-08); IBM owns HashiCorp since 2025-02-27 | Single binary | n/a (CLI; HCP Terraform has SSO) | The original, largest mindshare, newest features first (1.17.3, 2026-12-02) | Not open source: the BUSL bars offering it in a product that competes with HashiCorp; licence terms are now IBM's to change | Runner-up |
| Pulumi | Apache-2.0 | CLI plus a language runtime; state in Pulumi Cloud by default, S3 or local optional | Pulumi Cloud tiers | Real programming languages, loops and tests in code; can use Terraform providers through a bridge | A rewrite of every config; skills and reviews move from HCL to a general-purpose language | Considered |
| Crossplane | Apache-2.0 | Runs inside Kubernetes as controllers | Kubernetes RBAC | Continuous reconciliation, CNCF Graduated (2025-10), v2.5.0 (2026-11-24) | Needs a Kubernetes control plane; this framework's v1 runs on Swarm | Rejected: needs Kubernetes |

## Why the pick

1. **License**: MPL-2.0 under the Linux Foundation, with no field-of-use
   restriction. Terraform's BUSL and its new owner make its terms a moving
   target for a public framework that operators use commercially.
2. **Ecosystem**: OpenTofu reads the same HCL and uses the same providers and
   modules through its own registry, so existing configs (including the v2
   `libvirt-cluster` module in this repo) run unchanged.
3. **State**: the S3 backend works against Garage with path-style addressing;
   OpenTofu's state encryption adds protection that Terraform's open edition
   does not have.
4. **Footprint**: a CLI in an idle container, nothing to keep running.

Weaknesses we accept: some new Terraform language features reach OpenTofu
later or differ, and a provider occasionally documents Terraform only.
Garage does not support bucket versioning, so state history must come from
backups of the state bucket, not from S3 versions. The role renders blank
values into `skform.env` when vault keys are missing instead of failing
closed (catalog "Gotchas"). The catalog row still says OpenTofu `1.10.7`;
the template default is `1.13.9`, which trails `1.13.11` (2026-11-30).

## When we would switch

- To **Terraform** only if OpenTofu development stalls or a provider the
  estate depends on stops working with it, and only after checking that the
  BUSL permits the instance's use.
- To **Pulumi** for a team that would rather write infrastructure in a
  general-purpose language and accepts a rewrite.
- **Crossplane** becomes relevant only for v2 platforms that run Kubernetes.

## Sources

- OpenTofu: https://github.com/opentofu/opentofu/releases, CNCF
  https://www.cncf.io/projects/opentofu/, state encryption
  https://opentofu.org/docs/language/state/encryption/
- Terraform: licence https://github.com/hashicorp/terraform/blob/main/LICENSE,
  FAQ https://www.hashicorp.com/en/license-faq, IBM acquisition
  https://newsroom.ibm.com/2025-02-27-ibm-completes-acquisition-of-hashicorp,-creates-comprehensive,-end-to-end-hybrid-cloud-platform,
  releases https://github.com/hashicorp/terraform/releases
- Pulumi: https://github.com/pulumi/pulumi/releases (v3.279.0, 2026-12-02)
- Crossplane: https://www.cncf.io/projects/crossplane/,
  https://github.com/crossplane/crossplane/releases
