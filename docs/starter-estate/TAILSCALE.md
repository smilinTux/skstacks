# Tailscale for your estate (optional add-on)

**You do not need Tailscale to run a starter estate.** The default setup is the Cloudflare door
alone: your apps and the admin pages (the login page and the Traefik dashboard) are reached
through the Cloudflare tunnel, and everything except the login page sits behind the login gate.
One account, Cloudflare, is enough. See [QUICKSTART.md](./QUICKSTART.md).

## When you want it

Add Tailscale when you want one of these:

- **Private apps.** An app with visibility `private` or `private-sso` answers only to devices on
  your tailnet, and its name is never listed on the Cloudflare tunnel. Without Tailscale such an
  app is refused (adding it, and `up`, stop with exit 65 and say why); use `sso` instead,
  which puts the app behind the login gate.
- **A tailnet-only dashboard.** With Tailscale on, the Traefik dashboard answers only on your
  tailnet, and still behind the login.
- **SSH over the tailnet.** `ssh.tailnet_only: true` closes SSH everywhere except on the
  tailnet. It needs Tailscale.
- **The `tailnet` profile**, where nothing is public at all. Tailscale is always on there.

If none of these matter to you, skip this page.

## Turn it on

- **New estate:** in your answers file, uncomment the `tailscale:` block
  (`templates/config-repo/starter/answers.yml.example` shows it), keep `enabled: true`, and point
  `auth_key_file` at the key file from step 4 below, before you run `init`. If the answers set
  up Tailscale (a key file, `login: url` or `ssh.tailnet_only: true`) but leave out
  `enabled`, `init` stops with exit 65 and asks you to choose: it does not guess.
- **Estate you already built with the Cloudflare door alone:** add the same block to your answers
  file, then run `sk-estate init --answers /root/answers.yml --update` (it stores the key in the
  vault and writes `tailscale.enabled: true` into `estate.yml`), then `sk-estate up --execute`.

Estates built before the Cloudflare door became the default keep Tailscale on: their Tailscale
setting does not change.

The rest of this guide takes you from "I have no Tailscale account" to a file on your machine
that holds an auth key, ready for `sk-estate`. It takes about ten minutes.

If an AI agent is helping you, it cannot do most of this for you. You create the account, sign
in and make the key. The agent never needs your password and never needs to see the key.

## 1. Create the account

1. Go to <https://login.tailscale.com/start> and sign in with an identity provider, for
   example a Google account. Tailscale has no password of its own. Your provider handles the
   password and any two-step check.
2. Finish the short welcome screens. If they ask you to add a device, skip that step. You do
   not need to install anything on your laptop for this guide.

The free Personal plan is for non-commercial use only, so a business estate needs a paid plan.
See <https://tailscale.com/pricing>.

**Use a separate account or tailnet for the estate**, not a personal one that already has your
phone, laptop and other machines on it. Everything on a tailnet can reach everything else
unless access rules say otherwise, and `private` apps trust the whole tailnet (see "What the
kit does not do" in the quickstart). A fresh tailnet holds only what you put in it. A
separate personal sign-in (for example a second Google account) gives you a separate tailnet.
A work address on a company's own domain may instead join that company's existing tailnet,
which step 2 will show.

## 2. Check the Machines page

Open the admin console and select **Machines**. A new tailnet has no machines yet.

If it lists devices you do not recognise, stop. You are probably in a tailnet that is not
yours alone. Do not delete those devices. Sign out and use a different account.

## 3. Generate the auth key

1. In the admin console, open **Keys** (under Settings), then select **Generate auth key**.
   You need the Owner, Admin, IT admin or Network admin role. The account that created the
   tailnet is normally its Owner. You can check your role on the Users page.
2. Fill in the form as below.
3. Select **Generate key**, and copy the key. It is shown once and starts with `tskey-`.

| Option | What it means | Pick for one estate machine |
|---|---|---|
| Description | A label for you. | Anything, for example `estate web-01`. |
| Reusable | A one-off key joins one device, one time. A reusable key can join many devices, and is dangerous if stolen. | **Off** (one-off). `sk-estate` joins one machine, once. |
| Expiry | How long the key can still be used to join, 1 to 90 days. | **1 to 7 days.** Joining takes minutes. A key that is already used does not need to stay valid. |
| Ephemeral | The device is removed from the tailnet soon after it goes offline. | **Off.** A server reboots and has network gaps. An ephemeral node would vanish and you would lose the machine. |
| Pre-approved | Skips manual approval when the tailnet has device approval turned on. | Turn it on only if device approval is enabled for your tailnet (admin console, Settings, Device management). If approval is on and the key is not pre-approved, the machine waits for approval and the `tailnet` step fails. Approve it on the Machines page, then run `sk-estate up --execute --from tailnet`. |
| Tags | Puts tags on the device when it joins. | Leave empty unless you already write access rules that use tags. |

**What the key is used for.** `sk-estate init` stores the key encrypted in the instance vault.
`up` gives it to `tailscale up` only when the machine is not logged in, through a root-only
temporary file that is removed right after. Delete `/root/ts-key` yourself once `init` has run,
and delete the `auth_key_file` line from your answers file too (the vault keeps the key). Put both
back only when you re-join (step 7). After the machine has joined it stays logged in on its own. A
reboot does not need the key again, and neither does a later `sk-estate up`. A fresh key is needed
only if the machine loses its login or you re-join it. That is why a one-off key with a short
expiry is enough.

**The machine's own login expires too.** Separately from the auth key, a device's login (node key)
expires, 180 days by default. When it does, the machine drops off the tailnet. For a server, open
**Machines**, open the menu at the right of the machine and choose **Disable Key Expiry**. Do this
after the machine has joined. The trade-off: with expiry disabled, a stolen copy of the machine's
Tailscale state keeps working until you remove the machine, so do it only for servers you control.
Tagged devices have expiry disabled by default.

## 4. Put the key on the machine

Do not paste the key into a chat, an email or a file you edit in an editor. Use the hidden prompt
in the quickstart: step 1, "Put your secrets in files", has this line, which reads the key without
showing it and without writing it to shell history:

```
read -rs -p "Tailscale auth key: " T; printf %s "$T" > /root/ts-key; unset T; echo
```

Run it in the root shell with `umask 077` set first, exactly as the quickstart shows. Then
`auth_key_file: /root/ts-key` in the uncommented `tailscale:` block of your answers file points
at it. The tool also
accepts `SK_ESTATE_TAILSCALE_AUTH_KEY` in the environment, but use the file: an `export` line
lands in your shell history. See
[QUICKSTART.md](./QUICKSTART.md), step 1.

## 5. Or: no key at all, approve by link

Set `tailscale.login: url` in your answers file and delete the `auth_key_file` line. If you
already ran `init`, apply the change with `sk-estate init --answers /root/answers.yml --update`.
There is then no key to make, store or revoke. `sk-estate up --execute` starts the login, stops
with exit 75 and prints a link. You open it in a browser, signed in to the account from step 1,
approve the machine, and run `sk-estate up --execute` again.

Pick this when you are at the keyboard anyway, or you would rather not handle a secret. Pick
the key when the run is unattended, or someone other than you runs it.

## 6. Check that it worked

After `sk-estate up --execute`, on the machine:

```
tailscale status
```

The machine should be listed and not show "Logged out". The Machines page shows it too. Then:

```
sk-estate doctor --check private.reachable_tailnet
```

It passes when the machine has a tailnet address and your private names answer on it.

## 7. Afterwards

- **The key can expire.** That is fine once the machine has joined. It only matters if you
  must join again, and then you make a new key.
- **If the key leaks**, open **Keys**, find it in the table and select **Revoke**. Revoking
  does not remove machines that already joined with it. A one-off key is revoked automatically
  after use, which is one more reason to prefer it. Also delete `/root/ts-key` from the
  machine once `init` has run, and the `auth_key_file` line from your answers file (the vault
  keeps the key).
- **If the machine is lost, you re-join it, or the key was wrong or used up**, make a new key
  (step 3) and write it with the step 4 command, and put the
  `auth_key_file: /root/ts-key` line back in your answers file. Then store it with
  `sk-estate init --answers /root/answers.yml --update`, because `up` uses the key saved in the
  vault, not the file. Then run `sk-estate up --execute --from tailnet`. Without `--update`,
  `init` refuses the changed key (exit 65).

## 8. Tearing down

`sk-estate down` leaves Tailscale installed and logged in (see "Tear down" in the
quickstart). To remove the machine from your tailnet:

1. On the machine: `sudo tailscale logout`. This disconnects it and expires its login.
2. In the admin console, open **Machines**, open the menu next to the machine, select
   **Remove**, then **Remove machine**.
3. Open **Keys** and revoke any key you made that is still listed.
4. Delete `/root/ts-key` if it is still there.

If you are done with the whole tailnet and made it for the estate, you can delete it in the
admin console settings.

## Turning it off

To go back to the Cloudflare door alone on an estate that has Tailscale on:

1. Change every `private` or `private-sso` app to `public` or `sso`, or remove it with
   `sk-estate app remove NAME`. Without Tailscale (and without your own `private_client_cidrs`
   list) they cannot be enforced, and `preflight` and `up` refuse them (exit 65). If your
   answers set `ssh.tailnet_only: true`, set it to `false`: it needs Tailscale.
2. In your answers file, set `enabled: false` in the `tailscale:` block, then run
   `sk-estate init --answers /root/answers.yml --update`. It writes `tailscale.enabled: false`
   into `estate.yml`. A `tailnet`-profile estate must change profile in the same edit: `init`
   refuses `enabled: false` with `profile: tailnet` (exit 65). Set `profile: tunnel` (which
   also needs `hostnames: flat`) or `profile: direct`. **This makes the estate reachable from
   the internet:** in a `tailnet` estate everything, the login page and the dashboard
   included, answers only on the tailnet. After the switch the login page, the dashboard and
   every `sso` app are reachable from the internet (behind the login), and any app you made
   `public` in step 1 is open to anyone with no login. Check each app's visibility before you
   run step 3.
3. Run `sk-estate up --execute`.

This stops the estate using Tailscale. It does not uninstall Tailscale or log the machine out:
the node stays in your tailnet. To take it out, follow "8. Tearing down" above.

## A self-hosted control server

`tailscale.login_server` exists for the project's own offline lab tests. A self-hosted control
server is not a supported setup for a starter estate: use Tailscale's own service.
