# SKStacks Error Pages Service

## Overview

The SKStacks Error Pages service serves the branded HTML page Traefik shows for
4xx and 5xx responses (the `error-pages@file` middleware) and for catch-all routes.
Every one of those pages goes to anonymous visitors.

## What the page shows

By default (`ERROR_PAGES_DEBUG` off): the status code, a title and a short
message, with "Go Home" and "Go Back" links. Nothing about the host, the
container, the cluster or the request. The server makes no Docker API call and
the page has no debug markup, hidden or not.

## Debug panel (opt-in, `ERROR_PAGES_DEBUG=on`)

Set the role knob `ERROR_PAGES_DEBUG: on` (`skfence.ERROR_PAGES_DEBUG` or
`skfenceha.ERROR_PAGES_DEBUG`) to add a collapsible debug panel. It is hidden by
CSS only: anyone who gets an error page can read it in the page source. Use it
for a troubleshooting window, never on an edge reachable from the internet.

The panel opens with **Ctrl+D** (Cmd+D on Mac), a triple-click on the error code,
or the toggle button. It holds:

- Request: status code, path, method, client IP, user agent, timestamp (escaped)
- Container: ID, name, service name, image, hostname
- Node: ID, hostname, role, node name, labels, address
- Environment: app env, cluster name, domain
- System: uptime, memory usage, CPU usage
- Cluster (skfenceha only, read through the Docker API proxy): all nodes and
  all networks
- A JSON dump of the above

Never in the panel: swarm join tokens or their prefixes, the swarm cluster ID,
volumes, services or stacks, or anything read from other containers.

## Architecture

- **Service**: a Python `http.server` that fills `error.html` per request, in one
  pass, so a request field that looks like a placeholder (a User-Agent of
  `{{ debug_json }}`) is shown as text and never expanded. Its `Server` header is
  `error-pages`, with no Python version.
- **Template**: `error.html.j2`, copied as is (not rendered by Ansible). The
  debug panel's CSS, markup and script sit between `debug-panel` marker
  comments; the server cuts them out when the panel is off.
- **Docker API access (skfenceha, panel on only)**: `error-pages-docker-proxy`,
  a read-only docker-socket-proxy on a private internal network shared with
  error-pages alone. Allowed: GET on `NODES`, `NETWORKS`. Off: `POST`, `SWARM`,
  `CONTAINERS`, `SERVICES`, `VOLUMES`, `EVENTS`, `VERSION`, `PING`. `SERVICES`
  is off because each section is a path prefix: it would also serve every
  service's full spec (env included) and `/services/<id>/logs`. The
  server finds its own node from `NODE_ID` (the Swarm template `{{.Node.ID}}`),
  so it needs no container inspect. With the panel off, the proxy and its
  network are not deployed.
- **skfence (single node)**: no Docker API proxy for error-pages, panel on or
  off; the panel's cluster sections stay empty.

## Configuration

Environment variables (set by the stack file from the role knobs):

- `PORT`: server port (default 8080)
- `ERROR_PAGES_DEBUG`: `on` to render the debug panel; anything else, or unset, is off
- `SOCKET_PROXY_URL`: the Docker API proxy (skfenceha with the panel on); unset means no Docker API calls
- `NODE_ID`: this task's Swarm node ID (skfenceha with the panel on)
- `APP_ENV`, `CLUSTERNAME`, `DOMAIN`: shown in the panel

## Deployment

Deployed by the skfence or skfenceha playbook. The image is built on the node
that runs it and tagged with a hash of this directory, so a change here rolls
the service on the next deploy. Files land in
`/var/data/config/<stack>-{env}/error-pages/`.

## Rollback

Do not `docker service rollback <stack>-{env}_error-pages` after a deploy that
changed the panel: it restores the previous service spec, which can bring the old
debug panel back. Redeploy the previous framework pin or knob value instead.

## Troubleshooting (panel on)

If the panel shows "unknown" values:
1. Check the proxy runs: `docker service ps <stack>-{env}_error-pages-docker-proxy`
2. Check the service logs: `docker service logs <stack>-{env}_error-pages`
3. Check `ERROR_PAGES_DEBUG=on`, `SOCKET_PROXY_URL` and `NODE_ID` are in the
   service env: `docker service inspect <stack>-{env}_error-pages`

## Branding

The error pages use the SKStacks logo from:
- `https://smilinTux.org/logos/skstacks-banner.png`

If the logo fails to load, it hides without breaking the page layout.
