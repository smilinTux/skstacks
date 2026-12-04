# skgit: git forge with CI runners

| | |
|---|---|
| **Status** | `built` |
| **Pick** | Forgejo `17.0.2` (GPL-3.0-or-later) with Forgejo runner `13.2.1` |
| **Runner-up** | Gitea |
| **Role** | [`v1/ansible/optional/skgit`](../../v1/ansible/optional/skgit/README.md) |
| **Last reviewed** | 2026-12-03 |

## What this slot is for

Host the estate's own git repositories, issues, pull requests, packages and
CI (Actions-compatible workflows), so private code and instance repos never
need a third-party forge. Users are operators, developers and agents (over
the API and SSH). It replaces GitHub or GitLab.com for private work, or
mirrors from them.

## What we required

- **License and governance**: OSI open source, run by a party with no
  incentive to move features behind a paywall.
- **CI**: GitHub Actions-compatible workflows with self-hosted runners.
- **SSO**: native OIDC with Authentik; git over HTTPS and SSH, the API and
  LFS must work without a browser session.
- **Footprint**: fits on a shared Swarm node, Postgres for state.
- **Upstream health**: regular releases, a published LTS line.

## Contenders

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| Forgejo | GPL-3.0-or-later (since v9, 2024) | 1 Go binary + Postgres; light (hundreds of MB RAM) | Free OIDC with group mapping, LDAP | Run by Codeberg e.V. (non-profit), Actions-compatible CI, packages registry, published LTS (15.0, supported to 2027-07), active | Actions compatibility is not complete; copyleft for anyone forking it; smaller ecosystem than Gitea's | **Pick** |
| Gitea | MIT | Same shape as Forgejo | Free OIDC; SAML is Enterprise only | Larger install base, Actions, packages; v28 (2026-09) added audit logs and bot accounts | Run by a company (CommitGo) with an Enterprise tier that holds SAML and other features; versions renumbered from 1.27 to 28 | Runner-up |
| GitLab CE | MIT (CE) | Omnibus; baseline 8 vCPU and 16 GB RAM, 8 GB constrained minimum | Free SAML and OIDC | Most complete DevOps suite, mature CI | Far too heavy for a shared small node; many features are EE only | Rejected: footprint |
| OneDev | MIT | 1 JVM container, about 2 GB | Free OIDC, LDAP | Built-in CI with a visual editor, very frequent releases | Single vendor; its own CI format, not Actions-compatible | Considered |
| Gogs | MIT | Tiny | No OAuth or OIDC yet ("in development") | Lightest of all | No Actions, packages still in development | Rejected: features |

## Why the pick

1. **Governance**: Forgejo is a community project under Codeberg e.V.; the
   features we use are not at risk of moving into a paid edition. Gitea's
   SAML already sits behind its Enterprise tier.
2. **CI**: Forgejo Actions runs the same workflow syntax as GitHub Actions on
   our own runners (the role ships Docker-in-Docker runners).
3. **SSO**: free OIDC against Authentik, while the `skgit[-env]-api` router
   keeps git smart HTTP, LFS and the API on Forgejo's own status codes.
4. **Footprint**: one binary and Postgres, an order of magnitude below
   GitLab.

Weaknesses we accept: Actions compatibility gaps (some marketplace actions
need adjustments), and a stable line that moves fast. The role follows the
current stable (`17.0.2`, 2026-11-18); an instance that wants fewer upgrades
can pin the LTS line instead (`15.0.12`, same day, supported until
2027-07-15).

## When we would switch

- To **Gitea** if Forgejo's release or security cadence falls behind, or a
  needed feature lands only in Gitea and stays out of Forgejo.
- To **GitLab CE** only for an estate that gives the forge its own large node
  and needs GitLab's built-in planning and security scanning.

## Screenshots

![Forgejo repository page with sample code and issues](img/skgit/forgejo-local-repo.webp)

*A repository in Forgejo. Our local test instance,
`codeberg.org/forgejo/forgejo:17.0.2`, sample data, captured 2026-12-03.*

## Sources

- Forgejo: https://codeberg.org/forgejo/forgejo/releases, release schedule
  https://forgejo.org/docs/latest/admin/release-schedule/, GPL change
  https://forgejo.org/2024-08-gpl/, OIDC
  https://forgejo.org/docs/latest/admin/advanced/oidc-group-mappings/
- Gitea: https://github.com/go-gitea/gitea/releases (v28.4.0, 2026-11-15),
  editions https://about.gitea.com/
- GitLab: https://docs.gitlab.com/install/requirements/,
  https://gitlab.com/gitlab-org/gitlab-foss/-/blob/master/LICENSE
- OneDev: https://github.com/theonedev/onedev (v17.2.6, 2026-11-29),
  https://onedev.io/pricing
- Gogs: https://github.com/gogs/gogs (v0.14.4, 2026-11-12)
