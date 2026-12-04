# tools/skstacks-deploy

One-command SKStacks v1 (Docker Swarm) service deploy with automatic
rollback. Wraps the manual sequence real prod deploys already follow: lock,
backup, snapshot, record the current service specs, run the playbook,
verify, and restore only what broke.

```
tools/skstacks-deploy <service> --instance <config-repo-dir>
    [--execute] [--cluster] [--env ENV] [--lock-timeout SECONDS]
```

- `<service>`: a framework app name that has
  `v1/ansible/optional/<service>/probe.yml` (see below).
- `--instance DIR`: the private per-site config repo checkout you are
  deploying from (vault, inventory, `skstacks-deploy.yml` all live there).
- No `--execute`: dry run. Prints the full plan and runs **zero**
  subprocesses, not even a read-only `docker service inspect`. This is the
  default on purpose.
- `--execute`: runs it for real, under a lock (`sk-lock <service>` by
  default, `sk-lock --cluster` with `--cluster` for multi-service/heavy-NFS
  work).
- `--env`: overrides the instance's `env` setting (default `prod`).

Exit codes: `0` success. `64` usage error -- a bad `<service>`/`env` name, or
an internal `--locked-run` invoked without `--execute` and the lock
sentinel (never reachable from a normal command line; refuses before
touching anything). `75` lock contention -- nothing ran, matching
`sk-lock`'s own contract. `1` deploy failed, auto-restore brought the
affected service(s) back to their recorded spec. `2` deploy failed,
auto-restore also failed -- needs a human, evidence is in the run
directory. `3` deploy failed and auto-restore does not apply (the app is
`schema_changing`, runs outside swarm, or a backup/hook failed, or timed
out, before the playbook ever ran) -- the manual restore steps are
printed, nothing beyond the backup/record steps was touched.

## Instance settings: `<instance>/skstacks-deploy.yml`

Plaintext, not a vault file -- it only names commands and paths, never a
secret. Every key is optional.

```yaml
env: prod
manager_group: example-site-managers
vault_password_file: ~/.vault_pass_env/.prod_vault_pass
inventory: v1/ansible/shared/hosts   # relative to the instance dir
lock_timeout: 14400
hook_timeout: 600          # seconds; snapshot_hook/db_dump_hook/parity_hook each get this
docker_timeout: 60         # seconds; each docker service inspect/ps/update call
playbook_timeout: 7200     # seconds; the whole ansible-playbook run
snapshot_hook: "ssh root@<nas-host> sk-predeploy-snap {purpose}"
allow_no_snapshot_hook: false        # true opts OUT of the fail-closed check below
services:
  skhub:
    base_url: https://skhub.example.test
    db_dump_hook: "ssh <db-host> '...' | gzip -1 > {backup_dir}/skhub-all.sql.gz"
    parity_hook: "tools/live_parity.sh skhub ."
```

| Key | Scope | Meaning |
|---|---|---|
| `env` | instance | Default environment (`dev`/`staging`/`prod`); `--env` overrides it. |
| `manager_group` | instance | Ansible `-e target_manager_group=... -l ...`. Omitted: the playbook runs with no group restriction. |
| `vault_password_file` | instance | Passed to `ansible-playbook --vault-password-file`. `~` is expanded. Omitted: no vault flag is passed. |
| `inventory` | instance | Path to the Ansible inventory, relative to the instance dir. Default `v1/ansible/shared/hosts`. |
| `lock_timeout` | instance | Seconds passed to `sk-lock -w`. Default 14400 (4h). `--lock-timeout` overrides it. |
| `hook_timeout` | instance | Seconds before `snapshot_hook`/`db_dump_hook`/`parity_hook` is killed and treated as a failed step. Default 600 (10m). |
| `docker_timeout` | instance | Seconds before each `docker service inspect`/`ps`/`update --rollback` call is killed and treated as absent/0-running/failed respectively. Default 60. |
| `playbook_timeout` | instance | Seconds before `ansible-playbook` is killed and treated as a failed deploy (same path as a non-zero exit). Default 7200 (2h). |
| `snapshot_hook` | instance | Shell command run before every deploy, with `{purpose}` substituted (`<service>-<UTC timestamp>`, sanitized to `[a-z0-9-]` -- `sk-predeploy-snap` rejects anything else). **Missing and `allow_no_snapshot_hook` is not `true` aborts the deploy before the lock does anything** (fail closed: no snapshot hook configured usually means nobody wired up a real backup path yet). A hook that exits non-zero also aborts, before the record/playbook steps run. |
| `allow_no_snapshot_hook` | instance | Opt an instance out of the fail-closed check above (e.g. a stateless service with nothing to snapshot). |
| `services.<app>.base_url` | per-service | Base URL `probe.yml`'s `http_checks` are run against. Required if that app declares any `http_checks`; missing it fails the whole app's verify. |
| `services.<app>.db_dump_hook` | per-service | Shell command run before `snapshot_hook`, with `{backup_dir}` (a fresh directory this tool creates under `<instance>/.skstacks-deploy/runs/<ts>/backup/`), `{service}`, `{env}` substituted. The hook decides what to write there and under what name(s); a non-zero exit aborts the deploy the same as a failed `snapshot_hook`. |
| `services.<app>.parity_hook` | per-service | Shell command run as part of verify, with `{service}`, `{env}`, `{instance}` substituted (e.g. `tools/live_parity.sh <service> .` from `skstack06`). A non-zero exit marks the whole app failing. |

## Per-app probe file: `v1/ansible/optional/<app>/probe.yml`

Declarative, framework-side (not instance-side): it says what the app's
stack looks like and how risky an auto-restore is, independent of which
site is deploying it.

```yaml
services: [nextcloud, db, db-backup, redis, clamav, cron, notify_push,
           whiteboard, imaginary, collabora, talk-hpb]
mode: swarm
schema_changing: true
http_checks:
  - name: status.php
    path: /status.php
    method: GET
    expect_status: 200
  - name: webdav-propfind
    path: /remote.php/dav/
    method: PROPFIND
    expect_status: 207
```

| Key | Required | Meaning |
|---|---|---|
| `services` | yes | Compose service names (unqualified) in this app's stack, namespaced at runtime as `<service>-<env>_<name>`. Every one gets its `docker service inspect` spec recorded before the playbook runs (swarm mode only -- see `mode`). |
| `mode` | yes | `swarm` (deployed with `docker stack deploy` / `community.docker.docker_swarm_service_info`) or `compose` (a host-level `docker compose` project under a systemd unit, like skfetch). Only `swarm` services can be auto-restored (`docker service update --rollback`); `compose` always takes the manual-restore-steps path on a failed verify, the same as `schema_changing`. |
| `schema_changing` | yes | `true` if a redeploy can run an irreversible data/schema migration (a Nextcloud `occ` upgrade, Authentik migrations, a Laravel migration). Such an app is never auto-restored on a failed verify, regardless of `mode`: the recorded-spec paths and the manual `docker service update --rollback` commands are printed and the tool exits non-zero instead. |
| `http_checks` | no (default `[]`) | Checked after the playbook, against `"<base_url><path>"` where `base_url` comes from the instance's `services.<app>.base_url`. Every entry must pass (status code match) for the deploy to count healthy; a failing check (or a missing `base_url` when checks are declared) marks the **whole app** failing, since an HTTP-level failure can't be attributed to one docker service. Fields: `name`, `path`, `method` (default `GET`), `expect_status`. |

### Known gaps (documented, not silently dropped)

- **skstream**: the real verification execs inside the `plex` container
  (`docker exec ... curl localhost:32400/identity`); a plain
  `base_url + path` HTTP check can't express that, so `skstream/probe.yml`
  ships with `http_checks: []`. Replica/running-state verification still
  applies. A future `remote_probe_hook`-style mechanism (run a declared
  command instead of/alongside an HTTP check) would close this.
- **skfetch**: `mode: compose`. `services` is recorded for visibility, but
  since there is no swarm service to inspect, `docker service inspect`
  simply reports it absent and nothing is restorable from this tool; a
  failed skfetch deploy always takes the manual-restore-steps path.

## Testing

`tools/test_skstacks_deploy.py` drives the tool against fake `docker`,
`ansible-playbook` and `sk-lock` scripts on `PATH` in a `tmp_path`, plus a
throwaway `probe.yml`/`skstacks-deploy.yml` tree (via
`SKSTACKS_DEPLOY_FRAMEWORK_ROOT`, test-only). Nothing it does ever reaches
a real docker daemon, ansible controller, or network beyond a loopback
`http.server` the test itself starts. Run with:

```
python -m pytest -q tools
```

## sk-estate

The Starter Estate tool: one command line that builds a single-host SKStacks estate
(Cloudflare Tunnel or Tailscale as the door, the SSO gate on the edge, your own apps)
and checks it. Design: `docs/starter-estate/DESIGN.md` section 4.7. This section is the
reference for what ships today; sections for the commands still to come are marked.

```
tools/sk-estate <command> [--instance DIR] [--json] [flags]
```

Every command takes `--instance DIR` (default `$SK_ESTATE_INSTANCE`, else `/srv/estate`)
and `--json`. Every command must run as root (exit 77 otherwise): the instance is root
only (mode 0700) and so is the vault password file. The tool runs on the system
`python3` (3.12 or later) with PyYAML; on a bare host, install the prerequisites with
`apt-get install -y git python3-venv python3-yaml` (a missing one exits 69 and says so).

### init

```
sk-estate init [--answers FILE] [--update] [--framework-ref TAG]
```

Creates the instance directory (`estate.yml`, `apps/`, `secrets.vault.yml`, the
generated single-host inventory and role vaults, `.gitignore`, `CONFIG_SCHEMA`, a git
repository, and `framework/` as a submodule pinned to a released `skstacks-v*` tag).
It also builds the controller venv under `.sk-estate/venv` (pinned `ansible-core`,
needed for `ansible-vault`). Without `--answers` it asks the questions on a terminal;
with `--answers FILE` it runs unattended. A complete example is
`templates/config-repo/starter/answers.yml.example`.

- **Secrets are never inline.** Each comes from a `*_file` path or an `SK_ESTATE_*`
  environment variable (`SK_ESTATE_CLOUDFLARE_API_TOKEN`, `SK_ESTATE_CLOUDFLARE_ACME_TOKEN`,
  `SK_ESTATE_CLOUDFLARE_TUNNEL_TOKEN`, `SK_ESTATE_TAILSCALE_AUTH_KEY`). An inline secret key in the
  answers file exits 64. Two Cloudflare tokens on purpose: the edge only ever holds the
  DNS-only ACME token.
- **Generated secrets** (the SSO database password, secret key, first admin password and
  token) are made once and never regenerated. Nothing is printed: no secret appears on
  screen, in `--json`, in a log or on a command line (`ansible-vault` gets the text on
  stdin and the password as a file path).
- **The vault password file** is `/etc/sk-estate/<cluster_name>.vault-pass` (root, 0600),
  outside the instance and out of git. Keep a copy somewhere safe: without it the vault
  files cannot be read. `init` refuses to invent a new one when vault files already exist.
- **Running it again is safe.** The same answers give the same tree and keep every
  secret. Different answers exit 65 unless you pass `--update` (new answers applied,
  secrets kept; a changed supplied secret also needs `--update`). Your own edits to
  `estate.yml` outside the answered keys survive.
- **It will not take over a directory.** `--instance` must be new, empty, or hold only this
  tool's own files; a non-empty directory without `estate.yml` (a mistyped path), a symlink
  and a file all exit 65. `vault_password_file` must be outside the instance and not a symlink.
- `overrides` in `estate.yml` cannot set keys the tool fills from secrets (tokens, passwords,
  `extra_env`, app `apps`); that exits 65. `cloudflare.account_id` is 32 hex characters or empty.
- `--framework-ref` defaults to the release tag the checkout you run is at; on a
  checkout that is not at a tag, pass it.

The answers file takes one key beyond the design's schema: `vault_password_file`
(absolute path, default as above), so an unattended run can place the file elsewhere.

### preflight

```
sk-estate preflight [--check ID]...
```

Read-only. Needs an instance (it reads `estate.yml` and, for the Cloudflare checks,
`secrets.vault.yml`). It changes nothing: Cloudflare is only ever asked with GET. Each
check ends `pass`, `warn`, `fail` or `skip`; `warn` never fails the run.

| Id | What it checks |
|---|---|
| `os.supported`, `arch.supported`, `python.version`, `host.root` | Ubuntu 24.04 or Debian 13, x86_64 or aarch64, Python 3.12 or later, running as root |
| `cpu.count`, `ram.total`, `disk.free` | warn below 4 CPUs, 4 GiB, 20 GiB free; fail below 2 CPUs, 3 GiB, 10 GiB |
| `ports.free` | 80, 443 and 8082 are free (or held by this estate's own edge) |
| `time.sync` | the clock is synchronised |
| `net.outbound` | Docker Hub, ghcr.io, the Docker apt repo, GitHub, the Cloudflare API, the ACME directory, and (with Tailscale) its package repo and control server |
| `net.subnets` | fails when a host address or route overlaps `172.16.0.0/16` (the framework's fixed overlay subnets); overlaps Swarm's default pool `10.0.0.0/8` while `swarm.default_addr_pool` is unset (or overlaps that pool when set); or lies inside `private_client_cidrs` on a non-tailnet interface (a peer there would pass the private rule); only warns for Docker's bridge ranges (172.17.0.0/16, 172.18.0.0/16), since Docker picks those around host routes |
| `net.tun` | `/dev/net/tun` exists (when Tailscale is on) |
| `docker.existing` | no Docker, or 25.0 or later and not part of a multi-node swarm |
| `firewall.ufw` | warns when ufw is active |
| `cf.api_token` | the API token is active and can read zones (the zone's account id is used to verify account-owned tokens) |
| `cf.acme_token` | the ACME token is active, can list DNS records in the zone, and differs from the API token |
| `cf.zone` | exactly one active zone for `domain` (and it matches `cloudflare.account_id` when set) |
| `cf.tunnel_access` | the API token can list tunnels (tunnel profile with `tunnel_source: api`) |
| `cf.dns_access` | the API token can list the zone's DNS records |
| `dns.conflicts` | no planned name already has a record the kit does not own (only `managed by skdoor <tunnel name>` is ours; `overrides.skdoor.ADOPT_DNS: true` downgrades this to a warning) |
| `tailscale.control` | the Tailscale control server, or your `login_server`, is reachable |

Read-only API calls cannot prove write permission, so `cf.tunnel_access` and
`cf.dns_access` show read access; `up` exercises writes and names any refusal.

### up

```
sk-estate up [--execute] [--only STEP]... [--from STEP] [--console]
```

Builds the estate on this machine, one step at a time, and checks each step before it goes
on. **Without `--execute` it is a dry run**: it reads the host (`docker info`, `nft list`,
the Tailscale facts file, read-only Cloudflare GETs), renders the role vaults in memory and
writes only a masked diff per role into the run directory (`.sk-estate/runs/<UTC>-plan/plan/`).
It changes nothing else, not even `state.json`. With `--execute` it does the work. It runs
`ansible-playbook` itself, from the instance's controller venv, with the instance inventory,
`--vault-password-file` and `-e skstacks_vault_dir=<instance>/v1/ansible`; it does **not** call
`skstacks-deploy`.

| Step id | What it does | It is done when |
|---|---|---|
| `preflight` | the preflight checks | no check fails |
| `host.packages` | apt: `ca-certificates curl gnupg git python3-venv python3-yaml nftables logrotate` | `dpkg -s` finds each |
| `controller` | the controller venv and collections | `ansible-playbook --version` and the collection list equal the pins |
| `render` | the inventory and every role vault, from `estate.yml`, `apps/` and `secrets.vault.yml` | each vault decrypts to what was rendered; `ansible-inventory --list` parses |
| `docker` | Docker's apt repo (its signing key fingerprint is checked), `docker-ce`, enabled | `docker info` says 25.0 or later |
| `swarm` | `docker swarm init --advertise-addr <default route IPv4>` (plus `--default-addr-pool` when `swarm.default_addr_pool` is set) | one node, manager, active |
| `datadir` | `/var/data/{config,runtime,logs}`, root, 0755 | present |
| `tailnet` | sktailnet (when `tailscale.enabled`) | `Running`, address inside `private_client_cidrs`; a pending login is exit 75 |
| `firewall` | skhostfw (when `firewall.enabled`); refuses a change that would cut your SSH session: the session is found from `SSH_CONNECTION` or, under `sudo`, from the ancestor processes; with `ssh.tailnet_only` it must have reached this machine's tailnet address, and with no session found it refuses unless you pass `--console`. Inside `tmux` or `screen`, `SSH_CONNECTION` may come from an earlier connection: use `--console` when in doubt | the live table lists exactly like `/etc/skhostfw/skhostfw.nft` loaded in a throwaway namespace (`unshare -n`). A rule file `nft` rejects, or a different listing, fails the step; a missing `unshare` or a denied namespace is a visible warning, not a pass |
| `edge` | skfence. CrowdSec is off only on a true first install: if the live edge already names the bouncer, the skfence Traefik service already exists, or the skfence vault already says `CROWDSEC_ENABLED: true`, it is deployed with CrowdSec on | `skfence-prod_traefik` 1/1, `:8082/ping` OK, HTTPS on 127.0.0.1 answers |
| `shield` | sksec | `sksec-prod_crowdsec` 1/1 and its local API answers |
| `gate` | sksso | server, worker, postgres, redis running; `curl -k --resolve sso.<domain>:443:127.0.0.1` gives 200 through the edge on the health URL and the probe's flow URL (no DNS exists yet) |
| `gate.admin` | adds the bootstrap user `akadmin` to the admin group (`skadmin`) through `ak shell` in the worker | the membership query says member |
| `edge.final` | skfence again with CrowdSec on | the `default` chain names the bouncer, the bouncer has pulled, a `default@file` route answers 200; the bouncer is named `traefik` and pulled within twice `BOUNCER_UPDATE_INTERVAL_SECONDS` (60) |
| `door` | skdoor (`tunnel` or `dns`); the vault now holds every app at its effective visibility and the tailnet address | connector 1/1 and ready, and `cf_api.py status` says ingress and DNS equal the plan |
| `apps` | skapp per `apps/*.yml`; an app with no file is removed | each app runs (or its host port listens) and the edge treats it as its visibility says: `sso` redirects to the gate, `public` answers, `private` and `private-sso` answer 404 to a non-tailnet client |
| `verify` | a final sweep | every service at full replicas, the gate and every app answer |

Effective visibility and hostnames come from the framework's own
`v1/ansible/optional/skapp/app_schema.py` (`effective_visibility`, `fqdn`), the same functions
the play uses.

- **Resumable.** Progress is `.sk-estate/state.json` (root 0600, written after every step, no
  secret in it). A step is skipped when it is `done`, its fingerprint (the role's rendered
  plaintext, the framework commit and the step's code version) is unchanged and its check still
  passes. Kill the run anywhere and run `up --execute` again: it resumes. Delete the file and
  everything is redone (each step is idempotent). `--only STEP` (repeatable) runs just those
  steps, `--from STEP` runs that step and all after it; the two cannot be combined (exit 64).
- **Security steps are not skipped.** `--only`/`--from` refuse (exit 64) to run a step while an
  earlier enabled security step (`firewall`, `edge`, `shield`, `gate`, `gate.admin`, `edge.final`) is
  neither selected nor done in state.
- **One run at a time.** An `fcntl.flock` on `.sk-estate/lock`: a second `--execute`, or a dry
  run while one executes, exits 75 and names the holder. Two dry runs may overlap. Child processes inherit the lock, so it stays held while an orphaned
  `ansible-playbook` still runs after a `kill -9`. `init --update` takes the same lock.
- **Where output goes.** Playbook output goes to `.sk-estate/runs/<UTC>-up/<step>.log` (0600), not
  the terminal; `commands.log` there lists every command. A failing step prints the cause, the
  log path and the exact command that resumes (`sk-estate up --execute --from <step>`).
- **Secrets.** They come from the instance vault only and reach a child process by file or
  environment, never an argument: the vault password by `--vault-password-file`, the Cloudflare
  token for the status check as `CF_API_TOKEN` in that one child's environment, and no
  `SK_ESTATE_*` variable at all. Every known secret value is also masked in anything shown or
  stored, including run logs while the step is still streaming.
- **Exit codes.** 0 done (or a dry run shown); 1 a step failed (state saved); 64 usage; 65 bad
  data (an invalid app file, a corrupt state file); 69 the pinned framework lacks a role; 75
  another run holds the lock, or a human action is pending (`needs_human`:
  `{"kind": "tailscale_login", "url": "..."}`); 77 not root; 78 no instance.
- `--json` adds `execute`, `changes` (steps that changed the host; 0 on an unchanged re-run) and
  `run_dir`. `summary` counts `pass` (done or changed), `fail`, and `skip` (skipped, planned, pending).

### doctor, status, app, down

Not implemented yet (SE-06c): `doctor`, `status`, `app add|list|secret set`, `down` and
`reveal` are registered with their documented flags and exit 70 with
"not implemented in this release".

### exit codes and JSON

| Code | Meaning |
|---|---|
| 0 | success; `preflight`: no check failed (warnings allowed) |
| 1 | a step or check failed; the output names the next action |
| 64 | usage error (bad flag, inline secret, unknown check id, no answers and no terminal) |
| 65 | invalid data (`estate.yml`, answers that are wrong or contradict the instance, a missing required secret) |
| 69 | host unsupported or a prerequisite missing (Python, git, venv, PyYAML, or no skapp validator in the framework) |
| 70 | internal error, or the subcommand is not implemented in this release |
| 75 | try again later: another run holds the lock, or a human action is pending (`up`) |
| 77 | not root |
| 78 | no instance at `--instance` (run `init`) |

`--json` prints exactly one object on stdout and nothing else there:

```json
{"tool": "sk-estate", "version": "skstacks-v2.26.39", "command": "preflight",
 "instance": "/srv/estate", "ok": false, "exit_code": 1,
 "summary": {"pass": 18, "warn": 1, "fail": 1, "skip": 2},
 "checks": [{"id": "cf.acme_token", "status": "fail", "title": "...", "detail": "...",
             "next_action": "...", "evidence": {}}],
 "steps": [], "needs_human": null, "next_action": "..."}
```

`checks` is filled by `preflight` (and later `doctor`), `steps` by `init` (each step
`{id, status, changed, verified, detail, next_action}`) and later `up` and `down`.
`next_action` is the first failing check's fix, or null. No secret ever appears in the
output.

### Testing sk-estate

`tools/test_sk_estate_*.py` run with the rest of the tools suite
(`python -m pytest -q tools`; CI `tools-tests`, which has only pytest and PyYAML). They
use a fake `ansible-vault` on `PATH`, a fake git, a fake host and a fixture Cloudflare
transport (`tools/sk_estate_testkit.py`); nothing touches the network, a real Cloudflare
account or this machine's interfaces. Two tests use the real `ansible-vault` and `git`
when installed and skip otherwise.
