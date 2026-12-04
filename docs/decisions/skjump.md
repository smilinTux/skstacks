# skjump: browser jump host for SSH, RDP and VNC

| | |
|---|---|
| **Status** | `built` |
| **Pick** | Apache Guacamole `1.6.0` (Apache-2.0) |
| **Runner-up** | Warpgate |
| **Role** | [`v1/ansible/optional/skjump`](../../v1/ansible/optional/skjump/README.md) |
| **Last reviewed** | 2026-12-03 |

## What this slot is for

One browser entry point to the consoles of the machines an estate already
reaches: SSH to servers and network gear, RDP to Windows hosts, VNC to
kiosks and lab boxes. Operators use it from any browser, behind the
estate's single sign-on, without a VPN client, an SSH key on the laptop or
anything installed on the target. It replaces ad hoc port forwards, a
shared bastion account, and "which laptop has the right RDP client".

**Not a contender: skrac (MeshCentral).** skrac is the agent-based sibling:
it manages enrolled devices (laptops, desktops in the field, behind any
NAT) through an installed meshagent, with inventory and file transfer.
skjump is agentless and reaches only what the swarm can route to. An
estate can run both; neither replaces the other.

## What we required

- **Agentless**: plain SSH, RDP and VNC to the target; nothing installed
  there. This rules out ShellHub's model and is skrac's job anyway.
- **Browser first**: the whole session in the browser, no native client.
- **License**: OSI open source, no usage caps, no SSO paywall.
- **SSO**: native OIDC against Authentik, with Authentik groups deciding
  who is an admin; a local break-glass login.
- **Protocols**: SSH, RDP and VNC all three.
- **Swarm fit**: plain containers, no host networking or privileges, state
  in a database the framework already backs up (Postgres with a dump
  sidecar).
- **Upstream health**: a governed project with a release history, not a
  single maintainer's beta.
- **Audit**: connection history per user, optional session recording.

## Contenders

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| [Apache Guacamole](https://guacamole.apache.org/) 1.6.0 (2025-06-22) | Apache-2.0 | guacd + Tomcat web app + Postgres (3 containers) | OIDC (implicit flow), SAML, CAS, LDAP, TOTP, Duo | ASF governance, 10+ years in production use, SSH/RDP/VNC/telnet/Kubernetes, recordings with an in-browser player, history per user, groups from the OIDC `groups` claim | Slow release cadence (1.6.0 is 17 months old, 1.6.1 staged), OIDC is implicit flow only, dated UI | **Pick** |
| [Warpgate](https://github.com/warp-tech/warpgate) 0.31.1 (2026-12-01) | Apache-2.0 | one Rust binary, SQLite | OIDC (role mapping, back-channel logout), TOTP | Native clients work through it (transparent SSH, MySQL, Postgres, HTTPS, Kubernetes bastion), browser SSH since 0.24, RDP and VNC with recording since 0.27 | 0.x, fast-moving with breaking changes (0.31 role mapping), browser RDP/VNC only four months old, recent security fixes in the new protocol code | Runner-up |
| [Nexterm](https://github.com/gnmyt/Nexterm) 1.2.3-BETA (2026-11-27) | MIT | one container, SQLite | generic OIDC, LDAP, 2FA | Modern UI, SSH/SFTP/RDP/VNC, recordings, Proxmox and Docker helpers, public demo | Every release tagged BETA ("back up your data regularly"), single-maintainer led | Considered: not yet stable |
| [Teleport Community Edition](https://github.com/gravitational/teleport) 18.11.10 (2026-11-16) | source AGPL-3.0; CE binaries under a commercial community license since v16 (June 2024) | one Go daemon, native `tsh` for most access | GitHub only in CE; OIDC and SAML are Enterprise | Broadest scope (SSH, RDP, Kubernetes, databases, apps), strong audit | CE license limited to organisations under 100 employees and USD 10M revenue; no Authentik SSO without Enterprise | Rejected: license and SSO paywall |
| [ShellHub](https://github.com/shellhub-io/shellhub) 0.32.2 (2026-12-03) | Apache-2.0 (Community) | server, ui, gateway, valkey, postgres (5 containers) | none in Community; SAML is Enterprise | Reaches devices behind NAT (agent dials out) | Agent on every device, SSH only, server-side recording is paid | Rejected: agent-based and SSH only (skrac covers agents) |

## Why the pick

1. **All three protocols, agentless, in the browser, today.** Guacamole has
   done SSH, RDP and VNC through guacd for a decade; Warpgate's browser RDP
   and VNC landed in August 2026.
2. **SSO without a paywall, and admins from groups.** The OpenID extension
   verifies Authentik's id_token itself; a Guacamole group with the same
   name as an Authentik group (`skadmin`, `app-skjump-admins`) carries the
   ADMINISTER permission, so admin rights live in Authentik. Teleport CE and
   ShellHub Community have no OIDC at all.
3. **License and governance.** Apache-2.0 under the Apache Software
   Foundation: no relicensing risk of the kind Teleport went through
   (Apache-2.0 to AGPL source in 2023, commercial CE binaries in 2024).
4. **Swarm fit.** Three plain containers, no privileges; state in Postgres,
   which the framework already runs with a dump sidecar and a major-version
   guard. The schema ships inside the image (`initdb.sh`), so the deploy can
   initialise it and replace the default admin password in one transaction.
5. **Audit.** Per-user connection history, and opt-in recordings that play
   back in the browser (1.6.0 added a key-event search to the player).

The implicit-flow-only OIDC is the main cost: the Authentik provider must
allow the implicit grant and be a public client. The role provisions it
exactly that way (no client secret exists to leak), and the id_token is
still verified against the provider's JWKS.

## When we would switch

To **Warpgate** if any of these happens:

- Guacamole goes another year without a release, or a security fix stalls.
- Warpgate reaches 1.0, or several releases pass without breaking changes,
  and its browser RDP and VNC hold up on real Windows targets.
- A consumer needs native-client access through the same bastion (a plain
  `ssh` or `psql` through the jump host, which Guacamole cannot do).
- Guacamole's OIDC stays implicit-only after Authentik drops or restricts
  the implicit grant.

Nexterm is worth a second look when it leaves beta.

## Screenshots

Our local test instance, `guacamole/guacamole:1.6.0` and `guacamole/guacd:1.6.0`
(the role's pinned digests), local sign-in with a throwaway admin, a
throwaway SSH target on the compose network, sample connections:

![Login form with the "Sign in with: OpenID" link](./img/skjump/login.webp)

![Connection list: SSH, VNC and RDP connections in a group](./img/skjump/home.webp)

![An SSH session in the browser](./img/skjump/ssh-session.webp)

![Connection settings for the SSH connection](./img/skjump/connection-settings.webp)

Nexterm, public demo at <https://demo.nexterm.dev>, captured 2026-12-03:

![Nexterm public demo, server list](./img/skjump/nexterm-demo.webp)

Warpgate, Teleport and ShellHub publish no public demo (Teleport and
ShellHub offer cloud sign-ups only), so none is shown.

## Sources

Checked 2026-12-03.

- Guacamole releases: <https://guacamole.apache.org/releases/>, 1.6.0 notes: <https://guacamole.apache.org/releases/1.6.0/>
- Guacamole OpenID Connect (implicit flow): <https://guacamole.apache.org/doc/gug/openid-auth.html>
- Guacamole Docker image configuration: <https://guacamole.apache.org/doc/gug/guacamole-docker.html>
- Guacamole repos: <https://github.com/apache/guacamole-server>, <https://github.com/apache/guacamole-client>, staged 1.6.1: <https://github.com/apache/guacamole-server/tree/staging/1.6.1>
- Warpgate: <https://github.com/warp-tech/warpgate>, releases <https://github.com/warp-tech/warpgate/releases> (RDP and VNC: <https://github.com/warp-tech/warpgate/releases/tag/v0.27.0>; web SSH: <https://github.com/warp-tech/warpgate/releases/tag/v0.24.0>), SSO docs <https://warpgate.null.page/sso/>
- Nexterm: <https://github.com/gnmyt/Nexterm>, OIDC <https://github.com/gnmyt/Nexterm/blob/main/docs/oidc.md>, install (beta notice) <https://docs.nexterm.dev/installation>
- Teleport license changes: <https://goteleport.com/blog/teleport-oss-switches-to-agpl-v3/>, <https://github.com/gravitational/teleport/discussions/39158>, community license text <https://github.com/gravitational/teleport/blob/master/build.assets/LICENSE-community>, feature matrix <https://goteleport.com/docs/feature-matrix/>
- ShellHub: <https://github.com/shellhub-io/shellhub>, editions <https://docs.shellhub.io/overview/editions>
- Authentik OAuth2 grant types (implicit for `response_type=id_token`): <https://github.com/goauthentik/authentik/blob/main/authentik/common/oauth/constants.py>
