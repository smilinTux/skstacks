# SKStacks instance config repo

This is a starting layout for an SKStacks **instance**: a private, per-site
repo that holds your cluster's inventory and encrypted secrets, and pins the
public [`smilinTux/skstacks`](https://github.com/smilinTux/skstacks) framework
as a submodule at a released tag. See
[`v2/docs/INSTANCE-MODEL.md`](https://github.com/smilinTux/skstacks/blob/main/v2/docs/INSTANCE-MODEL.md)
in the main repo for the full framework/instance split this follows (that doc
also covers the newer v2 platforms; this template covers v1, Docker Swarm +
Ansible, the framework's current production path -- see
[Rollout](https://github.com/smilinTux/skstacks) in the design spec for why
v1 comes first).

If you're reading this inside the main `skstacks` repo, this directory
(`templates/config-repo/`) is a fixture: a single public source of truth that
[`scripts/generate-config-template.sh`](https://github.com/smilinTux/skstacks/blob/main/scripts/generate-config-template.sh)
copies verbatim to publish the
[`skstacks-config-template`](https://github.com/smilinTux/skstacks-config-template)
repo, and a CI job
([`.github/workflows/config-template-drift.yml`](https://github.com/smilinTux/skstacks/blob/main/.github/workflows/config-template-drift.yml))
keeps the two from drifting apart. If you're reading this at the root of your
own repo, you started from that template and this is your walkthrough.

## Layout

```
CONFIG_SCHEMA                                     # instance schema version (see below)
v1/
  ansible/
    shared/
      hosts                                       # your inventory (Ansible INI)
    optional/
      group_vars/
        prod/
          <service>-prod_vault.yml.example         # plaintext placeholder reference
          <service>-prod_vault.yml                  # the real file: ansible-vault ciphertext
README.md
```

One `<service>-<env>_vault.yml` per service per environment you deploy
(`dev`, `staging`, `prod`); this template ships two examples under
`prod`: `skbook` (BookStack) and `skpods` (Solid pod server). `v1/ansible/shared/tasks/select_vault_file.yml` in
the framework also supports a per-domain/per-cluster vault name
(`<service>-<env>-<domain>-<cluster>_vault.yml`, dots in the domain replaced
with dashes) for instances running more than one site; this template uses the
simpler form, which is what it falls back to automatically.

## Just want Solid pods? (skpods only)

You don't have to run the whole framework. Each service deploys on its own,
so a pod server needs only Docker Swarm, a Traefik ingress and the `skpods`
role. Add other services later, one vault file each, if you get curious.

1. Follow "Use this template" below: private repo, framework submodule at a
   release tag, your managers in `v1/ansible/shared/hosts`.
2. Delete `skbook-prod_vault.yml.example` and `skbook-prod_vault.yml`.
3. Fill in `skpods-prod_vault.yml.example` (the five required keys; the
   optional ones are listed there with their defaults). Pick the hostname
   before the first account exists: every WebID contains it.
4. Encrypt it as `skpods-prod_vault.yml` (see "Set the vault password").
5. Deploy it (see "First deploy"), with `skpods` in place of `skbook`:
   ```
   ansible-playbook -i v1/ansible/shared/hosts \
     framework/v1/ansible/optional/skpods/deploy_skpods-prod.yml \
     -e skstacks_vault_dir=$(pwd)/v1/ansible \
     --vault-password-file <password-file>
   ```

You get Solid pods at `https://pods.<cluster>.<domain>` with the skpods.id
look, owner-only pod roots, a personal `Readme.md` (WebID and pod links)
in every new account, upload virus scanning, daily database dumps, 2FA and
passkeys. Everything is documented in
`framework/v1/ansible/optional/skpods/README.md`; app developers start at
[smilinTux/skpods](https://github.com/smilinTux/skpods).

**Engine image:** `NEXTCLOUD_IMAGE` must point at a skpods engine image
(Nextcloud plus the Solid app, pinned by digest). A public image is not
published yet; until it is, the README's "Engine image" section says what
the image must contain.

## Starter profile (one machine)

`starter/` holds the reference files for the single-machine starter estate:
a settings file (`estate.yml.example`, schema 1), an answers file for
`sk-estate init --answers`, a one-host inventory (`ansible_connection=local`),
a sample app (`apps/hello.yml.example`) and plaintext examples of every
generated vault (`vault-examples/`). All values are placeholders. The
`CONFIG_SCHEMA` stays `1`: the multi-node layout above is unchanged, and the
starter versions itself with `schema:` inside `estate.yml`. The example vaults
are not named `*_vault.yml.example` on purpose, so they need no encrypted
sibling. See `starter/README.md` for the file list and the settings rules.

## Config schema

`CONFIG_SCHEMA` at the repo root is a plain integer naming the shape of this
instance repo (which files exist, how vaults are named) that it was written
against. Each framework release's CHANGELOG notes any "Instance action"
needed when this shape changes; that note is your migration guide. Leave this
file at the value this template shipped with unless a framework release tells
you otherwise.

## Use this template

1. On the
   [`skstacks-config-template`](https://github.com/smilinTux/skstacks-config-template)
   repo, click **Use this template -> Create a new repository**. **Choose
   Private.** This repo will hold real (if encrypted) credentials and your
   site's real hostnames; it must never be public.
2. Clone your new repo. Pin the framework as a submodule at a released tag
   (see [the main repo's tags](https://github.com/smilinTux/skstacks/tags)
   for the current list):
   ```
   git submodule add --name framework https://github.com/smilinTux/skstacks.git framework
   git -C framework checkout skstacks-v2.24.0
   git add framework .gitmodules
   git commit -m "pin framework to skstacks-v2.24.0"
   ```
   Bump this (checkout a newer tag, commit) to upgrade later; that commit is
   your upgrade record.
3. Edit `v1/ansible/shared/hosts`: replace the `example-site` group with your
   real cluster name, and the placeholder hosts with your real managers and
   workers.
4. For each service you're deploying, rename
   `v1/ansible/optional/group_vars/prod/skbook-prod_vault.yml.example` to
   `<service>-prod_vault.yml.example`, fill in real values (field reference:
   `v1/ansible/optional/<service>/README.md` in the framework, under
   "Required instance vars (vault)"), then encrypt it (see next step) and
   delete the `.example` copy of any service you don't run, or keep it as
   your own plaintext scratch copy -- just never commit secrets unencrypted.

## Set the vault password

This template's shipped `skbook-prod_vault.yml` is encrypted with a
**documented demo password**, `skstacks-template-demo`, purely so the main
framework repo's `config-template-drift` CI job can prove, on every change,
that this published ciphertext still decrypts to exactly its `.example`
sibling (see "A note on the encrypted vault" below). Replace it with your
own real, private password before you put any real value in a vault:

```
ansible-vault rekey --vault-password-file <old-password-file> \
  --new-vault-password-file <new-password-file> \
  v1/ansible/optional/group_vars/prod/<service>-prod_vault.yml
```

Keep the password file itself **outside** this repo (it is passed to the
deploy playbooks as `--vault-password-file`, never committed).

To re-encrypt after editing a `.example` file:

```
ansible-vault encrypt --vault-password-file <password-file> \
  --output <service>-prod_vault.yml <service>-prod_vault.yml.example
```

## A note on the encrypted vault

The framework repo (`smilinTux/skstacks`) can never carry real ansible-vault
ciphertext: its own security gate fails closed on any file starting with the
`$ANSIBLE_VAULT` header, anywhere in the tree, placeholder or not. So the
framework's `templates/config-repo/` source for this template ships only the
plaintext `skbook-prod_vault.yml.example`; this published template repo is
where the real, demo-password-encrypted `skbook-prod_vault.yml` actually
lives. The framework's `config-template-drift` CI job decrypts this
published ciphertext on every push/PR and fails if it no longer matches the
source `.example` file exactly, so the two cannot silently drift apart.

## Run the render gate

Before any real deploy, the framework's render gate
(`v1/tests/render/render_playbooks.py` in the main repo) proves a service's
example vault and deploy playbook produce valid output through real Ansible,
without touching a host. It is a framework-internal CI gate (it always reads
its own public example vars from `v1/tests/render/vars/`, not an arbitrary
instance's vault), but since this template's `skbook-prod_vault.yml.example`
is kept identical, key for key, to that gate's `skbook.example.yml` (enforced
by a test in the framework repo), a green render for `skbook` there is proof
this template's placeholder values are valid too:

```
cd framework
python v1/tests/render/render_playbooks.py --service skbook --env prod
```

This runs in the framework's own CI
(`.github/workflows/config-template-drift.yml`'s `render` job) against this
template's shipped `skbook` placeholder, so "Use this template" always starts
from a known-good render.

## First deploy

```
ansible-playbook -i v1/ansible/shared/hosts \
  framework/v1/ansible/optional/skbook/deploy_skbook-prod.yml \
  -e skstacks_vault_dir=$(pwd)/v1/ansible \
  --vault-password-file <password-file>
```

`skstacks_vault_dir` points the framework's `select_vault_file.yml` at this
repo's vaults instead of its own (otherwise-empty) `group_vars/`; see
`v1/ansible/shared/tasks/select_vault_file.yml` in the framework for exactly
how it resolves the path. A known gap as of this writing: already-migrated
services also need a local, untracked symlink so the framework checkout's
own relative lookup finds this repo's vaults, for example:

```
ln -s ../../../../../v1/ansible/optional/group_vars \
  framework/v1/ansible/optional/group_vars
```

(adjust the `../` count for your checkout layout). This is tracked for a
real fix; until then, create the symlink once per fresh `framework/`
checkout.

**One-command deploy with automatic rollback:** once
`tools/skstacks-deploy` lands (Gap 2 of the same design, tracked in the
framework's `feat/skstacks-deploy-tool` work), it wraps the lock, snapshot,
playbook-run and verify-or-rollback sequence above into one command. Until
then, use the manual invocation above, dry-run first (`ansible-playbook
--check`), and keep your own pre-deploy backup.

## Upgrade

Bump the `framework` submodule to a newer release tag (see "Use this
template" step 2), commit, re-run the render gate, then redeploy. The commit
is the upgrade record.

## Troubleshooting

- **"vault password file ... not found"**: the `--vault-password-file` you
  passed to `ansible-vault` / `ansible-playbook` doesn't exist at that path,
  or (in a sandboxed shell) stdin/stdout aren't in blocking mode -- if
  `ansible-vault` reports a non-blocking-IO error before the password-file
  error, that's the real cause; run it through a wrapper that sets blocking
  I/O on fds 0-2 first.
- **render gate fails with "missing vars/<service>.example.yml"**: that
  service has no public example fixture yet in the framework's
  `v1/tests/render/vars/`; it isn't covered by the render gate until one is
  added there.
- **a deploy can't find your vault**: confirm `skstacks_vault_dir` points at
  this repo's `v1/ansible/` (not the framework checkout's), and that the
  vault filename matches exactly what `select_vault_file.yml` constructs
  (service, env, and, if you're using the domain/cluster form, your
  inventory's `domain`/`cluster_name` vars with dots replaced by dashes).
