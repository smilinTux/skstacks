# Point the embedded outpost at the estate's SSO host, inside Authentik, only when it has none.
#
# Run with `ak shell` in an sksso worker container (sk-estate `gate.admin`), the same pattern as
# add_admin.py and sksso's forward_auth_attach.py. An empty authentik_host makes Authentik fall back
# to http://localhost, so every sign-in redirect goes there. No secret is read or printed.
#
# Input: env SKESTATE_OUTPOST, JSON {"mode": "set" | "query", "outpost": "<name>", "host": "<url>"}.
# Output: one status line starting `outpost: `. The last such line is one of:
#   outpost: ok (set)                 authentik_host was empty and is now the given host
#   outpost: ok (already set: <url>)  a value is there (ours or an operator's): left alone
#   outpost: set / outpost: empty     query mode only
#   outpost: refused ...              empty, and the outpost is not the embedded one (managed field): never written
#   outpost: waiting ...              the outpost is not in Authentik yet (retry)
import json
import os

from authentik.outposts.models import Outpost

EMBEDDED = "goauthentik.io/outposts/embedded"


def done(line):
    print(line)
    raise SystemExit(0)


cfg = json.loads(os.environ["SKESTATE_OUTPOST"])
outpost = Outpost.objects.filter(name=cfg["outpost"]).first()
if outpost is None:
    done(f"outpost: waiting (outpost {cfg['outpost']!r} is not in Authentik yet)")
conf = dict(outpost._config or {})
current = str(conf.get("authentik_host") or "").strip()
if cfg["mode"] == "query":
    done("outpost: set" if current else "outpost: empty")
if current:
    done(f"outpost: ok (already set: {current})")
if outpost.managed != EMBEDDED:  # a standalone outpost is the operator's: read it, never write it
    done(f"outpost: refused (outpost {cfg['outpost']!r} is not the embedded outpost and has no authentik_host)")
conf["authentik_host"] = cfg["host"]
outpost._config = conf
outpost.save()
done("outpost: ok (set)")
