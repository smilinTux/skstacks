# Starter estate requirements, measured

The short table (minimum and recommended CPU, RAM and disk) is in the "Requirements" section
of the [quickstart](./QUICKSTART.md). This page holds the numbers behind it. Nothing here is
estimated: a figure is either measured, with the run that measured it, or listed as not
measured.

## Accounts you need

| Account | Needed for | What you make there |
|---|---|---|
| Cloudflare (the free plan is enough) | Every estate | Your domain added as a zone, and two API tokens ([how](./QUICKSTART.md#create-your-cloudflare-tokens)) |
| Tailscale | Only the optional add-on (`private` apps, a tailnet-only dashboard, SSH over the tailnet) and the `tailnet` profile | An auth key, or a login link you approve ([TAILSCALE.md](./TAILSCALE.md)) |

The default setup (the `tunnel` profile, Cloudflare door alone, admin pages behind the login)
needs the Cloudflare account and nothing else.

## How it was measured

Two consecutive clean runs of the starter lane, from a blank OS, on pure `main` (framework
`be661190`) with every lab workaround off. Both used one lab virtual machine: Ubuntu 24.04.5,
`x86_64`, 4 CPUs, 5925 MiB of RAM (5.8 GiB), a 38 GiB disk, no swap.

| Short name | Run id |
|---|---|
| R1 | `20261205T004009Z-starter` |
| R2 | `20261206T193850Z-starter` |

Memory per service is `docker stats` (the container's memory use, and its limit). Image sizes
are `docker system df -v`. Disk under `/var/data` is `du`. Per-service numbers come from the
capture script for R2 and from R1's driver record. Three points in time are used:

- **Healthy:** right after the first `up --execute`, before any example app is added.
- **Apps:** after three example apps were added.
- **Reboot:** idle, right after the whole machine rebooted and the services came back (R2 only;
  R1 did not record this point).

Two stand-ins in the lab matter. The door (`cloudflared`) was a lab stand-in image, not the
real Cloudflare connector, so its RAM and image size are **not** a measure of the real one.
The example apps are tiny `whoami` containers, so they say little about a real app.

## Totals

| Measure | R1 | R2 |
|---|---|---|
| First `up --execute` to healthy | 679 s | 742 s |
| Memory in use (`free`, whole machine) healthy, apps, reboot | 1663, 1743 MiB, reboot not recorded | 1767, 1853, 1479 MiB |
| Lowest free plus cache during the first `up` (5 s samples) | 4138 MiB of 5925 | 4222 MiB of 5925 |
| Sum of the 12 service containers' memory at healthy | 1002 MiB | 1001 MiB |
| CPU during the first `up`, averaged | 9% user, 3% system, 1% iowait | 11% user, 5% system, 2% iowait |
| Load average at healthy (1, 5, 15 min) | 0.46, 0.66, 0.44 | 0.61, 0.67, 0.46 |
| Disk used on `/` after the first `up` | 7.4 GiB of 38 | 7.4 GiB of 38 |
| `/var/lib/docker` healthy, apps | 4.9, 5.0 GiB | 4.9, 5.0 GiB |
| `/var/data` total healthy, end of run | 92 MiB, 102 MiB | 92 MiB, 102 MiB |

Notes on the table:

- The "sum of the 12 service containers" row adds up the per-service values below (R1 from its
  driver record, R2 from the capture script).
- The whole-machine memory row comes from R1's driver record and from R2's capture script. R2's
  driver record, read a little earlier, says 1662 and 1778 MiB for the same two points.
- The machine's memory in use is higher than the containers' sum because it includes the kernel,
  the Docker daemon and the other host services. That gap was not broken down.
- The lowest free plus cache means at most about 1.7 GiB (1787 MiB in R1, 5925 minus 4138, and
  1703 MiB in R2, 5925 minus 4222) was ever held by programs during the first `up`. Cache can be given back, so this is
  the figure that sets the RAM minimum.
- The first `up` used about 12 to 16 percent of the machine's CPU on average (user plus
  system). One sample (R2, apps) showed the gate's worker at 99.8% of one CPU while it settled after the apps were added.
- Free disk before the first `up` was 35.6 GiB in both runs (preflight); `df` showed 31G free
  afterwards (rounded), so the first `up` used about 5 GiB. That agrees with Docker plus
  `/var/data` above.

## Per service

Memory is the container's use in MiB. R1 and R2 columns are the "healthy" point.
"Reboot" is R2 only. The limit is the container's memory limit. Limits are ceilings, not
reservations: they add up to more than the machine's RAM, and the services use far less.

| Group | Service | R1 healthy | R2 healthy | R2 reboot | Limit |
|---|---|---|---|---|---|
| Edge | Traefik | 38.55 | 37.46 | 130.2 | 768 MiB |
| Edge | error-pages | 25.47 | 25.49 | 42.05 | 128 MiB |
| Edge | socket-proxy | 19.75 | 19.81 | 30.82 | 128 MiB |
| Edge | certs-dumper | 3.359 | 3.262 | 20.45 | 64 MiB |
| Shield | CrowdSec | 39.69 | 39.27 | 208.2 | 512 MiB |
| Gate | SSO server | 451 | 456.6 | 441.9 | 2 GiB |
| Gate | SSO worker | 307.8 | 303.5 | 323.6 | 1 GiB |
| Gate | Postgres | 87.73 | 87.48 | 92.21 | 2 GiB |
| Gate | Redis | 5.625 | 5.617 | 36.36 | 256 MiB |
| Gate | DB backup | 1.68 | 1.68 | 5.062 | 256 MiB |
| Door | cloudflared (lab stand-in) | 19.21 | 18.79 | 32.08 | 256 MiB |
| Sample app | hello | 1.695 | 1.645 | 1.684 | 512 MiB |

Disk per service. Image sizes are from R2's image map, read from the containers' recorded
image IDs after the run, on the same virtual machine with no image pulled or removed in between.
"Unique" is the part not shared with another image.

| Group | Service | Image size | Unique | Source |
|---|---|---|---|---|
| Edge | Traefik | 264 MB | 264.3 MB | R2 image map (unique size at the healthy point; a lab-only image shared 12.9 MB with it later) |
| Edge | error-pages | 206 MB | 23.57 MB | R2 image map; built on the estate from a Python base image, whose 184 MB base is counted once (2.2 MB unique) |
| Edge | socket-proxy | 83.7 MB | 83.65 MB | R2 image map |
| Edge | certs-dumper | 103 MB | 103.4 MB | R2 image map |
| Shield | CrowdSec | 648 MB | 648.5 MB | R2 image map |
| Gate | SSO server and worker | 1.9 GB | 1.897 GB | R2 image map. One image shared by both: count it once. About 40 percent of all image bytes |
| Gate | Postgres | 674 MB | 556.7 MB | R2 image map |
| Gate | Redis | 230 MB | 112.5 MB | R2 image map |
| Gate | DB backup | 665 MB | 665.3 MB | R2 image map |
| Door | cloudflared (lab stand-in) | 181 MB | 180.8 MB | R2 image map. Not the real connector |
| Sample app | hello and the other two apps | 19.2 MB | 19.19 MB | R2 image map. One image shared by all three |

Unaccounted for, so you can reconcile with `docker system df`: one untagged 70.4 MB Python image
that no container uses and that was not identified. A `traefik:latest` image (293 MB) appears at
the end of the runs; it came from a lab-only test and is not part of an estate, so it is left
out. `docker system df` showed 13 images and 4.928 GB at healthy in both runs (R1 and R2), and
14 and 5.208 GB at the end, which includes that test image.

Data under `/var/data`, per stack directory (`du`, R2):

| Stack | Healthy | Apps | Reboot |
|---|---|---|---|
| gate (`sksso-prod`) | 3.1 MiB | 3.1 MiB | 6.1 MiB |
| shield (`sksec-prod`) | 36 KiB | 36 KiB | 36 KiB |
| edge (`skfence-prod`) | 8 KiB | 8 KiB | 8 KiB |
| door (`skdoor-prod`) | 44 KiB | 44 KiB | 44 KiB |
| apps (`skapp-prod`) | 8 KiB | 16 KiB | 16 KiB |
| config | 532 KiB | 560 KiB | 560 KiB |
| logs | 40 KiB | 108 KiB | 256 KiB |
| runtime | 88 MiB | 88 MiB | 89 MiB |

`runtime` is the biggest directory under `/var/data` (88 to 89 MiB). The capture does not say
which service writes it, so it is not attributed. For R1, only the `/var/data` total was recorded,
not the directories.

## What common add-ons cost

Measured: three small example apps. The sample app `hello` is part of the first `up`; the runs
then added two more (one public, one private).

- Each app container used about 1.6 to 2.5 MiB of RAM (R1 and R2, "Apps" point), with a 512 MiB limit.
- The three apps share one 19.2 MB image, so they cost 19.2 MB of disk together.
- `/var/data` grew by 8 KiB for the apps directory and about 28 KiB for config in R2.
- Memory in use on the whole machine rose by 80 MiB (R1: 1663 to 1743) and 86 MiB (R2: 1767
  to 1853) when the apps were added. The two added apps are only about 4 MiB of that; the rest
  came from the other services settling (in R2, the gate's worker went from 303.5 to
  435.8 MiB at that point, and was back at 323.6 MiB after the reboot).

**Recommended once you add apps: 8 GiB of RAM.** This is guidance, not a measurement: the
starter estate alone held at most about 1.8 GiB, and a real app (and often its database) can
easily need several GiB more. Preflight checks only the starter estate's own floor (refuse
below 3 GiB, warn below 3.5 GiB), so it will not warn you about the apps you plan to add.

Not measured, so do not size from this page: any real application, a database for your own
app, the real Cloudflare connector, Tailscale's own footprint (it is inside the whole-machine
figures, not separated), the default setup without Tailscale (the measured runs had it on), any
optional stack outside the starter set, and `doctor` running.

## Growth

Measured over the 20 minutes or so of each run:

- **`/var/data`:** 92 MiB at healthy, 102 MiB at the end of both runs (R1 and R2). In R2 the gate's
  directory doubled from 3.1 to 6.1 MiB after the reboot.
- **Docker images:** `/var/lib/docker` went from 4.9 to 5.0 GiB when the apps were added, and
  stayed at 5.0 GiB. Reclaimable image space was 72.61 MB (1 percent) at healthy.
- **Container logs (R2, json-file):** 488 KiB in total at healthy (largest file 168 KiB), 672 KiB
  after the apps (largest 232 KiB), 108 KiB after the reboot, because the containers were
  recreated. R1 did not record log sizes.
- **Journal (R2):** 16.0 MiB at healthy and after the apps, 28.8 MiB after the reboot, in about
  18 minutes of a busy test run including a reboot. That is not a steady rate. R1 did not record it.

Not measured: growth over days or weeks (database, CrowdSec data, logs, journal), the cost of
updating images (an update leaves the old image until it is pruned, so disk goes up by the new
image's size first), certificate renewals, and whether every service caps its own log size.
The free-disk minimum of 10 GiB is about twice the 5 GiB the estate takes; it is a margin, not a
measured growth allowance. Watch `df` and `docker system df` on a real estate.
