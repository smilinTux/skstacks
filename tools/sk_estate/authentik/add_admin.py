# Add the bootstrap admin to the forward-auth admin group, inside Authentik, idempotently.
#
# Run with `ak shell` in an sksso worker container (sk-estate `gate.admin`, DESIGN D11), the
# same pattern as sksso's forward_auth_attach.py. No secret is read or printed.
#
# Input: env SKESTATE_ADMIN, JSON {"mode": "add" | "query", "group": "<group name>", "user": "<username>"}.
# Output: one status line starting `admin: `. The last such line is one of:
#   admin: ok (added)             the user was put in the group now
#   admin: ok (already a member)  nothing to do (group.users.add is idempotent)
#   admin: member / admin: absent query mode only
#   admin: waiting ...            the blueprint or the first-start bootstrap has not run yet (retry)
#   admin: refused ...            a state that must not be changed (do not retry)
import json
import os

from authentik.core.models import Group, User


def done(line):
    print(line)
    raise SystemExit(0)


cfg = json.loads(os.environ["SKESTATE_ADMIN"])
group = Group.objects.filter(name=cfg["group"]).first()
if group is None:
    done(f"admin: waiting (group {cfg['group']!r} is not in Authentik yet; the worker has not applied the blueprint)")
user = User.objects.filter(username=cfg["user"]).first()
if user is None:
    done(f"admin: waiting (user {cfg['user']!r} does not exist yet; the first-start bootstrap has not run)")
if not user.is_active:
    done(f"admin: refused (user {cfg['user']!r} is inactive)")
is_member = group.users.filter(pk=user.pk).exists()
if cfg["mode"] == "query":
    done("admin: member" if is_member else "admin: absent")
if is_member:
    done("admin: ok (already a member)")
group.users.add(user)
done("admin: ok (added)")
