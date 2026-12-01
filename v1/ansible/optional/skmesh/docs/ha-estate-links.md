# HA estate links: two meshes, two bridges, zero dropped pings

Two sovereign skmesh (NetBird) meshes, each with its own management server and its own owner, joined by **two independent WireGuard bridges** that back each other up. Pull the live bridge out from under running traffic and the clients move to the other one without losing a packet.

| Measured 2026-12-01, probe at 5 pings/s | Result |
|---|---|
| Live link withdrawn, site A clients to site B | **600 of 600 pings delivered, 0 lost**, longest pause 0.36 s |
| Live link withdrawn, site B clients to site A | **600 of 600 pings delivered, 0 lost**, longest pause 1.0 s |
| Primary link restored | no flap: clients stay on the twin, no second switch |
| Tunnel killed on a live gateway, heal every 60 s | 284 pings lost (about 57 s) |
| Same, heal every 10 s (this pattern) | **13 pings lost (about 2.6 s)** |

Names below are placeholders: `site-a` and `site-b`, gateways `gw-a1`, `gw-a2`, `gw-b1`, `gw-b2`, documentation address ranges. Code: [`src/estate-link/`](../src/estate-link/). Tests: `v1/tests/test_skmesh_estate_link.py`.

## Why

Two estates that must stay separate (separate owners, separate data, separate admins) still need a few narrow paths between them: an operator laptop that manages both, a backup heartbeat, a monitoring probe. Merging the meshes would hand each side the other's whole network. A single WireGuard bridge keeps them apart but makes one gateway, one tunnel and one port mapping a single point of failure for every cross-estate path.

This pattern keeps the separation and removes the single point of failure:

- **Two bridges, two gateway pairs.** Link A is `gw-a1` to `gw-b1`, link B is `gw-a2` to `gw-b2`. Different hosts, different `/30`, different UDP port. Nothing is shared but the internet uplink.
- **One NetBird HA route per direction.** The same destination network is published through both gateways with equal metric. Each client picks one and moves to the other when its route or routing peer goes away.
- **Deny by default, both ways.** Each side decides exactly which of its hosts the other side may reach, by host name.
- **Self-healing tunnels and an alert per state change.** NetBird cannot see a dead tunnel behind a live gateway, so each gateway checks its own tunnel every 10 seconds.

## The picture

```mermaid
flowchart LR
  subgraph A["site-a mesh (own management server)"]
    CA(["clients"])
    GA1["gw-a1"]
    GA2["gw-a2"]
  end
  subgraph B["site-b mesh (own management server)"]
    GB1["gw-b1<br/>allowlist by name"]
    GB2["gw-b2<br/>allowlist by name"]
    HB(["allowed hosts"])
  end
  CA -- "HA route: site-b CIDR<br/>via gw-a1 OR gw-a2" --> GA1
  CA -.-> GA2
  GA1 == "link A<br/>WireGuard udp 51830" ==> GB1
  GA2 == "link B<br/>WireGuard udp 51831" ==> GB2
  GB1 --> HB
  GB2 --> HB
  W["estate-link-watch<br/>(cron)"] -. "handshake age" .-> GB1
  W -. "handshake age" .-> GB2
```

Each client uses one gateway at a time (solid line). The other is warm standby (dotted). The reverse direction (site B clients reaching listed site A hosts) works the same way through a second HA route that site B publishes through `gw-b1` and `gw-b2`.

## How it works

### 1. The links

Each link is a plain point-to-point WireGuard interface (`wg-estate`) between one gateway on each side:

- The **listening** side ([`wg-estate.listen.conf.example`](../src/estate-link/wg-estate.listen.conf.example)) owns a UDP port. If the site has no static port forward, [`estate-link-upnp.sh`](../src/estate-link/estate-link-upnp.sh) renews a UPnP mapping from a timer.
- The **dialling** side ([`wg-estate.dial.conf.example`](../src/estate-link/wg-estate.dial.conf.example)) holds the endpoint and `PersistentKeepalive = 25`, so the tunnel stays up through NAT and re-handshakes about every 2 minutes.
- Both ends masquerade. A host on site B sees traffic from site A as coming from its own gateway's mesh address, so neither mesh needs routes to, or ACL entries for, the other's address space.
- Link B is a copy of link A on the second gateway pair, with its own `/30` and its own port.

### 2. The HA route

On each mesh, publish the other site's network (or, tighter, the exact `/32`s you expose) as a NetBird route with **both** gateways as routing peers, same network ID, same metric, masquerade on. Put both gateways in one group (for example `estate-gateway`) so policies can name them once.

NetBird treats two routes with the same network ID as a high-availability set. Each client selects one routing peer. When that route is withdrawn or that peer leaves the mesh, the client moves to the other. That is the whole failover mechanism: no VRRP, no floating IP, no BGP.

### 3. Deny by default, by name

- **Dialling side:** FORWARD from the link into the mesh accepts only the listed `/32`s plus replies. INPUT from the link accepts only replies. The other site can reach nothing else, including the gateway itself.
- **Listening side:** FORWARD from the link into the mesh jumps to an `ESTATE-ALLOW` chain and drops everything else. [`estate-allow-sync`](../src/estate-link/estate-allow-sync) fills that chain from a file of **host names** ([`estate-allow.hosts.example`](../src/estate-link/estate-allow.hosts.example)), resolved from `netbird status --json` every 2 minutes.

Names, not IPs, because NetBird gives a host a new mesh address whenever it is re-enrolled (a rebuild, a profile switch). A hand-kept IP list goes stale without a sound. The sync script is fail-safe: if NetBird cannot be read, or no name resolves, the chain is left as it is.

### 4. Self-heal

NetBird sees gateways, not tunnels. A gateway whose WireGuard link has died still looks healthy to the mesh, so its clients keep sending into a black hole. [`estate-link-heal`](../src/estate-link/estate-link-heal) runs on every gateway every 10 seconds:

- **Interface gone** (wg-quick stopped or crashed): restart it at once.
- **Interface up, newest handshake older than 5 minutes** (port mapping lapsed, NAT state lost, public IP changed): renew the port mapping first on the listening side, then restart, at most once per 10 minutes.

The 10 second tick is not a guess. With a 60 second timer a killed tunnel cost 57 seconds of traffic. With 10 seconds it cost 2.6.

### 5. Watch

[`estate-link-watch`](../src/estate-link/estate-link-watch) runs from cron on any host that can reach the gateways over SSH. It reads each link's newest handshake and sends one alert when a link goes down and one when it comes back, grouped per link, so a flapping link does not flood the room. If the room is shared with people from only one estate, keep the alert text neutral (no names or addresses from the other side). The shipped text already is.

## Failure matrix

| What fails | Who notices | What clients see |
|---|---|---|
| A gateway's route is withdrawn (maintenance, admin) | NetBird management | **Nothing.** Measured: 0 of 600 pings lost, longest pause 0.36 to 1.0 s |
| A gateway host leaves the mesh (power, reboot, netbird stopped) | NetBird marks the peer disconnected | A short pause while clients switch to the twin |
| The tunnel dies on a live gateway | `estate-link-heal` (10 s) | Up to one heal tick of loss for clients on that gateway. Measured: 2.6 s |
| The WAN path or port mapping dies behind a live gateway | `estate-link-heal` after 5 min, `estate-link-watch` after 10 min | Clients on that gateway lose the path until the heal fixes it or an operator withdraws that route. Clients on the twin are unaffected |
| Both links down | `estate-link-watch` alerts for both | Nothing crosses. The estates stay isolated (fail closed) |
| A host on the allowlist is re-enrolled with a new mesh IP | `estate-allow-sync` (2 min) | At most 2 minutes without access to that one host |

## What it is not: bonding

Two bridges give you **failover, not double throughput**:

- Each site usually has one internet uplink. Two tunnels over one uplink share its bandwidth.
- NetBird HA is active/standby **per client**. A client uses one routing peer at a time.
- Each gateway masquerades, so a flow is pinned to the path it started on.

You can still **spread load**: give different client groups different preferred gateways (a lower metric on the route through `gw-a1` for one group, through `gw-a2` for the other). Each group then fails over to the other's gateway.

**Established TCP across a switch is cut.** Because both ends masquerade, the far host sees a new source address after a failover, and the old connection cannot continue. In the test, an SSH session streaming a line every 0.2 s stopped at the switch, while pings and every new connection went straight through the twin. Use tools that reconnect on their own for long sessions across estates: `autossh` or `mosh` for shells, `rsync --partial` with a retry for copies, client retry for API calls.

## Security model in one screen

- The two meshes never trust each other's management server. Nothing is merged, no peer is shared.
- Each side publishes only what it chooses. The dialling side exposes `/32`s, and the listening side exposes host names.
- Nothing can start a connection to a gateway from across the link (INPUT allows replies only).
- Masquerade on both ends: neither mesh learns the other's addresses.
- Every allowlist change is logged to the journal with what was added and what was removed.
- Alerts carry no data from the other estate.

## Build it

1. **Pick the pairs.** Two gateways per site, on different hardware if you have it. Each one must be a NetBird peer of its own site's mesh, have IP forwarding on, and have `wireguard-tools`. The listening gateways also need `miniupnpc` if there is no static port forward.
2. **Keys and links.** On each gateway: `umask 077; wg genkey > /etc/wireguard/estate.key; wg pubkey < /etc/wireguard/estate.key`. Write `/etc/wireguard/wg-estate.conf` from the example for its side, with link A on `100.64.255.0/30` and UDP 51830, and link B on `100.64.255.4/30` and UDP 51831. Then `systemctl enable --now wg-quick@wg-estate`.
3. **Open the port** on the listening gateways (host firewall plus a port forward, or the UPnP timer with `PORT=` set per link).
4. **Allowlist.** Install `estate-allow-sync` with its service and timer on both listening gateways, and give them the same `/etc/wireguard/estate-allow.hosts`.
5. **HA routes.** On each mesh, add the route through both gateways (same network ID and metric, masquerade on), and a policy from the client group to the gateway group.
6. **Heal and watch.** Install `estate-link-heal` with its service and timer on all four gateways. `/etc/default/estate-link-heal` sets `IFACE=wg-estate`, plus `UPNP_UNIT=` on the listening side. Add `estate-link-watch` to cron on a monitoring host with `GATEWAYS="A:ops@gw-b1:wg-estate B:ops@gw-b2:wg-estate"`.
7. **Prove it.** Run the drill below before calling it done.

## Prove it: the failover drill

Ping across the bridge at 5 per second, withdraw the route of whichever link is carrying traffic, wait, restore it, and count:

```bash
# 1. which link is live? compare wg transfer counters before and after a short ping burst
ssh gw-a1 sudo wg show wg-estate transfer; ssh gw-a2 sudo wg show wg-estate transfer

# 2. probe: 600 pings at 5/s (2 minutes), with timestamps and "no answer" lines
ping -D -O -i 0.2 -c 600 <host on site-b> > drill.txt &

# 3. at ~30 s withdraw the live route; at ~75 s restore it (NetBird API, admin token)
API=https://<site-a management>/api; H="Authorization: Token $TOKEN"
r=$(curl -s -H "$H" $API/routes/$ROUTE_ID)
curl -s -X PUT -H "$H" -H 'Content-Type: application/json' $API/routes/$ROUTE_ID \
  -d "$(echo "$r" | jq 'del(.id) | .enabled=false')"
# ... later, the same with .enabled=true

# 4. count
wait; tail -2 drill.txt; grep -c 'no answer' drill.txt
```

The second drill kills a tunnel on the live gateway (`sudo wg-quick down wg-estate`) and checks that the heal brings it back within one tick. Measured: 2.6 s of loss.

## Operate

| Task | Command |
|---|---|
| Link state, one gateway | `sudo wg show wg-estate latest-handshakes` (an epoch; healthy is under ~150 s old) |
| Heal history | `journalctl -t estate-link-heal --since today` |
| Allowlist changes | `journalctl -t estate-allow-sync --since today`, live chain `sudo iptables -S ESTATE-ALLOW` |
| Watch output | the cron log of `estate-link-watch` |
| Take a gateway out for maintenance | disable its route entry on both meshes first, and clients move with zero loss; re-enable afterwards |

**Troubleshooting.**
- Handshake never happens: check the listening port forward (`upnpc -l` lists are partial, so trust the result line of `upnpc -a`), the host firewall, and that each side has the other's public key.
- A host is unreachable from across the bridge: is it in `estate-allow.hosts`, and is it a NetBird peer right now? The sync logs `unresolved <name>`.
- Traffic does not move on failover: both route entries must have the same network ID. Two different network IDs are two routes, not an HA pair.

## Roadmap

- **Route self-withdrawal.** When the heal finds a dead WAN path behind a live gateway, withdraw that gateway's route entry through the NetBird API so clients move at once instead of waiting for the tunnel. This needs a narrowly scoped management token on the gateways, which is a security decision per estate.
- **Ansible tasks** to install the units from inventory instead of by hand.
- **sknet flows** on both links, so the cross-estate traffic is visible per link (see the sknet multi-hop pattern).
