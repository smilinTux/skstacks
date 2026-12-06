# Tailscale for your estate: from no account to an auth key file

This guide takes you from "I have no Tailscale account" to a file on your machine that holds an
auth key, ready for `sk-estate`. It takes about ten minutes. You need it for the `tailnet`
profile, and for `tunnel` unless you turn Tailscale off. If you use your own headscale server,
read "Your own headscale server" at the end instead.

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
`tailscale.auth_key_file: /root/ts-key` in your answers file points at it. The tool also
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

## Your own headscale server

Instead of Tailscale's service you can run headscale. Set `tailscale.login_server` to its
address, for example `https://headscale.example.com`, and make a pre-auth key on that server
rather than an auth key in the Tailscale console. The rest of this guide applies, except for
steps 1 to 3. The details are in `v1/ansible/optional/sktailnet/README.md`.
