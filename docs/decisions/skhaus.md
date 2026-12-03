# skhaus: home automation hub (devices, automations, local control)

| | |
|---|---|
| **Status** | `v2 design` |
| **Pick** | Home Assistant `2026.12.0` (Apache-2.0), Container install |
| **Runner-up** | openHAB |
| **Role** | none yet in v1; v2 skwire pack [`v2/skwire/packs/skhaus.py`](../../v2/skwire/packs/skhaus.py), design in [`v2/docs/skhaus-skmedia-design.md`](../../v2/docs/skhaus-skmedia-design.md) |
| **Last reviewed** | 2026-12-03 |

## What this slot is for

One local hub that talks to the lights, sensors, locks, thermostats, cameras and
energy meters in a home, runs automations without a vendor cloud, and gives the
household one app. It replaces the per-vendor clouds (and their apps) that most
smart devices ship with. Users are the household and, through its API, other
services (an NVR, an agent, a flow tool).

The name: v1 `skhome` is the HomeCenter household manager (properties, vehicles,
warranties, receipts), a different job. This slot was called `skhome` in early v2
drafts and is now `skhaus` so the two never collide.

## What we required

- **Local control**: automations keep working with the internet down; no account
  needed to run it.
- **Device coverage**: Zigbee, Z-Wave, Matter (over Wi-Fi and Thread), MQTT, ESPHome
  and the long tail of vendor LAN APIs, without paid add-ons.
- **License**: OSI open source; no subscription for local features.
- **Upstream health**: frequent releases, a large maintainer base, a foundation
  rather than one vendor.
- **Container fit**: an official image; what it needs from the host (radios,
  multicast, host networking) spelled out.
- **API**: REST and WebSocket with long-lived tokens, so skwire can wire Frigate,
  Node-RED and agents to it.
- **Backup**: one config directory plus a built-in backup format.

## Contenders

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| [Home Assistant](https://www.home-assistant.io/) | Apache-2.0 | one Python container plus optional sidecars (Matter server, Z-Wave JS UI, Zigbee2MQTT) | own accounts; no OIDC in core (community integrations exist); forward auth breaks the mobile app | widest integration catalog, monthly releases, Open Home Foundation stewardship, first-class Matter and Thread, local voice | Container install has no app store and no built-in Thread border router; needs host networking for discovery | **Pick** |
| [openHAB](https://www.openhab.org/) | EPL-2.0 | one JVM container, heavier at idle | own accounts; reverse proxy auth | mature rules engine, strong Java binding model, vendor-neutral foundation, good fit for wired KNX and Modbus installs | smaller community and integration catalog, slower Matter work, steeper setup | Runner-up |
| [ioBroker](https://www.iobroker.net/) | MIT (js-controller) | Node.js controller plus one process per adapter | own accounts | huge adapter catalog in the German-speaking market, good visualisation options | adapters vary widely in quality and license, docs largely German | Considered |
| [Domoticz](https://www.domoticz.com/) | GPL-3.0 | light C++ binary | own accounts | very light, runs on small boards, long history | small team, dated UI, thinner Matter and modern device support | Rejected: device coverage |
| [FHEM](https://fhem.de/) | GPL-2.0 | Perl process, light | basic auth only | extremely flexible, strong in 433 MHz and German hardware, rolling `update` | Perl configuration, steep learning curve, small and mostly German community | Rejected: usability and community size |
| [Homey Self-Hosted Server](https://homey.app/) | proprietary, paid licence | one container (host network, privileged) | Homey cloud account | polished app and Flow editor, runs on your own hardware since December 2025 | not open source, account and licence required, Zigbee and Z-Wave only through a separate Homey Bridge | Rejected: not open source |

## Why the pick

1. **Device coverage**: Home Assistant has the largest integration catalog of any
   open source hub and ships Matter 1.5 device types (2026.12 added Matter closures
   as covers), Thread, ZHA, Z-Wave JS and ESPHome support in core.
2. **Local first, no subscription**: everything runs locally; the paid Nabu Casa
   service (renamed Home Assistant Link in 2026) is only remote access, off-site
   backups and cloud voice.
3. **Upstream health**: monthly releases (2026.12.0 on 2026-12-02), owned by the
   non-profit Open Home Foundation.
4. **API for wiring**: REST and WebSocket APIs with long-lived tokens are exactly
   what the skwire pack uses to connect Frigate, Node-RED and agents.
5. **Container install is supported**: since the 2025 deprecation, Home Assistant
   OS and Home Assistant Container are the only supported install methods; Core
   (Python venv) and Supervised lost support with 2025.12, and 32-bit builds
   (i386, armhf, armv7) stopped. SKStacks uses Container so each sidecar (MQTT,
   Frigate, Matter server) stays a separate, swappable service instead of an in-HA
   app.

## Why there is no v1 Swarm role yet

The v1 framework is Docker Swarm. Home Assistant fits Swarm badly today:

- **USB radios**: Zigbee, Z-Wave and Thread sticks are host devices. Swarm services
  cannot be given `--device` cleanly, and the stick pins the service to one node,
  which defeats rescheduling. Network coordinators (Ethernet Zigbee or Thread
  border routers) avoid this but are not what most homes have.
- **mDNS and multicast**: discovery, HomeKit, Chromecast, Sonos and Matter all need
  multicast on the home LAN. Swarm overlay networks do not carry it.
- **Host networking and IPv6**: Matter needs local IPv6 and multicast to reach
  devices, so Home Assistant and its Matter server run with host networking. Swarm
  services cannot publish behind Traefik and use the host network at the same time
  in the way the other v1 roles do.

So skhaus is a v2 design: a skwire pack that wires Home Assistant to Mosquitto,
Frigate, Zigbee2MQTT and Node-RED, aimed at a single home node (plain Docker or a
k3s node with host networking) rather than the Swarm. A v1 role would only make
sense as a pinned single-node, host-network service, and nobody needs that yet.

## When we would switch

openHAB is the runner-up. We would revisit if Home Assistant changed its license
or made local features depend on a paid service, if the Open Home Foundation
stopped funding core development, or if an install needs deep KNX or Modbus
building automation where openHAB's bindings are stronger.

## Screenshots

![Home Assistant demo dashboard with rooms, energy, climate and update cards](./img/skhaus/home-assistant-demo-overview.webp)

Public demo at https://demo.home-assistant.io/, captured 2026-12-03.

## Sources

Checked 2026-12-03.

- Home Assistant 2026.12 release notes: https://www.home-assistant.io/blog/2026/12/02/release-202612/
- Home Assistant releases (2026.12.0, 2026-12-02): https://github.com/home-assistant/core/releases
- License (Apache-2.0): https://github.com/home-assistant/core/blob/dev/LICENSE.md
- Installation methods: https://www.home-assistant.io/installation/
- Deprecating Core and Supervised installs and 32-bit systems (2025-05-22): https://www.home-assistant.io/blog/2025/05/22/deprecating-core-and-supervised-installation-methods-and-32-bit-systems/
- Matter integration (IPv6, mDNS, Thread needs HA OS 10+, standalone Matter server unsupported): https://www.home-assistant.io/integrations/matter/
- Matter server rewrite (python-matter-server archived at 8.1.2): https://github.com/home-assistant-libs/python-matter-server
- matterjs-server (Apache-2.0, v1.6.1 on 2026-11-25): https://github.com/matter-js/matterjs-server
- Home Assistant Cloud renamed to Home Assistant Link: https://www.home-assistant.io/blog/2026/10/07/release-202610/
- openHAB releases (5.2.5 on 2026-11-18): https://github.com/openhab/openhab-distro/releases
- ioBroker js-controller releases (v7.2.5 on 2026-10-05): https://github.com/ioBroker/ioBroker.js-controller/releases
- Domoticz releases (2026.4 on 2026-10-01): https://github.com/domoticz/domoticz/releases
- FHEM (6.5, 2026-10-24, GPL-2.0): https://fhem.de/fhem.html
- Home Assistant OIDC is not in core (community request thread): https://community.home-assistant.io/t/open-letter-for-improving-home-assistants-authentication-system-oidc-sso/494223
- Homey Self-Hosted Server (released December 2025, Homey Bridge for radios): https://en.wikipedia.org/wiki/Homey_(smart_hub)
