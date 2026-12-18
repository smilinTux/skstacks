# Starter Estate quickstart

One machine, one domain, a login gate in front of your apps, and a way to add your
own. This page takes you from a blank server to a working estate and tells you what to do
when a step fails. It assumes you have never seen this repository.

If you are an AI agent doing this for someone, read the "Starter Estate: agent runbook"
section of [AGENTS.md](../../AGENTS.md) first. It lists what to ask the human and what you
must never do.

Status, stated plainly: the kit is new. Its pieces are tested one by one and in a lab
against stand-ins, but a run from a blank machine against a live Cloudflare zone (with or
without the Tailscale add-on) is not recorded yet. Expect rough edges and read "What the kit does not do" below
before you trust it with anything you cannot rebuild.

## Requirements

One machine, as measured in the lab on one virtual machine (Ubuntu 24.04, x86_64, 4 CPUs,
5.8 GiB of RAM). `sk-estate preflight` checks the same numbers: it warns below the
recommended value and refuses below the minimum.

| | Minimum (preflight refuses below) | Recommended (preflight warns below) |
|---|---|---|
| CPUs | 2 | 4 |
| RAM, GiB | 3 | 3.5 |
| Free disk on `/var/data`, GiB | 10 | 20 |

- **RAM** is the total the kernel reports, which is a little under the size a hosting plan
  advertises, so the warning sits at 3.5 GiB and a machine sold as 4 GiB normally passes. A
  machine sold as 3 GiB usually shows about 2.9 GiB and is refused. Buy at least 4 GiB for the
  starter estate alone, and 8 GiB once you add apps of your own (see
  [REQUIREMENTS.md](./REQUIREMENTS.md)). The warning does not stop anything.
- **Disk:** the starter estate itself takes about 5 GiB (Docker 4.9 to 5.0 GiB, `/var/data`
  92 MiB, after the first `up`). The free-disk figures leave room for image updates and growth.
  Preflight checks the filesystem that will hold `/var/data` (on a blank machine, the nearest
  existing parent directory). Docker's own data goes to `/var/lib/docker`, so keep both on a
  disk with the free space above.
- **Architecture:** `x86_64` or `aarch64` (the tool's check). The lab ran `x86_64` only.
- **Operating system:** Ubuntu 24.04 LTS or Debian 13 (the tool's check, with Python 3.12 or
  newer, which both ship). The lab ran Ubuntu 24.04 only.
- **Time to healthy:** the first `up --execute` took 679 s and 742 s (about 11 to 12.5 minutes)
  from a blank OS to every service healthy, including the image pulls and the host packages
  `up` installs. That excludes creating the machine and `init`. Your network speed changes it.
- **Not measured:** any machine below 4 CPUs or 5.8 GiB, `aarch64`, Debian 13, the real
  Cloudflare connector (the lab used a stand-in for it), and growth over
  days or weeks. The minimums are guard rails with headroom over the measured peak, not
  measured machines.

The per-service numbers, what the example apps cost and what was not measured are in
[REQUIREMENTS.md](./REQUIREMENTS.md).

## What you get

- Traefik as the front door (TLS certificates, one hostname per service).
- CrowdSec watching the door (the shield).
- Authentik as the login gate (the "sso" visibility).
- A host firewall that closes everything you did not ask to open.
- A way in: a Cloudflare Tunnel by default (no open ports needed, the admin pages behind the
  login). Other setups: your own Tailscale network (nothing public), or a plain public address.
- A sample app, `hello`, behind the login, and a command to add your own.

It all runs on a single Docker Swarm node. There is no high availability, and no backup until you
turn one on (see "Back up the estate" and the limits below).

## What you need

The short version: **a machine, a domain on Cloudflare and two Cloudflare tokens.** That is one
account. Tailscale is an optional add-on (see the end of this section).

**A machine.**

- Ubuntu 24.04 LTS or Debian 13, x86_64 or aarch64. Debian 12 and 32-bit ARM do not work.
- Root access (`sudo`). Every `sk-estate` command must run as root.
- A machine you can afford to rebuild. The tool installs Docker, turns on Swarm and loads
  firewall rules. Do not run it on a machine that already hosts other Docker workloads.
- Size: see "Requirements" above.
- Free ports 80, 443 and 8082, and outbound HTTPS to Docker Hub, ghcr.io, download.docker.com,
  github.com, pypi.org, files.pythonhosted.org, galaxy.ansible.com (and the download host it redirects to), api.cloudflare.com,
  Let's Encrypt and, with the Tailscale add-on, Tailscale's servers.
- A correct clock (the tool checks that it is synchronised).
- With the Tailscale add-on, a container (LXC) needs `/dev/net/tun`; a full virtual machine is simpler.
- Git, `python3-venv` and `python3-yaml`:

  ```
  sudo apt-get install -y git python3-venv python3-yaml
  ```

**A domain whose DNS is on Cloudflare.** A free Cloudflare account is enough. You need the
domain's zone there in all three profiles: Cloudflare is where the certificates are proven
and where the estate's DNS records live. Use a domain dedicated to this estate (the login
cookie covers the whole domain).

**Two Cloudflare API tokens.** How to make them is the next section. Two on purpose: the
public-facing edge only ever holds the weaker one.

**An email address** for certificate notices, and one for the first login.

**Tailscale: optional.** You do not need it for the default setup. Add it for `private` apps,
a dashboard reachable only from your tailnet, or SSH over the tailnet; the `tailnet` profile
always uses it. [TAILSCALE.md](./TAILSCALE.md) says when you want it and walks you from sign-up
to the key file.

## Create your Cloudflare tokens

Do this once, in the Cloudflare dashboard, signed in to the account that holds your domain. The
steps follow the dashboard as it looked in December 2026; names of buttons can move.

| Token | Permissions | Limit it to |
|---|---|---|
| API token | Account / Cloudflare Tunnel / Edit, Zone / DNS / Edit, Zone / Zone / Read | your account and your one zone |
| ACME token | Zone / DNS / Edit, Zone / Zone / Read, and nothing else | your one zone |

The two must be different tokens (`preflight` refuses the same token twice). The first can be
left without the Tunnel permission in the `direct` and `tailnet` profiles, which do not use a
tunnel.

**Token 1, the API token (tunnel and DNS):**

1. Sign in at `https://dash.cloudflare.com`.
2. Open the profile icon (top right), then **My Profile**, **API Tokens**, **Create Token**.
3. Name it, for example `estate api`.
4. Under the policies, choose **Start from scratch** (custom), then **Start with a Zone policy**.
5. Change **All zones** to **Specific zone** and pick your domain, for example `example.com`.
6. Under **DNS & Zones**, tick **DNS: Edit** and **Zone: Read**.
7. Select **Add new policy**, then **Add new Account policy**, and change **All accounts** to
   your account.
8. Search for `Tunnel` and tick **Cloudflare Tunnel: Edit**.
9. Pick an expiry. A test can use a week; a real estate needs a longer one, or a reminder to
   make a new token before it runs out. Leave **Client IP address filtering** empty.
10. Select **Continue to summary**. It must show exactly two blocks: your domain with DNS Edit
    and Zone Read, and your account with Cloudflare Tunnel Edit.
11. Select **Create Token** and copy it. Cloudflare shows it only once. Keep it in your password
    manager until step 1 below puts it in a file.

**Token 2, the ACME token (DNS only, for certificates):** the same steps, named for example
`estate acme`, with only the zone policy (DNS Edit and Zone Read on your one domain). No account
policy and no Tunnel permission. This is the token the public-facing edge holds: if it ever
leaks, it can change DNS records in one zone and nothing else.

**An AI agent cannot make these tokens for you through Cloudflare's API.** Cloudflare refuses a
token-creating API call made with a dashboard login (an HTTP 403 challenge). Either you click
through the steps above, or an agent that can drive your own browser does the clicks while you
are signed in. Never paste a token into a chat. To check a token works without showing it to
anyone, `sk-estate preflight` (step 4) asks Cloudflare read-only questions with both.

## Pick a profile

Most people keep the default, `tunnel`, and do not need Tailscale. The other two are other setups.

| Profile | Who can reach your apps | What you need | Pick it when |
|---|---|---|---|
| `tunnel` (default) | Anyone on the internet, through Cloudflare. No port is opened to the world. The admin pages sit behind the login. | Cloudflare zone and tokens. Tailscale is an optional add-on (off unless you turn it on; needed for `private` apps, a tailnet-only dashboard and SSH over the tailnet). | The machine is at home or behind NAT, or you do not want to open ports. |
| `tailnet` | Only devices on your Tailscale network. Nothing is public. | Cloudflare zone and tokens (for certificates and DNS records), a Tailscale auth key. | The estate is for you and your team only. |
| `direct` | Anyone, straight to the machine's public address. | Cloudflare zone and tokens, a public IP address. Tailscale optional. | The machine has a public address and you accept the exposure. |

Every app gets a visibility. The default is `sso`.

| Visibility | Who gets in |
|---|---|
| `sso` | People who log in with the gate, and are in the admin group (see the limits). |
| `public` | Anyone, no login. |
| `private` | Only devices on your tailnet (needs Tailscale; refused without it). |
| `private-sso` | Tailnet devices that also log in (needs Tailscale; refused without it). |

Two things to know about profiles. In `tunnel`, a `private` name is never listed on the
tunnel: it resolves to your tailnet address and nothing else. In `tailnet`, the login page
itself is private only because of DNS and the firewall, which is why the firewall cannot be
turned off there.

## The steps

Get the code at a release tag that contains `tools/sk-estate`. The kit is new: if the newest
release tag has no `tools/sk-estate` yet, it is not released and you should wait for one.

```
git clone --branch skstacks-vX.Y.Z https://github.com/smilinTux/skstacks.git
cd skstacks
```

Replace `skstacks-vX.Y.Z` with the release tag: the newest `skstacks-v` tag on the
repository's Tags page on GitHub, or the one line this prints:

```
git ls-remote --tags --refs --sort=-v:refname https://github.com/smilinTux/skstacks.git 'skstacks-v*' | head -1
```

(plain `git ls-remote --tags` sorts the tags as text, so its last line is not the newest).
Run everything below from this directory,
with `sudo`. In this page `sk-estate` means `sudo tools/sk-estate`; run it by that path
(do not copy or symlink the script elsewhere, it finds its code next to itself).

### 1. Put your secrets in files

Secrets never go on a command line, in chat or in the answers file. Each one lives in a file
only root can read. Do not paste the blocks below all at once: a pasted `sudo -i` or `read`
swallows the lines after it. Run each block on its own, and type or paste one line at a time.
The `read` lines take the value hidden (nothing shows as you type) and keep it out of your
shell history.

First, on its own, become root:

```
sudo -i
```

Then, one line at a time:

```
umask 077
```

```
read -rs -p "Cloudflare API token: " T; printf %s "$T" > /root/cf-token; unset T; echo
```

```
read -rs -p "Cloudflare ACME token: " T; printf %s "$T" > /root/cf-acme; unset T; echo
```

Only with the Tailscale add-on (or the `tailnet` profile):

```
read -rs -p "Tailscale auth key: " T; printf %s "$T" > /root/ts-key; unset T; echo
```

When done, leave the root shell:

```
exit
```

Skip the Tailscale line in the default setup. The tool also reads
`SK_ESTATE_CLOUDFLARE_API_TOKEN`, `SK_ESTATE_CLOUDFLARE_ACME_TOKEN`,
`SK_ESTATE_CLOUDFLARE_TUNNEL_TOKEN` and `SK_ESTATE_TAILSCALE_AUTH_KEY` from the environment
as an alternative, but note that `sudo` drops variables by default.

### 2. Write your answers

Copy the example and edit it:

```
sudo cp templates/config-repo/starter/answers.yml.example /root/answers.yml
sudo nano /root/answers.yml
```

The keys you will change: `domain` (your zone, for example `example.com`), `cluster_name`,
`profile` (`tunnel`, `tailnet` or `direct`), `acme_email`, `sso.admin_email`, and the
`*_file` paths pointing at the files from step 1, so that they read:

```yaml
cloudflare:
  api_token_file: /root/cf-token
  acme_token_file: /root/cf-acme
```

The example file is the Cloudflare door alone: its `tailscale:` block is commented out, and
without it Tailscale stays off (`init` writes `tailscale.enabled: false` into `estate.yml`). To
add Tailscale, uncomment that block and see [TAILSCALE.md](./TAILSCALE.md); the `tailnet`
profile needs it uncommented too, for the key file. A `*_file` path to a file that does not
exist exits 65. For `direct`, set `public_address.ipv4` to
your address or `auto`. An inline secret in this file is refused. Leave `sample_app: true`
to get the `hello` app.

You can skip the file: `sudo tools/sk-estate init` on a terminal asks the main questions and
reads the secrets hidden.

### 3. Create the instance: `init`

```
sk-estate init --answers /root/answers.yml
```

What it does: creates the instance directory (`/srv/estate` by default, root only, a git
repository) with your settings file `estate.yml`, an `apps/` folder, an encrypted
`secrets.vault.yml`, the generated inventory and role files, and the framework pinned as a
submodule. It builds the tool's own Python environment there. It generates the first admin's
password, the database password and the other secrets, and it never shows them. It does not
touch the rest of the machine.

It downloads Python packages (timing not yet measured). Safe to run again with the same
answers. Different answers need `--update`.

Important: it writes the vault password to `/etc/sk-estate/<cluster_name>.vault-pass`. Copy
that file somewhere safe now. Without it nothing in `secrets.vault.yml` can be read again.

To use another directory, add `--instance DIR` to every command, or set
`SK_ESTATE_INSTANCE`.

### 3a. Choose the host names (optional, before the first `up`)

The estate serves three names by default: `sso.<your domain>` (the login), `traefik.<your
domain>` (the dashboard) and `hello.<your domain>` (the sample app). With `hostnames: cluster`
(allowed in the `tailnet` and `direct` profiles) each name is `<label>.<cluster name>.<your
domain>` instead. If one of them is
already used in your zone, or you want other names, change them now, before `preflight`
and `up`. Each is one DNS label:

- the login: `sso.label` in `/srv/estate/estate.yml` (add `label: login` under `sso:`; the
  example file does not show this key);
- the dashboard: `dashboard.label` in the same file;
- the sample app: `hostname:` in `/srv/estate/apps/hello.yml`.

The login and dashboard labels must differ, and the login label may not be `traefik`, `www`,
`capauth` or a role name (`preflight` names the clash, exit 65). `preflight` then checks the new names in
Cloudflare. The dry run of `up` may still show the default names on the removed (`-`) lines
of its diff: that is the file `init` wrote, and `up` rewrites it.

### 4. Check the machine and your tokens: `preflight`

```
sk-estate preflight
```

Read only. It checks the OS, size, free ports, clock, network access, address clashes with
Docker's ranges, and, asking Cloudflare read-only questions, that both tokens work, that the
zone exists and that none of the names the estate will use already have a record. Each check
ends `pass`, `warn` or `fail`; a `fail` stops you and the line says what to fix (not yet
measured: how long it takes).

### 5. See the plan: `up` (dry run)

```
sk-estate up
```

Without `--execute` nothing is built. It reads the machine, shows what it would do and
writes a masked diff of the generated files under `.sk-estate/runs/`. Read it once.

### 6. Build it: `up --execute`

```
sk-estate up --execute
```

This is the long step. It runs, and checks after each one, these stages in order: the
preflight again, the host packages, the tool's Ansible environment, the generated files,
Docker, Swarm, the data folders, Tailscale (skipped when it is off), the host firewall, the edge (Traefik), the shield
(CrowdSec), the gate (Authentik), the first admin, the edge again with the shield on, the
door (the tunnel and DNS records), your apps and a final check.

Time: it pulls several container images and starts a database, so expect it to be the
longest step: about 11 to 12.5 minutes on the lab machine (see "Requirements"). It prints progress as it
goes and writes each stage's full output to `.sk-estate/runs/<time>-up/<step>.log`.

Things to know while it runs:

- **It is resumable.** If it stops or you stop it, run the same command again. Finished
  stages are skipped.
- **Tailscale login (add-on only).** With `tailscale.login: authkey` it joins by itself. In `url` mode it
  stops with exit 75 and prints a link: open it in a browser, approve the machine, then run
  `sk-estate up --execute` again.
- **The firewall and your SSH session.** The firewall stage refuses to run if the rules
  would cut the connection you are using. `--console` only changes anything when
  `ssh.tailnet_only` is set and no SSH session can be found (you are on the machine's own
  console): it tells the tool you can still reach the machine. Do not add it otherwise.
- **One run at a time.** A second run exits 75.

### 7. Check it: `doctor`

```
sk-estate doctor
```

It tries to prove the estate is closed and healthy, from inside and from outside: services
at full strength, images pinned, certificates valid, the login gate really stopping
strangers, private names refused, nothing listening that should not, the firewall loaded,
secrets with the right permissions. Exit 0 means no check failed. Warnings are allowed;
read them. `backups.status` reports a warning (or a failure when the nightly dump is missing or
stale) until you set up backups; with backups on, `backups.last` shows how old the newest one is. In `direct` expect three warnings: backups, the
ban check (it needs `--ban-public-address`, see below) and `ssh.exposure` (SSH is reachable
from the internet unless `ssh.tailnet_only` is set). Without Tailscale,
`private.reachable_tailnet` and `private.refused_from_tunnel` report `skip` (no name is
private), which is expected.

`sso.bootstrap_retired` asks the local SSO API (127.0.0.1, pinned, certificate always verified,
never `-k`) whether the bootstrap token object still exists. By default it trusts the system CA
store. If the edge certificate comes from an internal or staging CA, set `tls.ca_bundle` in
`estate.yml` to the absolute path of that CA bundle on the estate host (the file may be missing
when you validate); doctor then passes it to curl as `--cacert`. Unset, a certificate the system
store does not know leaves the check SKIPPED with a hint. Set but the file is missing or
unreadable, or the edge certificate does not verify against it: the check FAILS and names
`tls.ca_bundle`; a bootstrap secret still in the service specs is reported in the same result.

If you do not want it to contact Cloudflare or your public names, add `--no-outside`.
One check waits for the shield to pick up a test ban, so it is not instant (timing not yet
measured).

### 8. Sign in

```
sk-estate status
```

It lists your profile, every address, every service and where to sign in: `https://sso.<your
domain>`, user `akadmin`. The password is not in that output. On a terminal on the machine:

```
sk-estate reveal sso-admin-password
```

It prints only to a terminal, never into a pipe or file. Log in, change the password and
keep it in your password manager. Then open `https://hello.<your domain>`: you should be sent
to the login first, then see the sample app. The Traefik dashboard is at
`https://traefik.<your domain>` (with Tailscale on, only from your tailnet and behind the
login; without it, behind the login).

## Add your own app

An app is one small file, `/srv/estate/apps/<name>.yml` (the instance is owned by root, mode
0700, so use `sudo` to read or edit anything in it). The tool writes it for you:

```
sk-estate app add notes --image ghcr.io/example/notes:1.4.2@sha256:<digest> --port 8080 --visibility sso --health /healthz
sk-estate app list
sk-estate up --execute
```

- `--image` must be an exact version. `latest` and a bare name are refused; adding the
  `@sha256:` digest is recommended.
- `--port` is the port inside the container. Nothing is ever published on the machine: the
  app is reached only through the front door, at `https://notes.<your domain>`.
- `--visibility` is `sso` (the default), `public`, `private` or `private-sso`.
- `--hostname LABEL` changes the name (one label). `--force` replaces an existing file.
- For a process already running on the machine rather than a container, use `--kind host`
  and no `--image`. The command prints the address your process must listen on. Listen
  on that address, not on `127.0.0.1` (the edge cannot reach it) and not on `0.0.0.0` (it
  would bypass the gate unless the host firewall closes it).

`app add` only writes the file. `up --execute` deploys it, creates its DNS record and adds
it to the tunnel. It skips everything already done, so this is quick.

**Remove an app.** This deletes `apps/notes.yml` and nothing else:

```
sk-estate app remove notes
sk-estate up --execute
```

The `up --execute` that follows removes the app's stack, its route and its DNS record. Its
stored secrets stay in the vault, and an app you add later under the same name gets them back.
To delete them too, add `--purge-secrets` (`sk-estate app remove notes --purge-secrets`); it also
works after the file is already gone. A `private` or `private-sso` app on an estate without
Tailscale is refused by `preflight` and `up` (exit 65): turn Tailscale on
([TAILSCALE.md](./TAILSCALE.md)), change the app to `sso`, or remove it this way.

**Secrets for your app.** The app file can list the names of secrets it needs. Open it with
`sudo nano /srv/estate/apps/notes.yml` and add:

```
secrets: [DB_PASSWORD]
```

Then store the value. It is read from standard input only, never from an argument:

```
sk-estate app secret set notes DB_PASSWORD
```

On a terminal it asks you, hidden. From a file: `sk-estate app secret set notes DB_PASSWORD < /root/db-password`.
Run `up --execute` again. Your app receives it as the file `/run/secrets/DB_PASSWORD`, and
the environment variable `DB_PASSWORD_FILE` names that file. (An image that cannot read
files can opt into plain environment variables with `secret_env: true`, but the value is
then visible to anyone with Docker access on the machine.)

Other fields you can add by hand in the file: `env`, `volumes`, `command`, `replicas`,
`resources`. The full list is in `v1/ansible/optional/skapp/README.md`. Unknown keys are
refused.

## Change a setting

Edit it with `sudo nano /srv/estate/estate.yml` (plain text, no secrets in it) and run `sk-estate up --execute`.
Changing the profile works the same way: the door stage switches over. Do not edit the
generated inventory or role files in the instance, they are rewritten.

### Move to another tailnet

Only with the Tailscale add-on. Putting a new auth key in the vault is not enough: a machine
that is already logged in stays on its old tailnet, and the tool does not log it out by
itself. Have the machine's console (or SSH from your own network) at hand first: if you set
`ssh.tailnet_only: true`, the logout in step 3 cuts your SSH session. Then, in this order:

1. Make a key in the new tailnet and write it to `/root/ts-key` (step 1 above).
2. Keep `auth_key_file: /root/ts-key` in the `tailscale:` block of `/root/answers.yml`, then
   `sk-estate init --answers /root/answers.yml --update`.
3. `sudo tailscale logout`
4. `sk-estate up --execute --from tailnet` (logs in to the new tailnet; with
   `tailscale.login: url` it stops (exit 75) and prints a link to sign in through a browser;
   sign in, then run this step again).
5. `sk-estate up --execute --only tailnet` (records the machine's new tailnet address; the
   first login can still report the old one).
6. `sk-estate up --execute` (moves the private DNS records to the new address).
7. `sk-estate doctor --check private.reachable_tailnet` must pass.

Remove the old machine entry from the old tailnet's admin console
([TAILSCALE.md](./TAILSCALE.md), "8. Tearing down").

## Check health later

```
sk-estate status
sk-estate doctor
sk-estate doctor --check gate.closed
sk-estate doctor --no-outside
```

`--check ID` repeats to run only some checks. The full list of check ids is in
[tools/README.md](../../tools/README.md#doctor). In the `direct` profile one check
(`shield.ban_enforced`) only warns, "needs `--ban-public-address`", until you run it with that
flag (`sk-estate doctor --check shield.ban_enforced --ban-public-address`). The test bans the
machine's own public address for a few minutes: only do it when that is acceptable.

## Tear down

```
sk-estate down
sk-estate down --execute
sk-estate down --execute --teardown-cloudflare
```

The first is a dry run. The second removes the apps, the door, the gate, the shield and the
edge. It keeps your data (`/var/data`), Docker and the Swarm, Tailscale, the host firewall,
the instance directory and its vault, so `sk-estate up --execute` brings it all back. The
Cloudflare tunnel and DNS records stay too (your site is simply down). The third form also
deletes the tunnel and the records this kit created, and nothing else. A `host` app is your
own process and keeps running.

There is no command that uninstalls Docker, Tailscale or the firewall rules, or that deletes
`/var/data`. To wipe a machine completely, reinstall it. Revoke the Cloudflare tokens and
the Tailscale key (if you used one) when you are done.

## When a step fails

Every command ends with an exit code. On a failure it names what to do: a line starting
`next:` (most commands), or lines starting `fix <check id>:` (a failed `preflight` or `doctor`).
Start there. A usage error (exit 64) prints its message on stderr, not stdout.

| Exit | Meaning | What to do |
|---|---|---|
| 1 | A step or check failed. Progress is saved. | Read the cause. For `up`, open the log it names under `.sk-estate/runs/`, fix the cause, run `sk-estate up --execute` again (it prints the exact resume command, such as `sk-estate up --execute --from edge`). |
| 64 | You used the tool wrongly: a bad flag, an inline secret, no terminal for `init`, `reveal` into a pipe. | Fix the command. |
| 65 | Bad data: `estate.yml`, an app file, or answers that disagree with the instance. | Fix the file it names. For changed answers on an existing instance, add `--update`. |
| 69 | The machine is unsupported or something is missing (Python 3.12, git, venv, PyYAML). | `sudo apt-get install -y git python3-venv python3-yaml`, or use a supported OS. |
| 70 | An internal error. | Read the latest log under `.sk-estate/runs/`. Report it. |
| 75 | Try again later: another run holds the lock, or a human step is pending (the Tailscale login link). | Wait for the other run, or finish the pending step and run again. |
| 77 | Not root. | Use `sudo`. |
| 78 | No instance at that path. | Run `init`, or pass the right `--instance`. |

Common causes:

- **`preflight` fails on `net.subnets`.** An address or route on the machine overlaps
  ranges Docker or the estate uses. If it overlaps Docker's default pool, set
  `swarm.default_addr_pool` in `estate.yml` to a free range and run `preflight` again.
- **`cf.*` or `dns.conflicts` fail.** A token is wrong or short of a permission, the two
  tokens are the same, the zone is not on this Cloudflare account, or a name the estate
  needs already has a record you created. Delete or rename that record.
- **A port is already in use.** Something else listens on 80 or 443. Stop it.
- **`up` stops at the firewall stage.** It would have cut your SSH session. Read the message.
  See the SSH note under "What the kit does not do".
- **A certificate check fails right after `up`.** Certificates are requested once DNS exists.
  Wait, then run `doctor --check tls.certs` again. If it keeps failing, the ACME token is the
  first suspect.
- **The tunnel is unhealthy.** `doctor --check tunnel.healthy` and the connector's logs
  (`docker service logs skdoor-prod_cloudflared`).
- **You lost the vault password file.** The secrets cannot be recovered. Rebuild with a fresh
  `init` into a new directory.

You can re-run any command. `preflight`, `status` and `doctor` never change anything (apart
from the one test ban `doctor` removes itself).

## Back up the estate (optional)

The estate ships no backup until you configure one, and nothing changes for you if you never do. To copy the
login database, the instance directory, `/var/data` and the vault password file to a directory or an S3 bucket
(with a nightly timer if you want one), and to prove the copy restores:

```bash
sudo apt-get install -y restic
# add a `backup:` section to /srv/estate/estate.yml, then:
sudo tools/sk-estate backup --setup --credentials-file /root/backup-creds.yml
sudo tools/sk-estate backup
sudo tools/sk-estate backup --check
```

The full guide, with the credentials file, the retention defaults, what is and is not covered and how to
restore a volume, a database or a whole machine, is [BACKUP.md](./BACKUP.md).

## What the kit does not do

Read these before you rely on it.

- **One machine.** No high availability. A reboot or a Docker upgrade is downtime.
- **Backups are off until you set them up.** By default nothing leaves the machine: the only copy of the
  login database is its own nightly dump, on the same machine, and `doctor` warns about this every time.
  `sk-estate backup` (opt-in, restic, to a directory or an S3 bucket) fixes that; see "Back up the estate".
- **Cloudflare sees your traffic** in the `tunnel` profile (it ends TLS) and its free plan
  limits request bodies to 100 MB and origin responses to 100 seconds. Large uploads and long
  requests belong on `tailnet` or `direct`.
- **Behind the tunnel, the visitor's address is only partly trustworthy.** The leftmost
  entries of `X-Forwarded-For` come from the visitor. The shield reads the trusted one; an
  app that reads the first entry can be fooled.
- **Certificate names are public.** Certificate Transparency logs publish every hostname,
  private ones included. Choose names that reveal nothing.
- **The login cookie covers the whole domain.** Use a domain for this estate alone.
- **The edge also asks for certificates it does not use for your apps:** the bare domain and
  `www` (a fallback route answers there) and `skfence.<cluster_name>.<domain>`. Let's Encrypt
  then issues them to this machine, and the ACME token writes `_acme-challenge` TXT records
  at the apex and at `www`. One more reason the domain must be dedicated: do not point the kit
  at a zone whose apex or `www` serves something else. If the edge restarts while an order
  is in flight (the first `up` deploys the edge twice), such a TXT record can stay behind;
  `down --execute --teardown-cloudflare` does not remove it, so delete leftover
  `_acme-challenge` records in Cloudflare by hand.
- **`sso` means the admin group.** Only members of the `skadmin` group pass the gate.
  Giving other people access to one app only needs an app-specific provider, which the kit
  does not create yet.
- **The default security headers include a Content Security Policy.** An app that loads
  scripts or fonts from other sites is blocked until `skfence.SECURITY_HEADERS` is set
  (an `overrides` entry in `estate.yml`).
- **The first admin's bootstrap password and token stay in the SSO service specs** until you retire
  them. After the first sign-in works, set `overrides.sksso.BOOTSTRAP_RETIRED: true`, rerun
  `sk-estate up --execute --from gate`, and delete the token (sksso README, "Retiring the bootstrap
  token"). `doctor` warns until then. `overrides.sksso.SENSITIVE_STORE: swarm` also moves the database
  password and the secret key into Swarm secrets (README "Secrets as Swarm secrets"); `init` does not
  turn either on.
- **The SSO server and worker run as host uid 1000.** The sksso template sets no `user:` for them and
  the starter does not turn on Docker userns-remap, so the Authentik image's own uid 1000 is also
  uid 1000 on the host. On a stock Ubuntu install that is the first account created. Any process
  running as that uid can read the SSO processes' environment (`/proc/<pid>/environ`) and their files
  (`/proc/<pid>/root`), which in the starter hold the signing secret key, the database password and
  the bootstrap password and token. `SENSITIVE_STORE: swarm` does not help here: it moves the
  database password and the secret key out of the environment, but the same process can still read
  them from the container's `/run/secrets` through `/proc/<pid>/root`. If uid 1000 is the operator
  who already has sudo, this adds nothing. It is a leak if uid 1000 is a non-admin account or runs
  untrusted software. This is an accepted risk of the starter, and no framework fix (a dedicated
  reserved uid for server and worker) exists yet. To stay clear of it, make sure uid 1000 is the
  trusted admin account (on a fresh install, the first user you create), not a shared or service
  account, and that nothing untrusted runs as it. Or enable Docker userns-remap yourself: it
  applies to every container on the host, needs a Docker restart (which restarts the swarm), and
  changes who owns files in bind mounts and existing volumes, so existing data may need its
  ownership changed. The starter does not test it.
- **`private` trusts the whole tailnet,** including devices shared into it from other
  tailnets and anything another node forwards. Restrict who may reach this machine's ports 80
  and 443 with your tailnet's access rules, and do not share this node out.
- **SSH.** The host firewall accepts SSH on every interface. In `direct`, SSH is open to the
  world unless you set `ssh.tailnet_only: true` (needs Tailscale; do it only while connected
  over the tailnet). In the default `tunnel` profile without Tailscale, `ssh.tailnet_only` is
  not available: reach the machine over SSH from your own network or its console only. At home
  behind a router, do not forward port 22 to it. On a VPS with a public IP, allow port 22 only
  from your own address in the provider's firewall (often called a security group), or turn
  SSH off there and use the provider's web console.
- **An app with `secret_env: true`** has its secret in its service definition, readable with
  `docker service inspect`.
- **The ACME token is readable by the edge's socket proxy.** That is why it can edit DNS in
  one zone and nothing else.
- **Add-on roles** from the wider catalog that lack the flat-hostname setting do not work on
  a starter estate.
- **Port 8082** (Traefik's health and metrics) is published on every interface by the
  edge. The host firewall closes it. Keep the firewall on.
- **Token-mode tunnels.** If you paste a tunnel token from the Cloudflare dashboard and the
  API token lacks Tunnel Edit, the tunnel's ingress list is yours to enter and `doctor` cannot
  verify it.
- **Debian 12 and 32-bit ARM** are not supported.

## Not yet proven

- A full run from a blank machine against a live Cloudflare zone, with and without the
  Tailscale add-on. The lab runs are offline, with stand-ins for Cloudflare and Tailscale.
- `sk-estate down` followed by `up` again, and resuming an `up` that was killed midway.
- Behaviour across Docker upgrades. A reboot of the whole machine is recorded in the lab: all
  services came back at full replicas and `doctor` passed, apart from the checks that need a
  live Cloudflare zone and one known issue in the CrowdSec ban check.

## Footprint (measured in the lab)

The measured numbers now live in [REQUIREMENTS.md](./REQUIREMENTS.md): RAM and disk for each
service, what the example apps cost, growth notes and what was not measured. The short version
is in "Requirements" near the top of this page.

## Where to read more

- [REQUIREMENTS.md](./REQUIREMENTS.md): the measured footprint, service by service.
- [DESIGN.md](./DESIGN.md): why it is built this way, and every interface.
- [tools/README.md](../../tools/README.md#sk-estate): every command, flag, check and exit code.
- [v1/ansible/optional/skapp/README.md](../../v1/ansible/optional/skapp/README.md): the app file.
- [v1/ansible/optional/skdoor/README.md](../../v1/ansible/optional/skdoor/README.md): the
  Cloudflare door and token scopes.
- [v1 service catalog](../v1-service-catalog.md): every service the kit uses.
