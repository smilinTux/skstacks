# Starter estate: independent security review (SE-12)

An agent that wrote none of the starter code attacked a kept lab estate built by `sk-estate`
and reported what it found. This page is the public summary. Findings that would help an
attacker against estates already running are withheld here until a fix ships; the full detail
is kept privately with the maintainers.

- Framework under test: tag `skstacks-v2.26.44`.
- Estate: one lab virtual machine, profile `tunnel`, Tailscale on (against a lab headscale),
  four sample apps (one behind the SSO gate, one public, one private to the tailnet, one host
  process published through the edge).
- Around it: a stand-in for the Cloudflare edge and tunnel broker, a stand-in tunnel connector,
  and a separate machine acting as an outside party with a port scanner. Lab domain
  `estate.example.test`. No real Cloudflare account, tailnet or internet service was involved.
- Date: 2026-12-08.

## Status at a glance

| Severity | Count | Status |
|---|---|---|
| Critical | 0 | |
| High | 1 | open, details withheld until fixed |
| Medium | 3 | open |
| Low | 5 | open |
| Info | 6 | open (most are proposed accepted risks) |

The card is done when every High is fixed and re-tested. This review re-tests each fix against
the same probes.

## What was tested

1. **Forged Host and forwarding headers through the tunnel path**: other hostnames carried into
   the tunnel (the dashboard name, the apex, a foreign domain, a private name with a trailing
   dot), case and port variants of a gated name, forged `X-Forwarded-Uri`, `X-Forwarded-Host`,
   `X-Original-URL`, `X-Rewrite-URL`, `X-Forwarded-Proto`, `X-Forwarded-For` and `X-Real-Ip`.
2. **Gate bypass on the SSO-protected app**: static-looking paths, `//`, `%2e`, encoded
   traversal, path case, the outpost paths (`/outpost.goauthentik.io/...`), `HEAD`, a websocket
   `Upgrade`, a mismatched SNI and Host, absolute-URI requests, HTTP/1.0 without a Host.
3. **Private app and dashboard from outside the tailnet**: through the tunnel, and from the
   connector's own Docker network straight at Traefik with forged client addresses.
4. **Authentik exposure**: initial setup, enrollment and recovery flows, the API without a
   session, debug and metrics paths.
5. **Direct container access**: published ports, Swarm publishing modes, every overlay network
   and who can reach what on it (using throwaway containers as stand-ins for a compromised app,
   connector or edge), and access to the Docker API.
6. **Secrets on disk and in process lists**: the vault password file, the instance directory,
   `/var/data`, logs, the journal, shell history, cloud-init data, Docker state, service
   environment, `ps` and `/proc/*/environ` as an unprivileged user. Secret values were never
   printed; searches reported file names and modes only.
7. **World-readable files and default-open mistakes**: keys, env files, ACME storage, the
   Traefik API and dashboard, CrowdSec LAPI, metrics endpoints, SSH, the Docker API, the host
   firewall and Tailscale settings.
8. **Outside port scan**: a full TCP scan and a UDP scan of the common ports from the outside
   machine, plus IPv6 link-local on the same segment. Only the `tunnel` profile was live; the
   `tailnet` and `direct` profiles are reasoned from code (see below).

## What held

- The SSO gate: every bypass attempt on the gated app (all paths, methods, websocket upgrade,
  forged forwarding headers, absolute URIs, mismatched SNI) ended in a redirect to sign-in.
- Forged Host through the tunnel: the connector's ingress refuses any name it does not list;
  names that are not proxied are refused at the edge.
- Private apps and the dashboard: they match only tailnet client addresses, read from the TCP
  peer, never from `X-Forwarded-For` or `X-Real-Ip`. Forged values from the connector's network
  got 404.
- Forwarding headers: `X-Forwarded-Host`, `-Uri`, `-Method`, `-Prefix`, `-Port`, `-Server` and
  `X-Real-Ip` are removed at the entrypoint before routing and forward-auth.
- Authentik: initial setup is closed after install, no enrollment or recovery flow is linked to
  sign-in, the user API refuses requests without a session.
- Outside scan, tunnel profile: only SSH (key-only) answers. 80, 443, 8082, the Swarm ports and
  every other TCP port are filtered; direct HTTP(S) with any Host times out.
- Secrets at rest: the vault password file is root-only and its contents appear in no other
  file, log, journal entry, command line or process environment. The instance directory, the
  tunnel token, ACME storage and the SSO env files are root-only. No secret appears in any
  command line. No Docker TCP listener. Tailscale SSH, routes, exit node, serve and funnel are
  off, and the auth key is gone after login.
- Host firewall: every chain ends in a drop for new connections; tailnet source addresses
  arriving on any other interface are dropped before routing.

## Findings

### High

- **H-1 (open): withheld until fixed.** Details will be published here with the fix.

### Medium

- **M-1 (open): SSO secrets are plain environment variables, in more containers than need
  them.** The Authentik signing key, database password, first-admin password and a
  non-expiring bootstrap API token are literal env values on the SSO server and worker, and
  through a shared env file also on its database and cache containers. Anything that reads the
  Docker API, or a pasted `docker inspect`, gets them; the bootstrap token alone is SSO admin
  through the public API. Proposed fix: revoke the bootstrap token and drop the bootstrap env
  once the first sign-in is proven, split the env file per service, and move the rest to Swarm
  secrets with Authentik's `file://` syntax, behind a knob for existing estates.
- **M-2 (open): the SSO containers run as the host's first user id.** No user namespace
  remapping is configured and the SSO image's default uid is used, which on a stock install is
  the first login account. That account can read the SSO processes' environment (M-1) without
  sudo. Proposed fix: a dedicated, reserved uid for the SSO services, or user namespace
  remapping in the starter's Docker configuration.
- **M-3 (open): apps share one network with each other and with the SSO and CrowdSec
  services, and the host firewall trusts Docker bridges.** A container of any app (a public one
  included) reaches the backends of gated and private apps directly, without SSO or a tailnet
  address, and reaches every host-process app, host SSH and the Swarm manager port. The gate and
  the private allow list only exist in Traefik. Proposed fix: one edge network per app (Traefik
  joins each, apps join only their own), and in the host firewall accept only the ports the host
  must serve to containers, not every port.

### Low

- **L-1: the CrowdSec bouncer trusts `X-Forwarded-For` from the app network**, so a compromised
  app can pose as any client address (ban evasion, log poisoning). Trust only the connector's
  network.
- **L-2: Traefik's access log is world-readable** (visitor addresses, URLs, user agents).
  Create the log directory 0750 and rotate with 0640.
- **L-3: Traefik runs as root in its container.** Run it as a non-root user with
  `NET_BIND_SERVICE`.
- **L-4: metrics endpoints are unauthenticated on shared networks** (Traefik's metrics
  entrypoint is reachable from the connector's network and the app network; the SSO and CrowdSec
  metrics from the app network), and the metrics port is published in every profile (closed by
  the host firewall). Put metrics on a monitoring-only network and publish the port only on
  request.
- **L-5 (reasoned, not live-tested): `firewall.enabled: false` is accepted outside the `tailnet`
  profile.** `doctor` flags it, but with the firewall off the edge ports answer on every
  interface (Swarm cannot bind one address) and the Swarm control and VXLAN ports face the LAN.
  Refuse it without an explicit acknowledgement, or always keep the Swarm and metrics ports
  closed.

### Info (proposed accepted risks unless noted)

- **I-1: the error-pages image is built locally and tagged `latest`.** Tag it with a source
  hash so it is reproducible.
- **I-2: SSH answers on every address in the default tunnel profile.** Key-only; `doctor` warns.
  Proposed: accept, or default `ssh.tailnet_only: true` when Tailscale is on.
- **I-3: a forged `X-Forwarded-Proto` through real Cloudflare cannot be tested in the lab** (the
  edge stand-in overwrites it like Cloudflare). No bypass in the lab; stays on the live list.
- **I-4: overlay networks are created attachable.** Only root or the docker group can attach;
  making internal-only networks non-attachable would be a cheap extra wall.
- **I-5: without Tailscale, the dashboard is public behind SSO for any SSO account.** Fine with
  one admin; bind a group once users are added.
- **I-6: a few Authentik endpoints answer publicly** (`/api/v3/root/config/`, the health probe,
  a 500 from the forward-auth endpoint called without forwarding headers). Authentik defaults,
  no data, no bypass.

## Profiles

- `tunnel` (live): results above.
- `tailnet` (not live in this review): the SSO name is private as well, the firewall is
  mandatory, and a tailnet peer reaches only 80, 443 and SSH (the lab harness proves 8082 and the
  Swarm ports closed to a peer). Every tailnet device, shared-in ones included, reaches
  `private` apps without SSO; use `private-sso` where that matters.
- `direct` (not live in this review): 80 and 443 are open to everyone; private apps and the
  dashboard still match only tailnet client addresses, and unknown Hosts get the catch-all 404,
  as the connector-network tests above show for the same Traefik configuration.

## Not tested, on purpose

Credential guessing or brute force against the SSO, any change that would alter the running
estate, and anything outside the lab network.
