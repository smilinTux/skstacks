# sktailnet

Tailscale on the host: the package from the vendor's apt repository, version
pinned and held, joined to a tailnet by auth key or by a login URL a human
opens. It gives the machine a tailnet address (for private apps, SSH over the
tailnet and host-kind apps) and writes a small facts file the other starter
roles read.

It is NOT a swarm stack and has no container: a host package survives Docker
restarts and Swarm redeploys, and keeps private traffic on the plain path that
preserves the client address. The play installs the package, one converge
script (standard library only), a config with no secret in it, and the facts
file.

This role only provides the tailnet and the facts. Keeping a `private` app off
the public door is the edge's job (skfence, with the `skapp` router rule and
the `skhostfw` anti-spoof rule); see the starter estate design, decision D2. Nothing here changes how an existing estate renders: the role is new and
no other role reads it unless an instance deploys it.

## Start here

1. Make an auth key (a pre-auth key on headscale, or a Tailscale auth key; one
   use, short expiry is enough), put it in the vault file, deploy:

```yaml
# <skstacks_vault_dir>/optional/group_vars/<env>/sktailnet-<env>_vault.yml
sktailnet:
  AUTH_KEY: "<auth key>"
  # LOGIN_SERVER: "https://headscale.example.com"   # a self-hosted control server
```

```bash
ansible-playbook -i envs/<env>/inventory.ini \
  framework/v1/ansible/optional/sktailnet/deploy_sktailnet-<env>.yml \
  --vault-password-file <vault password file>
```

   The play runs on every node of `swarm_managers:swarm_workers`; narrow it
   with `-e sktailnet_hosts=<group or host>`. It is an every-node play (node
   local files under `/etc`, `/usr` and `/var/lib` only).

2. Check: `tailscale status`, and `cat /var/lib/sktailnet/facts.json`.

## Joining the tailnet

| `LOGIN_MODE` | What happens |
|---|---|
| `authkey` (default) | The key from the vault is written to a root-only (0600) file, passed as `tailscale up --auth-key=file:<path>`, and the file is removed as soon as the login is done. The key is never on a command line, never in an environment variable, and `no_log` hides it in Ansible output. The converge script scrubs the key out of anything it prints. |
| `url` | The play starts the login, reads the sign-in address and fails with exactly one line: `SKTAILNET_NEEDS_LOGIN url=<url>`. A human opens the URL (an agent relays it), then runs the play again. `sk-estate` turns that line into exit code 75. |

The key is only written while the node is not logged in. Once the node is
`Running` on the right login server, a later run touches nothing: no `up`, no
key file. A changed setting is applied with `tailscale set` (never a fresh
login). A changed `LOGIN_SERVER` is refused unless the run is given `-e sktailnet_relogin=true`, which logs
out and joins the new server.

## Knobs

Vault map `sktailnet:`; every key is optional except `AUTH_KEY` in `authkey`
mode.

| Key | Default | Meaning |
|---|---|---|
| `VERSION` | `1.104.7` | Installed as `tailscale=<VERSION>` and held (`apt-mark hold`). Must exist in the stable apt repository for the host's distribution and architecture. Never empty, never `latest`. A new value moves the package (a downgrade included) despite the hold. |
| `APT_REPO` | `https://pkgs.tailscale.com/stable` | The vendor repository (https only). The source line is `deb [signed-by=<keyring>] <APT_REPO>/<ubuntu or debian> <codename> main`, and the key is fetched from the same place as `<codename>.noarmor.gpg`. |
| `APT_KEY_FINGERPRINT` | vendor primary key (`2596A99E...5868`) | Fingerprint the fetched signing key must have. The key is fetched on every run and checked with `gpg --show-keys --with-colons`; a mismatch fails the play before anything is trusted, so a rotation is noticed. |
| `LOGIN_MODE` | `authkey` | `authkey` or `url`, above. |
| `AUTH_KEY` | none | Required with `authkey`. No whitespace. |
| `LOGIN_SERVER` | empty | `--login-server`, for a self-hosted control server (headscale). The flag is passed only when this is set. |
| `HOSTNAME` | the host's own short name (`ansible_facts.hostname`) | `--hostname`. Must be one DNS label: not all digits, not `localhost`, no underscores; the play refuses anything else (set `HOSTNAME` explicitly). |
| `ACCEPT_DNS` | `false` | `--accept-dns`. Off so the tailnet never rewrites the host's resolver unasked. |
| `ACCEPT_ROUTES` | `false` | `--accept-routes`. |
| `ADVERTISE_TAGS` | `[]` | `--advertise-tags`, each `tag:<name>`. Tags can only be set at login: changing them on a logged-in node is refused unless a one-run `-e sktailnet_relogin=true`. |
| `SSH` | `false` | `--ssh` (Tailscale SSH). Separate from OpenSSH over the tailnet, which is `skhostfw`'s `SSH_ALLOW_FROM`. |
| (extra var) `sktailnet_relogin` | `false` | NOT a vault key. `-e sktailnet_relogin=true` for ONE run allows a logout and fresh login (changed login server or tags). `authkey` mode only, and it needs a fresh `AUTH_KEY`. A `RELOGIN` key in the vault is refused. See the lockout note below. |
| `SNAT_SUBNET_ROUTES` | `false` | `--snat-subnet-routes`. Tailscale's own default (`true`) masquerades every packet that arrives on `tailscale0`, so a service behind a published port (Traefik in host mode, reached through Docker's DNAT) sees the Docker bridge gateway as the client and a client-IP rule such as skfence's `PRIVATE_CLIENT_CIDRS` never matches: a tailnet peer gets a 404. `false` keeps the peer's real address. It is a node pref that survives a reboot; `tailscale up --reset` would put it back to `true`, so every `up` this role runs names the flag again. `tailscale debug prefs` shows it as `NoSNAT: true`. Set `true` only for a node that relies on masquerade to forward subnet routes. |
| `STATE` | `present` | `absent` logs out, stops the daemon, releases the hold, removes the package, the apt source and key, the config and the facts. |

## Facts file

`/var/lib/sktailnet/facts.json` (mode 0644), rewritten only when it changes:

```json
{
  "backend_state": "Running",
  "dns_name": "web-01.tailnet.example.com",
  "ipv4": "198.51.100.7",
  "ipv6": "2001:db8:100::7",
  "login_server": "https://controlplane.tailscale.com"
}
```

`backend_state` is Tailscale's own (`Running`, `NeedsLogin`, ...). `ipv4` and
`ipv6` are empty strings until the node has an address. `login_server` is the
control server the node is actually logged in to.

## Lockout risk of a relogin

A relogin logs the node out before it logs in again. If the new login then fails
(a used-up single-use key, an expired key, an unreachable control server) the
node is off the tailnet, and on a host whose SSH is tailnet-only (`skhostfw`
`SSH_ALLOW_FROM: tailnet`, the `tailnet` profile) that means you are locked out.
That is why the relogin is a one-run extra var and never a vault key (a vault
key left on would trigger it on the next unrelated edit), why it is refused in
`url` mode, and why you should have a console or a second way in and a fresh,
reusable-for-the-run auth key ready before you use it.

Pass `sktailnet_relogin=true` only ever with `-e` on the command line, never in
`group_vars` or `host_vars`: the play cannot tell those apart from `-e`, and a
value left there makes the relogin sticky again.

## Supported hosts

Ubuntu 24.04 and Debian 13, x86_64 and aarch64 (Tailscale publishes both for
both). Any other OS fails early with a message from `sktailnet-apply check-os`: the
only file written before that check is the script itself.

## Known limits

- A vendor key rotation makes the play fail until `APT_KEY_FINGERPRINT` is
  updated (by design: the new fingerprint must be checked out of band).
- `tailscale up` is given `--reset`. On a node that is not `Running` (first
  login, a relogin, or a node that lost its login) this drops every preference
  the role does not manage, such as `--advertise-routes`, `--exit-node` and
  `--operator`. Settings applied later with `tailscale set` are limited to the
  keys above.
- The login-server, tag and settings comparison reads `tailscale debug prefs`,
  which Tailscale documents as an unstable interface: re-test when bumping
  `VERSION`. A client that does not report a control URL is treated as being on
  Tailscale's own server (`login.tailscale.com` and `controlplane.tailscale.com`
  count as the same server).
- `private` apps trust the whole tailnet, including devices shared in from
  other tailnets. Restrict who may reach this host's 80 and 443 with tailnet
  access rules (see the starter estate design, known limits).

## Tests

`v1/tests/test_sktailnet_apply.py` runs the converge script against a stub
`tailscale` that records its arguments (key never on a command line, login
server flag only when set, the exact url-mode line, facts shape, no re-run of
`up` on a logged-in node). `v1/tests/test_sktailnet_render.py` renders the
playbook through real Ansible and checks the pin, the hold, the apt source and
the refusals. `python v1/tests/render/render_playbooks.py --service sktailnet`
is the render gate.

## More

The full operating procedure, with a diagram, is in [SOP.md](./SOP.md).

## Related

- The starter estate design, section 4.3 (the contract) and decisions D2 and D5
- `skhostfw` (host firewall, tailnet anti-spoof), `skfence` and `skapp` (private routes)
- [v1 service catalog](../../../../docs/v1-service-catalog.md#sktailnet)
