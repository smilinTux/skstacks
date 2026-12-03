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
login). A changed `LOGIN_SERVER` is refused unless `RELOGIN: true`, which logs
out and joins the new server.

## Knobs

Vault map `sktailnet:`; every key is optional except `AUTH_KEY` in `authkey`
mode.

| Key | Default | Meaning |
|---|---|---|
| `VERSION` | `1.104.7` | Installed as `tailscale=<VERSION>` and held (`apt-mark hold`). Must exist in the stable apt repository for the host's distribution and architecture. Never empty, never `latest`. A new value moves the package (a downgrade included) despite the hold. |
| `APT_REPO` | `https://pkgs.tailscale.com/stable` | The vendor repository (https only). The source line is `deb [signed-by=<keyring>] <APT_REPO>/<ubuntu or debian> <codename> main`, and the key is fetched from the same place as `<codename>.noarmor.gpg`. |
| `LOGIN_MODE` | `authkey` | `authkey` or `url`, above. |
| `AUTH_KEY` | none | Required with `authkey`. No whitespace. |
| `LOGIN_SERVER` | empty | `--login-server`, for a self-hosted control server (headscale). The flag is passed only when this is set. |
| `HOSTNAME` | first label of the inventory hostname | `--hostname`, one DNS label. |
| `ACCEPT_DNS` | `false` | `--accept-dns`. Off so the tailnet never rewrites the host's resolver unasked. |
| `ACCEPT_ROUTES` | `false` | `--accept-routes`. |
| `ADVERTISE_TAGS` | `[]` | `--advertise-tags`, each `tag:<name>`. |
| `SSH` | `false` | `--ssh` (Tailscale SSH). Separate from OpenSSH over the tailnet, which is `skhostfw`'s `SSH_ALLOW_FROM`. |
| `RELOGIN` | `false` | Allow a logout and fresh login when the login server changed. |
| `STATE` | `present` | `absent` logs out, stops the daemon, releases the hold, removes the package, the apt source and key, the config and the facts. |

## Facts file

`/var/lib/sktailnet/facts.json` (mode 0644), rewritten only when it changes:

```json
{
  "backend_state": "Running",
  "dns_name": "web-01.tailnet.example.com",
  "ipv4": "100.64.0.7",
  "ipv6": "fd7a:115c:a1e0::7",
  "login_server": "https://controlplane.tailscale.com"
}
```

`backend_state` is Tailscale's own (`Running`, `NeedsLogin`, ...). `ipv4` and
`ipv6` are empty strings until the node has an address. `login_server` is the
control server the node is actually logged in to.

## Supported hosts

Ubuntu 24.04 and Debian 13, x86_64 and aarch64 (Tailscale publishes both for
both). Any other OS fails early with a message from `sktailnet-apply check-os`,
before anything is installed.

## Known limits

- The apt signing key is fetched over TLS from the vendor and trusted on first
  use; it is not compared with a fingerprint kept in this repository.
- `tailscale up` is given `--reset`, so any Tailscale preference this role does
  not manage goes back to its default on a (re)login. Settings applied later
  with `tailscale set` are limited to the keys above.
- The login-server comparison reads `tailscale debug prefs`. A client that does
  not report a control URL is treated as being on Tailscale's own server.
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

## Related

- The starter estate design, section 4.3 (the contract) and decisions D2 and D5
- `skhostfw` (host firewall, tailnet anti-spoof), `skfence` and `skapp` (private routes)
- [v1 service catalog](../../../../docs/v1-service-catalog.md#sktailnet)
