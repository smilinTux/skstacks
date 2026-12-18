# Starter profile (single host)

Reference files for the starter estate: one machine, a Cloudflare Tunnel as the
door, the SSO gate on the edge, your own apps. Tailscale is an optional add-on
(private apps, a tailnet-only dashboard, SSH over the tailnet). `sk-estate init`
generates the instance from these shapes; hand-built estates can copy them.
Nothing here is a real value: example.com, 192.0.2.x and fake tokens only.

| File | What it is |
|---|---|
| `estate.yml.example` | the settings file, schema 1, every key with its default |
| `answers.yml.example` | the answers for `sk-estate init --answers` (secrets come from files or env) |
| `hosts.example` | the single-host inventory (`ansible_connection=local`) |
| `apps/hello.yml.example` | the sample app (`traefik/whoami`, pinned by tag and digest) |
| `secrets.vault-example.yml` | plaintext shape of `secrets.vault.yml` (two separate Cloudflare tokens) |
| `vault-examples/<role>-prod.vault-example.yml` | plaintext shape of each generated role vault |

The vault examples are deliberately not named `*_vault.yml.example`: that name
makes the template drift job demand an encrypted sibling in the published repo.
The multi-node layout under `v1/` is unchanged.

Default setup: the Cloudflare door alone. `answers.yml.example` keeps its
`tailscale:` block commented out, so `init` writes `tailscale.enabled: false`;
uncomment the block to add Tailscale (docs/starter-estate/TAILSCALE.md).
Estates made before this default keep their setting.

Rules the settings file follows: `tunnel` requires `hostnames: flat`;
`tailnet` requires `tailscale.enabled: true` and `firewall.enabled: true`;
`ssh.tailnet_only` requires Tailscale; `direct` needs a `public_address`.
