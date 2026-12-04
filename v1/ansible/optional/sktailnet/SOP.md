# sktailnet: Standard Operating Procedure

Tailscale on the host: a pinned, held package from the vendor apt repository, joined to a tailnet by auth key or by a login URL, with a facts file for the other starter roles. The README is the hub (knobs, vault contract); this file is how to operate it in full.

## 1. Overview

**Purpose.** Give a node a tailnet address and publish `/var/lib/sktailnet/facts.json` so private apps, the host firewall and `sk-estate` can read the state without calling Tailscale themselves.

**Scope.** The `tailscale` package (version pinned and held), its apt source and signing key, `/etc/sktailnet/config.json`, the converge script `/usr/local/sbin/sktailnet-apply`, the facts file.

**Not in scope.** Enforcing `private` at the edge (skfence, skapp), the host firewall (skhostfw), tailnet access rules (the tailnet owner), DNS names for private apps.

**Trust.** The role trusts one signing key by fingerprint (`APT_KEY_FINGERPRINT`), the tailnet it is pointed at, and the auth key it is given, which it handles as a file and never as an argument.

## 2. Architecture

```mermaid
flowchart TD
    vault[("vault: sktailnet map")] --> play["deploy_sktailnet-ENV.yml<br/>(every node, become)"]
    play -->|"1 check-os"| script["sktailnet-apply"]
    play -->|"2 fetch key, compare fingerprint"| apt["apt source + keyring<br/>tailscale=VERSION, held"]
    play -->|"3 state"| script
    play -->|"4 auth key file 0600, only if login-needed"| script
    script -->|"status, debug prefs, up, set, logout"| ts["tailscaled"]
    ts -->|"auth key file, or login URL"| ctl["control server<br/>(Tailscale or headscale)"]
    script -->|"atomic write 0644"| facts[("/var/lib/sktailnet/facts.json")]
    facts --> others["skhostfw, skapp, sk-estate"]
    play -->|"always: remove auth key file"| play
```

Decision table of `sktailnet-apply apply`:

| Daemon state | Action |
|---|---|
| Running, same login server, same tags | settings drift: `tailscale set`; otherwise nothing |
| Running, other login server or other tags | refused unless the run has `-e sktailnet_relogin=true`, then `logout` and a fresh login |
| Not running, `authkey` | `tailscale up --reset --auth-key=file:<path>`, key file removed |
| Not running, `url`, login pending | print `SKTAILNET_NEEDS_LOGIN url=<url>`, exit 75 (play fails with that line) |
| Not running, `url`, none pending | `tailscale up --reset --timeout=10s`, then as above |

## 3. Build

The script is plain Python 3 (standard library), no build step. The playbook triad `deploy_sktailnet-{dev,staging,prod}.yml` is identical apart from `env`; change prod, then regenerate dev and staging (a test enforces it).

## 4. Test

```bash
python -m pytest -q v1/tests/test_sktailnet_apply.py v1/tests/test_sktailnet_render.py
python v1/tests/render/render_playbooks.py --service sktailnet
```

`test_sktailnet_apply.py` drives the script against a stub `tailscale` that knows only the real flags of each subcommand and exits 2 on anything else. Lab proofs against headscale are listed in the PR that introduced the role.

## 5. Release / Deploy

```bash
ansible-playbook -i envs/<env>/inventory.ini \
  framework/v1/ansible/optional/sktailnet/deploy_sktailnet-<env>.yml \
  --vault-password-file <file> [-e sktailnet_hosts=<group or host>]
```

Bumping `VERSION`: the new value must exist in the stable repository for the distribution and architecture; the play moves the held package. Rotation of the vendor key: verify the new fingerprint out of band, set `APT_KEY_FINGERPRINT`, redeploy. Removal: `STATE: absent`, run twice to see it settle.

## 6. Configuration / Usage

See the README knob table. Two points that bite:

- `ADVERTISE_TAGS` can only be set at login. Changing it on a logged-in node needs a one-run `-e sktailnet_relogin=true` (logout, then a fresh login that needs a new auth key).
- `ACCEPT_DNS` stays `false` unless you want the tailnet to manage the host's resolver.

**Lockout risk of a relogin.** A relogin logs out first. If the new login fails (spent single-use key, expired key, control server unreachable) the node is off the tailnet; with SSH limited to the tailnet that locks you out. Therefore: relogin is a one-run extra var, never a vault key (a `RELOGIN` key in the vault is refused); it is refused in `url` mode; have console access and a fresh auth key before you run it, and run it on one node at a time.

## 7. API / Reference

Facts file `/var/lib/sktailnet/facts.json` (0644): `backend_state`, `ipv4`, `ipv6`, `dns_name`, `login_server`. Failure line: `SKTAILNET_NEEDS_LOGIN url=<url>`. Script exit codes: 0 ok, 75 a human must sign in, 1 failure (`SKTAILNET_ERROR ...` on stderr).

## 8. Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `does not have the pinned fingerprint` | The vendor rotated its key, or a download was tampered with. Verify out of band, then set `APT_KEY_FINGERPRINT`. |
| `sktailnet supports Ubuntu 24.04 and Debian 13` | Unsupported OS or CPU. Exclude the host. |
| `logged in to X but LOGIN_SERVER is Y` | Pass `-e sktailnet_relogin=true` for one run with a fresh auth key. |
| `ADVERTISE_TAGS changed` | Same: tags need a fresh login. |
| `tailscale up did not reach Running` | Expired or used-up auth key, or the control server is unreachable. |
| `SKTAILNET_NEEDS_LOGIN url=...` | Open the URL, approve the node, run the play again. |
| `/etc/sktailnet/authkey` exists after a run | It must not: the play removes it in an `always` section. Investigate an interrupted run and delete it. |

## 9. Maturity and version reference

New, opt-in, lab-gated (see the PR). Pinned package `tailscale` 1.104.7 (confirmed in the stable index for Ubuntu noble and Debian trixie on amd64 and arm64). The script reads `tailscale debug prefs`, which Tailscale documents as an unstable interface: re-test it when bumping `VERSION`.
