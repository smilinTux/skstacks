# skpatch-hosts: Linux patch dashboard

| | |
|---|---|
| **Status** | `built` |
| **Pick** | linux-update-dashboard `2026.11.6` (AGPL-3.0) |
| **Runner-up** | Semaphore UI running our own Ansible playbooks |
| **Role** | [`v1/ansible/optional/skpatch-hosts`](../../v1/ansible/optional/skpatch-hosts/README.md) |
| **Last reviewed** | 2026-12-03 |

## What this slot is for

The host half of the Remediate step: one page that shows which Linux machines
in an estate have pending package updates, which need a reboot, and which have
gone quiet, and (on hosts that are explicitly armed) applies updates and
reboots on a schedule. Operators use it weekly; [skaegis](./skaegis.md) tells
them why a host matters. It replaces SSH-ing into each box to run `apt
upgrade` and a spreadsheet of what was patched when.

## What we required

- **Agentless**: SSH with a dedicated key and narrow sudo rules, nothing new
  installed on the hosts.
- **Mixed distributions**: APT and DNF at least.
- **Report-only by default**: applying updates is a per-estate opt-in
  (`ALLOW_ACTIONS`), enforced by the provisioning playbook.
- **SSO**: forward auth or OIDC against sksso; read-only roles.
- **Schedules and notifications** as configuration, not clicks.
- **Footprint**: one small container; no database server.
- **License**: OSI open source.

## Contenders

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| linux-update-dashboard | AGPL-3.0 | One Node.js container, SQLite | Native OIDC with group-to-role mapping; works behind forward auth | Purpose-built: APT, DNF, YUM, Pacman, APK, Flatpak, Snap; reboot-needed and service-restart detection; cron schedules; ntfy, Gotify, Telegram, MQTT, email, webhook; API tokens | Young project (created 2026-02) with essentially one maintainer; frequent calendar-versioned releases (2026.12.1 already out) mean frequent bumps; holds an SSH credential for every host, so it is a high-value target | **Pick** |
| Semaphore UI + Ansible | MIT (Semaphore has a paid Pro edition) | One Go container plus a DB | OIDC and LDAP | Runs the playbooks we already write; full audit of every run; any task, not only updates | No update inventory view: you build "what is pending" yourself from playbook output | Runner-up |
| Ansible only (cron or CI) | GPL-3.0 | Nothing to host | n/a | Zero new software; fully code-reviewed | No dashboard, no history except logs; a missed run is invisible | Considered: the fallback the role's provisioning already uses |
| Foreman with Katello | GPL-3.0 / GPL-2.0 | Heavy: Rails app, Postgres, Pulp, Candlepin | LDAP, OIDC via Keycloak | Content views, repository mirroring, errata, provisioning; Foreman 5.0.2 (2026-11-25) | Built for the RHEL family; Debian support is partial; a large system to run for a patch view | Rejected: footprint and distribution fit |
| Uyuni | GPL-2.0 | Podman-deployed server container plus proxies, Salt | LDAP, SAML | SUSE-backed, Salt-driven, CVE audit, multi-distribution; rolling releases (2026.08) | Expects Podman via `mgradm`, not Swarm; heavy; operating it is a job on its own | Rejected: does not fit Swarm |
| Ansible AWX | Apache-2.0 | Kubernetes operator only | LDAP, SAML, OIDC | Red Hat's upstream for Ansible Automation Platform | No release since 24.6.1 (2024-07-02) while a refactor runs; Kubernetes only | Rejected: paused upstream |

## Why the pick

1. **It is exactly the job.** Pending updates, reboots and package managers
   across a mixed fleet on one page, with no agent and no database server.
2. **Safe by default.** The role ships report-only; actions need a per-estate
   opt-in enforced on the hosts' sudo rules.
3. **SSO and notifications built in**, all as vault configuration.
4. **Small.** One container with SQLite next to the rest of the stack.

Honest weaknesses: the bus factor is one, the project is ten months old, and
it concentrates SSH access to every host in one web app. The role mitigates
the last one (dedicated key, narrow sudo, SSO in front), not the first two.

## When we would switch

Semaphore UI with our playbooks, if the upstream goes quiet for three months,
changes license, or ships a security problem that is not fixed quickly. Uyuni
or Foreman only for an estate that already runs Podman or wants repository
mirroring and errata management.

## Screenshots

![linux-update-dashboard overview with two sample systems](img/skpatch-hosts/linux-update-dashboard.webp)

Our local test instance, `ghcr.io/theduffman85/linux-update-dashboard:2026.11.6`, sample data: two throwaway Alpine containers reached over SSH as targets.

## Sources

- linux-update-dashboard: <https://github.com/TheDuffman85/linux-update-dashboard>, license <https://github.com/TheDuffman85/linux-update-dashboard/blob/main/LICENSE>, releases <https://github.com/TheDuffman85/linux-update-dashboard/releases> (2026.12.1, 2026-12-01)
- Semaphore UI: <https://github.com/semaphoreui/semaphore> (v2.20.23, 2026-11-10)
- Foreman: <https://github.com/theforeman/foreman> (tag 5.0.2, 2026-11-25); Katello: <https://github.com/Katello/katello> (4.20.1)
- Uyuni: <https://www.uyuni-project.org/doc/2026.08/release-notes-uyuni-server.html>, <https://github.com/uyuni-project/uyuni>
- AWX: <https://github.com/ansible/awx> (24.6.1, 2024-07-02), status <https://forum.ansible.com/t/awx-modernization-moving-forward/45134>
