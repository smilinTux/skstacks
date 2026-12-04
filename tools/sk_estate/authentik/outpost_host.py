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
#   outpost: refused ...              the outpost is not the embedded one (managed field): never written
#   outpost: waiting ...              the outpost is not in Authentik yet (retry)
import json
import os

from authentik.outposts.models import Outpost


def done(line):
    print(line)
    raise SystemExit(0)


cfg = json.loads(os.environ["SKESTATE_OUTPOST"])
outpost = Outpost.objects.filter(name=cfg["outpost"]).first()
if outpost is None:
    done(f"outpost: waiting (outpost {cfg['outpost']!r} is not in Authentik yet)")
if getattr(outpost, "managed", None) != "goauthentik.io/outposts/embedded":
    done(f"outpost: refused (outpost {cfg['outpost']!r} is not the embedded outpost; set its authentik_host in Authentik yourself)")
conf = dict(outpost._config or {})
current = str(conf.get("authentik_host") or "").strip()
if cfg["mode"] == "query":
    done("outpost: set" if current else "outpost: empty")
if current:
    done(f"outpost: ok (already set: {current})")
conf["authentik_host"] = cfg["host"]
outpost._config = conf
outpost.save()
done("outpost: ok (set)")
