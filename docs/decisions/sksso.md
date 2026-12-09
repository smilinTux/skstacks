# sksso: single sign-on and identity provider

| | |
|---|---|
| **Status** | `built` |
| **Pick** | authentik, framework default `2024.4.2` (instances pin their own; upstream is at 2026.11.0) (MIT, with an `enterprise/` directory under a separate license) |
| **Runner-up** | Keycloak |
| **Role** | [`v1/ansible/optional/sksso`](../../v1/ansible/optional/sksso/README.md) |
| **Last reviewed** | 2026-12-03 |

## What this slot is for

One login for every person and every app in the estate: family, staff and
operators sign in once, with MFA and passkeys, and each app either speaks OIDC
or SAML to the identity provider or sits behind its forward-auth gate. It is
also the portal (app tiles per group) and the place where accounts are
created, disabled and grouped. It replaces per-app passwords and a SaaS
identity provider (Google, Microsoft Entra, Okta).

## What we required

- **Both modes**: a real OIDC/SAML provider for apps that support it, and a
  forward-auth endpoint for Traefik in front of apps that do not.
- **Config as code**: providers, applications and groups created by the role,
  not clicked in a UI (authentik blueprints).
- **Admin UI** that a non-specialist operator can use to add a user.
- **License**: OSI open source for the parts we use; paid tiers called out.
- **Swarm fit**: plain containers and Postgres, no operator or Kubernetes CRDs.
- **Footprint**: comfortable on a small manager node.
- **Upstream health**: active, security releases, supported versions stated.

## Contenders

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| authentik | MIT core; `enterprise/` features under a commercial license | Server plus worker plus Postgres (Redis no longer needed from 2025.10); roughly 1 to 2 GB RAM | OIDC, SAML, LDAP and RADIUS outposts, SCIM, Traefik forward auth via the embedded outpost | Forward auth and full IdP in one; flows and stages are flexible; blueprints as code; good admin UI and user portal | Flow model has a learning curve; only the last two releases get security fixes (2026.8 and 2026.11 today); our framework default `2024.4.2` (2024-05-07) is long out of support and still runs the Redis the current release dropped | **Pick** |
| Keycloak | Apache-2.0 (CNCF incubating) | One JVM plus Postgres; heavier at idle | OIDC, SAML, LDAP/AD federation | The reference open source IdP; Red Hat backed; deepest standards support; large ecosystem | No forward-auth gate (needs oauth2-proxy per app); admin UI is dense; realm config as code needs extra tooling | Runner-up |
| Authelia | Apache-2.0 | One small Go container | Forward auth, OIDC provider | Tiny, fast, excellent forward-auth story, file or LDAP users | No admin UI or user management (users live in a file or an external LDAP); fewer provider features; last release 4.39.28 on 2026-09-17 | Considered: best for a one-operator estate |
| Zitadel | AGPL-3.0 (since v3, 2025-04; Apache-2.0 before) | Go binary plus Postgres | OIDC, SAML, passkeys, multi-tenant | Built for multi-tenant B2B, event-sourced audit trail, strong API | No forward-auth gate; relicensed once already; more SaaS-shaped than estate-shaped | Considered |
| Kanidm | MPL-2.0 | Small Rust server | OIDC, read-only LDAP, RADIUS, Unix login | Security-first design, passkeys, POSIX accounts for hosts | No forward-auth gate and no web admin UI for most tasks (CLI first) | Considered |
| Pocket ID | BSD-2-Clause | One small container | OIDC only, passkeys only | Simplest possible passkey IdP, very active | No passwords, SAML, LDAP or forward auth; small project | Rejected: too narrow for a whole estate |

## Why the pick

1. **Forward auth and an IdP in one product.** Half the apps in this repo
   have no SSO of their own; authentik's embedded outpost gates them through
   `authentik@file` while the other half use native OIDC against the same
   users and groups. Keycloak would need oauth2-proxy beside it.
2. **Blueprints.** The role creates providers, applications, the
   domain-wide forward-auth provider and portal tiles as code.
3. **Usable by a non-specialist.** Adding a family member or a contractor is a
   form, not a realm export.
4. **License fits.** Everything the framework uses is in the MIT core.

Honest weaknesses: the framework default is badly stale (operators must pin a
supported release, and the role should move its default to 2026.11 and drop
Redis). That move is not a tag bump: in our local test 2026.11.0's server
refused to start until `AUTHENTIK_WEB__BASE_URL` was set, which the role does
not render today; authentik is a company-backed open core project, so features can land
in `enterprise/` instead of the core; and it is heavier than Authelia.

## When we would switch

Keycloak, if authentik moves something we depend on (forward auth, blueprints,
LDAP outpost) into the enterprise license, changes the core license, or if a
consumer needs identity brokering or SAML depth authentik lacks. Authelia is
the answer for a tiny estate that only needs forward auth.

## Screenshots

![authentik admin: applications with OIDC and forward-auth providers](img/sksso/authentik-applications.webp)

![authentik user portal with one tile per application](img/sksso/authentik-user-portal.webp)

Our local test instance, `ghcr.io/goauthentik/server:2026.11.0`, sample data
(the current upstream release, newer than the framework default). The admin
list mixes OAuth2/OpenID providers (apps with native SSO) and Proxy providers
(apps gated by forward auth); the portal is what a signed-in user sees.

## Sources

- authentik: <https://github.com/goauthentik/authentik>, license <https://github.com/goauthentik/authentik/blob/main/LICENSE>, releases <https://github.com/goauthentik/authentik/releases> (2026.11.0, 2026-12-03), supported versions <https://docs.goauthentik.io/security/policy/>, Redis removal <https://docs.goauthentik.io/releases/2025.10/>
- Keycloak: <https://github.com/keycloak/keycloak> (26.8.2, 2026-11-05), <https://www.keycloak.org/>
- Authelia: <https://github.com/authelia/authelia> (v4.39.28, 2026-09-17)
- Zitadel: <https://github.com/zitadel/zitadel> (v4.21.0, 2026-12-01), v3 relicense commit <https://github.com/zitadel/zitadel/commits/main/LICENSE>
- Kanidm: <https://github.com/kanidm/kanidm> (v1.12.2, 2026-11-26)
- Pocket ID: <https://github.com/pocket-id/pocket-id> (v2.19.3, 2026-11-15)
