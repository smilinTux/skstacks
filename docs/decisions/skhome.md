# skhome: household manager (property, vehicles, warranties, receipts)

| | |
|---|---|
| **Status** | `built` |
| **Pick** | HomeCenter `3.3.0` (PolyForm Noncommercial 1.0.0, source-available; MIT before 2026-10-24) |
| **Runner-up** | Homebox |
| **Role** | [`v1/ansible/optional/skhome`](../../v1/ansible/optional/skhome/README.md) |
| **Last reviewed** | 2026-12-03 |

## What this slot is for

One place for the paperwork of running a household: properties and rooms,
vehicles and their service history, appliances and equipment, warranties and
insurance, receipts and manuals (with OCR search), costs and maintenance
reminders, optionally family health records. Users are the household. It
replaces spreadsheets, a drawer of receipts and several single-purpose apps.

## What we required

- **Scope**: assets, vehicles, warranties, documents and reminders in one
  app, not five.
- **License**: OSI open source preferred.
- **SSO**: native OIDC, or a clean fit behind Authentik forward auth.
- **Footprint and backup**: one container, an app-native backup that is safe
  while the app runs.
- **Privacy**: no phone-home; any AI feature works with a local model.
- **Upstream health**: active releases, more than one maintainer.

## Contenders

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| HomeCenter | PolyForm Noncommercial 1.0.0 since 2026-10-24 (was MIT) | 1 container, SQLite | Local accounts only; forward auth in front (`AUTH_MODE: sso`) | Widest scope (properties, vehicles, equipment, warranties, insurance, OCR documents, health), own verified backup engine, no phone-home | Not open source any more; commercial use needs permission; 2 contributors and a repo four months old; no OIDC | **Pick** |
| Homebox (sysadminsmedia fork) | AGPL-3.0 | 1 binary, SQLite or Postgres | Native OIDC with group restriction | Open source, active (v0.27.1, 2026-10-23), labels, locations, warranties, QR labels | Inventory first: no vehicle service log, no OCR document search, no reminders engine of HomeCenter's depth | Runner-up |
| Grocy | MIT | 1 container (PHP), SQLite | Reverse-proxy header auth, LDAP; no OIDC | Pantry, chores, batteries, meal planning, a household ERP | Food and chores first, weak on assets and documents | Considered: complements rather than replaces |
| LubeLogger | MIT | 1 container, LiteDB or Postgres | Native OIDC (one provider) | Best vehicle maintenance log, fuel, reminders | Vehicles only | Considered: add beside, for vehicle-heavy households |
| Snipe-IT | AGPL-3.0 | App + MySQL | SAML native | Mature asset management with check-in and check-out | Built for IT departments; heavy and wrong-shaped for a home | Rejected |

## Why the pick

1. **Scope**: HomeCenter covers the whole job in one app, including vehicle
   service records and OCR search over receipts and manuals, which otherwise
   takes Homebox plus LubeLogger plus a document store.
2. **Backup**: its own backup engine (`scripts/backup.ts`, verified by
   `scripts/backup-verify.ts`) runs safely beside the live SQLite file, and
   the role schedules it in a sidecar.
3. **Privacy**: no network call unless an admin turns on SMTP or a cloud AI
   provider.
4. **SSO** is solved at the edge: `AUTH_MODE: sso` puts Authentik forward
   auth in front of HomeCenter's own login.

## Weaknesses and the license change

HomeCenter **relicensed from MIT to PolyForm Noncommercial 1.0.0 on
2026-10-24**, before the `3.3.0` release we pin. That license is
source-available, not OSI open source: personal and household use is
allowed, use by or for a business needs the author's permission. The role
README still describes it as MIT and needs correcting. An operator who runs
skhome for a client or inside a company must clear that first or use the
runner-up. Add a bus factor of two, a project started in 2026-07, and login
with no OIDC (users sign in twice behind forward auth).

## When we would switch

- To **Homebox** for any commercial or client deployment, or for every
  estate if HomeCenter's terms tighten again, its releases stop for six
  months, or a third maintainer never appears. Pair it with **LubeLogger**
  when vehicle records matter.
- Keep HomeCenter while it remains free for household use and is the only
  app that covers the whole scope.

## Screenshots

![HomeCenter dashboard on a fresh install](img/skhome/homecenter-local-dashboard.webp)

*HomeCenter dashboard right after first sign-in, showing its modules. Our
local test instance, `ghcr.io/yatzin/homecenter:3.3.0`, empty sample install,
captured 2026-12-03.*

## Sources

- HomeCenter: https://github.com/yatzin/home-center, LICENSE
  https://github.com/yatzin/home-center/blob/main/LICENSE, license change commit
  https://github.com/yatzin/home-center/commits/main/LICENSE, releases
  https://github.com/yatzin/home-center/releases (3.3.0, 2026-11-20)
- PolyForm Noncommercial 1.0.0: https://polyformproject.org/licenses/noncommercial/1.0.0
- Homebox: https://github.com/sysadminsmedia/homebox/releases, original
  (archived) https://github.com/hay-kot/homebox
- Grocy: https://github.com/grocy/grocy (v4.7.1, 2026-09-04)
- LubeLogger: https://github.com/hargata/lubelog/releases (v1.7.5, 2026-11-19),
  OIDC https://docs.lubelogger.com/Advanced/OpenID
- Snipe-IT: https://github.com/grokability/snipe-it/releases (v8.8.5, 2026-12-02)
