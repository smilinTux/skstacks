"""The last step: a fast sweep that the estate is up and answers as its visibility says."""
from __future__ import annotations

from .. import settings as settings_mod
from .base import Outcome, Preview, Step, Verdict, curl_status, service_replicas, wait_until


class Verify(Step):
    id, title, always = "verify", "Final checks", True

    def preview(self, ctx):
        return Preview(False, "would run the final checks (services, the gate, every app's edge answer)")

    def apply(self, ctx):
        return Outcome(False, "the checks below are the whole step")

    def verify(self, ctx):
        from .stacks import edge_answers

        def probe() -> Verdict:
            have = service_replicas(ctx)
            if not have:
                return Verdict(False, "no Swarm services are running")
            short = [f"{n} {r}/{w}" for n, (r, w) in sorted(have.items()) if r < w]
            if short:
                return Verdict(False, "services below their replicas: " + ", ".join(short))
            host = settings_mod.sso_host(ctx.settings)
            code, _ = curl_status(ctx, host, "/-/health/live/")
            if code != 200:
                return Verdict(False, f"the gate ({host}) answered {code}, want 200")
            for app in ctx.apps():
                v = edge_answers(ctx, app)
                if not v.ok:
                    return Verdict(False, f"{app.name}: {v.detail}")
            return Verdict(True, f"{len(have)} services at full replicas, the gate and {len(ctx.apps())} app(s) answer")

        v = wait_until(ctx, probe, 120, 5)
        return Verdict(v.ok, v.detail, None if v.ok else "run `sk-estate doctor` (when available) or `docker service ls`, then `sk-estate up --execute`")
