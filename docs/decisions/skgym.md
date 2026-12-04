# skgym: gym and body-weight tracker

| | |
|---|---|
| **Status** | `built` |
| **Pick** | openGym `1.4.5` (AGPL-3.0-or-later; bundled exercise media licensed separately) |
| **Runner-up** | wger |
| **Role** | [`v1/ansible/optional/skgym`](../../v1/ansible/optional/skgym/README.md) |
| **Last reviewed** | 2026-12-03 |

## What this slot is for

Plan weekly routines, follow a guided workout set by set on a phone at the
gym, log body weight, and see progress over time. Users are household
members and friends, on their phones first. It replaces Hevy, Strong and
similar subscription apps that keep training history on someone else's
server.

## What we required

- **Phone-first UX**: installable PWA (and ideally an Android app), fast
  logging with one hand between sets, offline tolerant.
- **Sign-in people keep using**: passkeys or a long session, not a password
  typed at the gym; the phone app must keep working behind SSO.
- **License**: OSI open source.
- **Footprint and backup**: small, with data that can be archived as files.
- **Import**: bring history from the app people are leaving.
- **Upstream health**: active releases.

## Contenders

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| openGym | AGPL-3.0-or-later (exercise stills and animations licensed to openGym only) | 2 containers (nginx web, Node API), no DB (JSON files) | Own accounts with passkeys; forward auth on the app shell, API path left to the app | Polished phone-first PWA plus Android app, guided workouts, Hevy import, very active (1.4.6 on 2026-12-02) | Young project (repo created 2026-07), one lead developer; JSON-file storage, a database is only on the roadmap; media license forbids redistributing the web image | **Pick** |
| wger | AGPL-3.0 | Django app + Postgres (+ Redis, Celery for sync jobs) | Not documented for external OIDC; forward auth works | Mature (since 2010s), large exercise database, nutrition plans, REST API, Android app | Heavier stack; workout logging UX is less fluid on a phone | Runner-up |
| Workout.cool | MIT | Next.js + Postgres | Own auth | Modern UI, exercise library | Last tagged release v1.3.2 (2025-12-07); recent work targets the hosted site's ads and premium tier | Rejected: self-host path looks neglected |
| Endurain | AGPL-3.0 | App + Postgres | Own auth | Active (v0.21.2, 2026-11-27), Strava-like | Built for GPS activities (runs, rides), not strength training | Rejected: different job |
| Workout Tracker (jovandeginste) | MIT | 1 container | Own auth | Light, GPX import, active | GPS activities, not sets and reps | Rejected: different job |

## Why the pick

1. **Phone-first**: openGym is the best gym-floor experience in the group:
   guided sets, rest timers, a PWA plus an Android app, passkey sign-in.
2. **SSO without breaking the app**: the role puts Authentik forward auth on
   the app shell and leaves the API path to openGym's own passkey sessions,
   so the phone app and pairing keep working.
3. **Footprint and backup**: two small containers, no database server; the
   role's backup sidecar tars `/data` on a schedule.
4. **License**: AGPL code; the role references upstream images and vendors
   nothing, which also respects the exercise media license.

Weaknesses we accept: a very young project with a single lead (bus factor
close to one) whose GitHub star count rose unusually fast, so judge it by its
commits and releases rather than its stars; data kept as JSON files until
the planned database lands; two replicas of the API are impossible by
design. Our pin `1.4.5` trails `1.4.6` (2026-12-02).

## When we would switch

- To **wger** if openGym's releases stop for three months, its lead steps
  away, or its license or media terms change in a way that blocks
  self-hosting.
- Revisit when openGym moves to a database (backup method changes) or ships
  OIDC login.

## Screenshots

![openGym home screen with the weekly plan](img/skgym/opengym-demo-home.webp)

*openGym home: this week's plan, today's workout and monthly challenges.
Public demo at https://opengym.ch/demo/, captured 2026-12-03.*

## Sources

- openGym: https://github.com/DuarteSantos8/openGym, releases
  https://github.com/DuarteSantos8/openGym/releases (1.4.6, 2026-12-02),
  demo https://opengym.ch/demo/
- wger: https://github.com/wger-project/wger/releases (2.7, 2026-09-03)
- Workout.cool: https://github.com/Snouzy/workout-cool
- Endurain: https://github.com/joaovitoriasilva/endurain
- Workout Tracker: https://github.com/jovandeginste/workout-tracker
