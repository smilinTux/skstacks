# skhostfw

A host firewall in its own nftables table, `table inet skhostfw`. It is a node-local
baseline: new connections from outside are dropped unless a port is listed, and the
tailnet interface is never trusted. It is not a swarm stack and runs no container: the
play installs `nftables`, one rules file and one systemd unit on every node.

It does three things the other host tooling does not:

- It closes ports that Docker publishes (Traefik's metrics port 8082, any later published
  port) as well as host listeners, which UFW alone does not (see "Docker, nftables and UFW").
- It never edits Docker's chains or `DOCKER-USER`, never runs `flush ruleset`, and survives
  Docker restarts, because Docker never touches a table that is not its own.
- It adds the tailnet anti-spoof rule that the `private` app visibility depends on: a packet
  with a tailnet source address that arrives on any other interface is dropped before
  Traefik can see it.

Nothing changes for an instance that does not run this play: no other role, template or
playbook references it.

## Deployment

```bash
ansible-playbook -i envs/prod/inventory.ini \
  framework/v1/ansible/optional/skhostfw/deploy_skhostfw-prod.yml \
  --vault-password-file ~/.vault_pass_env/.<instance>_prod_vault_pass
```

The play targets `swarm_managers:swarm_workers` (every node). Override with
`-e skhostfw_hosts=<group or pattern>`. Running it enables the firewall: with an empty or
absent vault map you get the defaults below (SSH from anywhere, nothing else open to the
outside). Vault: `optional/group_vars/<env>/skhostfw-<env>_vault.yml`, map `skhostfw:`. Every
key is optional.

On each host it installs:

| Path | Mode | What |
|---|---|---|
| `/etc/skhostfw/skhostfw.nft` | 0600 | the whole ruleset, the one the unit loads at boot; it only ever holds a ruleset that was loaded and confirmed (see "Safety") |
| `/etc/skhostfw/skhostfw.nft.staged` | 0600 | where the play renders the new ruleset (checked with `nft -c`) and loads it from; moved onto the live path after the confirmation, and left in place, harmless, when the run fails |
| `/etc/systemd/system/skhostfw.service` | 0644 | oneshot, `RemainAfterExit`, `Before=network-pre.target`; `ExecStop` deletes only this table |

The rules file starts with `table inet skhostfw` and `delete table inet skhostfw`, then
defines the table afresh, so `nft -f` replaces it atomically and can be rerun at any time.
A change is applied with `nft -f` on the staged file, so there is no moment without rules.

## Keys

| Key | Type | Default | Meaning |
|---|---|---|---|
| `PUBLIC_TCP_PORTS` | list of int | `[]` | Open to everyone: host processes (input hook) and published container ports (forward hook, matched on `ct original proto-dst`). The starter sets `[80, 443]` in the `direct` shape only. |
| `SSH_PORT` | int | `22` | The SSH port. |
| `SSH_ALLOW_FROM` | `any`, `tailnet` | `any` | `tailnet`: SSH only on the tailnet interface. Needs `TAILNET_ENABLED: true`, and the play refuses unless `tailscale status --json` reports `Running` on the host. |
| `TAILNET_ENABLED` | bool | `false` | Renders the anti-spoof rules, UDP 41641 (Tailscale direct) and the tailnet port rules. It is a switch, not a probe: the unit runs before `tailscale0` exists, and `iifname` is a string match that needs no interface. |
| `TAILNET_INTERFACE` | string | `tailscale0` | The tailnet interface name (a Headscale tailnet is the same). No wildcard. |
| `TAILNET_CIDRS` | list | Tailscale's CGNAT range and IPv6 prefix (see `vars/defaults.yml`) | Anti-spoof: a packet from one of these ranges that arrives on any interface other than `TAILNET_INTERFACE` (and `lo`) is dropped in `prerouting` at priority `raw`. |
| `TAILNET_TCP_PORTS` | list of int | `[80, 443]` | The only new TCP connections accepted on the tailnet interface (input, and forward by `ct original proto-dst`), besides SSH and `EXTRA_ALLOW`. |
| `TRUSTED_INTERFACES` | list | `[lo, docker0, docker_gwbridge, "br-*"]` | New connections arriving on these are accepted. A trailing `*` is a wildcard. **Never the tailnet interface**: the play refuses any entry that covers it, wildcards included. |
| `BRIDGE_POLICY` | `open`, `restricted` | `open` | `open` (the historical behaviour): every `TRUSTED_INTERFACES` entry is accepted wholesale on the input hook, so a container reaches host SSH, the Swarm manager port and any host listener. `restricted`: only `lo` is accepted wholesale; a container on a Docker bridge reaches sockets on the host itself only on the `BRIDGE_ALLOW` ports, never SSH, `PUBLIC_TCP_PORTS` or `EXTRA_ALLOW` (those accepts come after a bridge drop). Container ports published on the node's address are not host sockets: see "Container access to the host". The forward hook is unchanged either way, so container egress and container to container traffic stay open. See "Container access to the host". |
| `BRIDGE_ALLOW` | list of `{proto, port, iface}` | DNS (53 udp and tcp) | `restricted` only: the ports a container may reach on the host. `iface` is optional and names one `TRUSTED_INTERFACES` entry (not `lo`); without it the rule covers every bridge entry. The play refuses `SSH_PORT`, 2377, 7946 and 4789 here. List the port of each `host`-kind skapp app with `iface: docker_gwbridge`. Listing it replaces the default, so keep the DNS entries if the host serves DNS to containers. Only ports listed here (and ICMP) are reachable from a bridge: SSH, `PUBLIC_TCP_PORTS` and `EXTRA_ALLOW` entries do not apply to bridges in restricted mode. |
| `EXTRA_ALLOW` | list of `{proto, port, from}` | `[]` | `proto` is `tcp` or `udp`, `port` 1 to 65535, `from` is `any`, `tailnet` (the tailnet interface only, needs `TAILNET_ENABLED`) or a CIDR (IPv4 or IPv6). |
| `STATE` | `present`, `absent` | `present` | `absent` stops and disables the unit, deletes the table and removes the unit, the rules file and `/etc/skhostfw/`. |

### Shapes

Direct (a machine with a public address; the starter's `direct` profile):

```yaml
skhostfw:
  PUBLIC_TCP_PORTS: [80, 443]
```

Tunnel (traffic reaches the host only through an outbound tunnel connector; nothing is open
to the outside except SSH, which you can also take away with the next shape):

```yaml
skhostfw: {}
```

Tailnet (nothing public; SSH, 80 and 443 only from tailnet peers):

```yaml
skhostfw:
  TAILNET_ENABLED: true
  SSH_ALLOW_FROM: tailnet
```

Direct plus tailnet, with one extra rule per source kind:

```yaml
skhostfw:
  PUBLIC_TCP_PORTS: [80, 443]
  TAILNET_ENABLED: true
  EXTRA_ALLOW:
    - {proto: tcp, port: 9100, from: tailnet}
    - {proto: udp, port: 514, from: 192.0.2.0/24}
```

## What the ruleset does

Three base chains in `table inet skhostfw` (IPv4 and IPv6 together):

| Chain | Hook and priority | Rules, in order |
|---|---|---|
| `prerouting` | `prerouting`, `raw` | only when `TAILNET_ENABLED`: drop tailnet-range sources that did not arrive on the tailnet interface or `lo` |
| `input` | `input`, `filter - 10` | drop invalid; accept established and related; accept `TRUSTED_INTERFACES`; accept ICMP and ICMPv6; accept DHCP replies (`udp sport 67 udp dport 68`, and `ip6 saddr fe80::/10 udp sport 547 udp dport 546`); SSH per `SSH_ALLOW_FROM`; UDP 41641 (when `TAILNET_ENABLED`); `PUBLIC_TCP_PORTS`; `TAILNET_TCP_PORTS` on the tailnet interface; `EXTRA_ALLOW`; **drop every other new connection** |
| `forward` | `forward`, `filter - 10` | the same shape without SSH, DHCP and 41641: published container ports are accepted only for connections Docker translated (`ct status dnat`) and matched on `ct original proto-dst`, the port the client dialled before the translation |

The DHCP accepts are explicit because the reply to a broadcast or multicast request is not
reliably matched by conntrack as related, so "established, related" alone would let a lease
lapse. `lo` is exempt from the anti-spoof drop because the host reaches its own tailnet
address over loopback.

What is closed to the outside and to tailnet peers: Traefik's metrics and ping port 8082,
the Swarm ports (2377, 7946, 4789), any host application bound to `0.0.0.0` and any
container port published later. What stays open is exactly what you list, plus SSH and the
trusted interfaces.

## Container access to the host

With `BRIDGE_POLICY: open` any container on the node reaches every host listener: SSH, the Swarm
manager port 2377 and each `host`-kind skapp app on the `docker_gwbridge` gateway address. With
`restricted`, the input hook accepts `lo` wholesale and, from the other `TRUSTED_INTERFACES`, only
the `BRIDGE_ALLOW` ports (plus ICMP). Then a `ct state new drop` for those bridge interfaces comes
before the SSH, `PUBLIC_TCP_PORTS` and `EXTRA_ALLOW` accepts. Those accepts do not look at the
interface, so without that drop a container would still reach host SSH (the default
`SSH_ALLOW_FROM: any`), every `PUBLIC_TCP_PORTS` port and every `EXTRA_ALLOW` entry with
`from: any`. **In restricted mode a bridge reaches a socket on the host itself only if `BRIDGE_ALLOW` lists
it**, whatever the rest of the configuration says (a `from: <cidr>` entry still matches a source
address, so a container address inside that CIDR is dropped here all the same).

**The limit covers host sockets only.** A container port published on the node's own address
(Traefik's 80 and 443, a published metrics port; in the `direct` profile that is
`PUBLIC_TCP_PORTS` 80 and 443) is not a host socket: Docker's DNAT rule translates the connection and it takes the forward hook,
which this role leaves unchanged and which accepts bridges. So containers on `docker0` and user
`br-*` networks still reach published container ports exactly as in open mode. The DNAT rule skips
traffic that arrives on the published container's own bridge: for a Swarm host-mode published port
(Traefik) that is `docker_gwbridge` (`! -i docker_gwbridge ... -j DNAT`), so a Swarm overlay
container is not translated, lands on the input hook and is dropped unless listed; for a plain
compose-published port it is that container's own `docker0` or `br-*`, so a container on the same
bridge calling the node's address is dropped the same way. Restricting forwarded traffic is not
part of this setting.

- Swarm itself does not need bridge access: node to node traffic (2377/tcp, 7946/tcp and udp,
  4789/udp VXLAN) arrives on the node's real interface, and the routing mesh DNATs inside the
  ingress network namespace and forwards (the forward hook, unchanged), so none of it is
  an input-hook accept from a bridge. Published ports reach containers through forward.
- A host-kind app's route points at the `docker_gwbridge` gateway, which Traefik reaches from its
  `docker_gwbridge` endpoint. Add its port to `BRIDGE_ALLOW` with `iface: docker_gwbridge` or the
  route stops answering. Traefik cannot be told apart from other Swarm containers by source
  address (they all sit on the same `docker_gwbridge` subnet), so the port is open to every
  container that has a `docker_gwbridge` endpoint, not only to Traefik; containers on `docker0` or
  a compose `br-*` network no longer reach it.
- Check the result on a lab host before the first production run: `nft list chain inet skhostfw
  input`, then a container-side `nc -vz <gateway> 22` must fail and the edge must still answer.

**Known consumers that `restricted` breaks, and the line each needs** (add it to `BRIDGE_ALLOW`
and rerun the play):

| Consumer | Why it stops | `BRIDGE_ALLOW` entry |
|---|---|---|
| A container calling this node's own address on 443 (the host-mode Traefik), for example an app's OIDC back-channel to the SSO's public URL, in every profile that publishes 443 from the host-mode Traefik (direct, tunnel and tailnet) | A container on a Swarm overlay network reaches that address through `docker_gwbridge`, where Traefik's host-mode port lives and which Docker's DNAT rule skips, so the packet arrives on the input hook and is dropped (containers on `docker0` or a `br-*` network are translated and unaffected; a compose-published port is skipped only for containers on its own bridge) | `{proto: tcp, port: 443, iface: docker_gwbridge}` (add the same for 80 if used) where needed |
| skmon's metrics scrape of the agent (Alloy) on the data node, from `docker_gwbridge` (skmon's own firewall script allows it, `AGENT_PORT`, default 12345) | New connections from the bridge fall to the bridge drop | `{proto: tcp, port: 12345, iface: docker_gwbridge}` (your `AGENT_PORT`) on the data node |
| sknet's live path, where a container reaches the node's sknet proxy (see `sknet/live.yml`, "docker_gwbridge subnet") | Same | the proxy's port with `iface: docker_gwbridge` on the nodes that run it |
| Any other host service a container uses on the bridge gateway (metrics exporter, local registry, database on the host) | Same | its port, with the narrowest `iface` that works |

`sk-estate doctor` (`host_apps.bind`) warns, with the exact line, when `overrides.skhostfw` sets
`BRIDGE_POLICY: restricted` and a `kind: host` app's port has no `BRIDGE_ALLOW` entry on
`docker_gwbridge`; without it the app answers 503/504 while the firewall step reports success.

## Docker, nftables and UFW

**Why UFW alone does not work.** Docker publishes a port with a DNAT rule in the `nat`
table (`prerouting`, the `DOCKER` chain). By the time the packet reaches the filter hooks
its destination is the container's address, not the host's, so the kernel routes it to the
`forward` hook and it never visits `input`. UFW's `allow` and `deny` rules live in the
`input` path (and, for routed traffic, in a forward chain Docker's own rules sit ahead of),
so `ufw deny 8082` does not stop a published 8082. The widely copied `DOCKER-USER` chain is
the iptables answer, but it belongs to Docker's ruleset and is rewritten when Docker
restarts.

**What this role does instead.** It hooks `forward` (and `input`) in its own table at
priority `filter - 10`, ahead of the iptables-nft `FORWARD` chain Docker and UFW use at
priority `filter`. Within one hook a `drop` in any base chain is final, while an `accept`
only ends that chain, so the later Docker and UFW chains still run on what this role
accepts and can never undo what it drops. Because the table is not Docker's, Docker
restarts and Swarm redeploys leave it alone and nothing in this role needs `DOCKER-USER`.
It is loaded at boot by its own unit, before the network comes up.

**Only translated connections pass the forward accepts.** Every forward port accept starts with `ct status dnat`. Without it a neighbour on the same network could route straight to a container's bridge address (for example port 80 of a container) and skip the edge, which only newer Docker versions block themselves. Host-mode and ingress-mode publishing are both DNATed in the host namespace, so neither is affected.

**Published ports are matched on the published port.** `ct original proto-dst` is the
destination port before DNAT. Port 8082 published to a container's 8080 is matched as 8082,
and `PUBLIC_TCP_PORTS` lists the ports clients dial, not the container ports.

**Host-mode and ingress publishing.** skfence publishes 80 and 443 in Swarm host mode.
Docker realises a host-mode port as an ordinary port mapping on the task's container
(DNAT in the `nat` table, plus `docker-proxy` for connections from the host itself), which
is the same path as `docker run -p`, so it is filtered by `forward` as described. A port
published through the routing mesh (ingress mode) is DNATed to the ingress namespace on
`docker_gwbridge` and is also filtered by `forward`. This is how Docker's networking is
expected to behave and is what the lab check below exercises; no unit test can prove it.

**What it does not filter.**

- Anything arriving on a trusted interface: container to host (only with `BRIDGE_POLICY: open`;
  `restricted` limits it to `BRIDGE_ALLOW`), container to container
  across bridges and every outbound connection from a container. Trust is by interface
  name, so a host with another bridge technology (libvirt, LXC) needs that bridge in
  `TRUSTED_INTERFACES` or its guests are cut off from the network through this host.
- Established and related traffic, and ICMP.
- Layer 7. An open port is as exposed as the application behind it.
- Docker with `iptables: false` or a Docker that publishes with its own nftables backend:
  there is then no iptables DNAT to the container, and the `forward` rules still apply to
  whatever Docker forwards, but verify with the lab check.
- Traffic that another node forwards through this host on the tailnet (a subnet router or
  exit node): it arrives on the tailnet interface, which is not trusted, so it is dropped
  unless `EXTRA_ALLOW` opens it.

**UFW.** It may stay installed. The play warns when UFW is active: a UFW allow does not
open a port this role drops, and UFW never filters published container ports, so keeping
both only makes the picture harder to read. The play also warns when `nftables.service` is
enabled and `/etc/nftables.conf` contains `flush ruleset`, which would delete this table
at boot if it ran after `skhostfw.service`.

**Several nodes.** The play refuses when it targets more than one host (or `-e skhostfw_nodes=N` says the cluster has N, which you need when you `--limit` to one node) unless `EXTRA_ALLOW` opens all four Swarm ports (`tcp/2377`, `tcp/7946`, `udp/7946`, `udp/4789`, each `from` the nodes' CIDR, never `any`) or `-e skhostfw_multi_node_ok=true` is passed. A multi-node Swarm needs 2377/tcp, 7946/tcp and udp, and 4789/udp
between nodes, which this role closes. Add them to `EXTRA_ALLOW` with the other nodes'
CIDR as `from`, or do not run the role on a multi-node cluster until you have. The
single-node starter needs none of them.

## Carrier-grade NAT warning

Tailscale's CGNAT range is also the address space many ISPs use for carrier-grade NAT (and
some cloud and VPN providers use it internally). The anti-spoof rule drops tailnet-range
sources that do not arrive on the tailnet interface, so a default gateway, nameserver or
interface address inside that range would be cut off. With `TAILNET_ENABLED` the play reads the
default route, the resolvers and the interface addresses and refuses, naming what it found. The
fix is to set `TAILNET_CIDRS` to the ranges your tailnet really uses, excluding those addresses.

## Safety

- The ruleset is rendered to `/etc/skhostfw/skhostfw.nft.staged` and checked with `nft -c`
  (as the template `validate`), so a syntax error leaves the running firewall and the live rules
  file as they were. The live file `/etc/skhostfw/skhostfw.nft` is written once, by a rename of
  the staged file, after the load is confirmed (below). Until then it still holds the last
  confirmed ruleset, so a controller that dies mid-run, or a rollback that fires, can never leave
  rules on disk that load at the next boot without having been confirmed.
- `--check --diff` still shows the real change. A task renders the same template against the live
  path in forced check mode (it never writes) and reports changed only when the live file would
  differ; `--diff` (or `--check --diff`) prints that delta, and a plain run prints no ruleset line,
  so allowed ports and ranges stay out of job logs. The staging render itself never reports a change or a diff, so a rerun
  with nothing to change is `ok`, and a first install shows the whole ruleset once.
- SSH is always accepted unless `SSH_ALLOW_FROM: tailnet`, and that setting is refused
  unless Tailscale reports `Running`. Established SSH sessions survive the change, but a new
  one has to come over the tailnet: run the play from a tailnet peer or the console.
- Commit-confirm: over a remote connection the play arms a transient systemd timer
  (`skhostfw-rollback`, 120 seconds) before it loads the rules. If the timer fires it
  disables the unit and deletes only this table, so the host is reachable again and a reboot
  does not re-lock it. The play then loads the staged rules (`nft -f` on the staging file),
  reconnects (`meta: reset_connection`), runs a trivial task and stops the timer (a rollback that already fired and finished leaves no timer, so
  `systemctl stop` exits 5; the play accepts that and the table check reports it). Stopping the
  timer does not stop a rollback service that has already started, so the play then reads
  `skhostfw-rollback.service` and fails the host unless it is `inactive` (a service that started
  just before the cancel could delete the table after the checks below). Only after that does it
  check the table, move the staged file onto the live path, enable the unit for boot and
  reload the unit once from the live file (byte for byte the ruleset just confirmed, so the unit
  reports active as it always has). If the table is missing at the check the rollback fired before
  the host confirmed (the rules cut the connection, or a slow run with many hosts outran the
  timer): the play fails that host and re-applies nothing, because loading rules with no rollback
  armed could cut the connection for good, and the live file is left as it was. Rerun with fewer
  hosts at a time (`--limit` or `serial`). Commit-confirm is skipped when `ansible_connection` is
  `local`; the table check, the move and the enable still run.
- Partial runs are refused. The play fails at its first task when `--tags` or `--skip-tags`
  is used, because a partial run can skip the guards, the rollback or the confirmation and leave
  rules written or loaded that were never confirmed. `-e skhostfw_partial_ok=true` bypasses
  this for experts. The vault and defaults tasks are tagged `always`, so even an allowed
  partial run reads the instance's vault; without the vault only the role defaults apply (SSH
  on the SSH port, nothing else open). The load, the table check, its failure, the move and the
  boot-time enable all carry the `units` tag (and no other), so whatever runs the load also runs
  the check: skipping `post-deploy` only skips the UFW and `nftables.service` warnings. The move
  onto the live path and the enable only run when the table check ran and found the table. One
  partial run stays refused even with the override: one that would load rules without rendering
  them (`--tags units` without `config`, or `--tags tagged`, `--tags all,config` and the like
  with `config` skipped). The load only ever comes from the staged file the same run rendered,
  and the refusal comes before the first change, so the host is left untouched.
- `--start-at-task` is refused: it skips every task before the named one, the always-tagged vault
  load and guards included, so the play would run on the role defaults (SSH only) and drop every
  port the instance vault opens. The first task sets a marker, and a guard right after the vault
  merge fails the run when the marker is missing. What stops the run depends on where it starts
  and on the ansible-core version: on older cores a start inside the pre-tasks reaches the guard;
  on ansible-core 2.20 a start inside the pre-tasks drops all of them (the named task too), and a
  start inside `tasks:` skips every pre-task on any version, so the run fails on an undefined `fw`
  at the first task instead. Either way it stops before any change.
- If a run is interrupted after the cancel but before the move, the host runs the new rules while
  the live file, and so the next boot, still hold the old confirmed set. A rerun fixes it.
- A tag list in an instance's `ansible.cfg` counts as a partial run. `skip = ...` or `run = ...`
  under `[tags]` (or `ANSIBLE_SKIP_TAGS`, `ANSIBLE_RUN_TAGS` in the environment) is read as
  `--skip-tags` or `--tags`, so the play will refuse every run until the list is removed or
  `skhostfw_partial_ok=true` is passed. Run this play from a directory whose `ansible.cfg` has no `[tags]` list.
- The play refuses when `ansible_port` differs from `SSH_PORT`, and, with `SSH_ALLOW_FROM:
  tailnet`, when `ansible_host` is not inside `TAILNET_CIDRS` (a remote play must come over the
  tailnet).
- Tailnet-only SSH needs console access as a way back: if Tailscale does not come up after a
  reboot, nothing else accepts SSH.
- A failed load at boot leaves no table, which fails open (everything the host and Docker
  allow is reachable). `doctor` should check `systemctl is-failed skhostfw` and `nft list table
  inet skhostfw`.
- `STATE: absent` removes the table, the unit, the rules file and `/etc/skhostfw/`; nothing else is touched.

## Verification

Unit tests (`v1/tests/test_skhostfw_render.py`) render the direct, tunnel and tailnet shapes
through real Ansible and assert the exact rules, check each ruleset with `nft -c` where
that is permitted, and cover what the play refuses (the tailnet interface in
`TRUSTED_INTERFACES`, tailnet SSH with no running Tailscale, bad ports, CIDRs and
protocols). What only a host can prove (the drop reaching published ports, surviving a
Docker restart and a reboot, lease renewal) is a lab check.
