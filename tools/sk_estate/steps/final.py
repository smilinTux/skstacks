"""The last step: `doctor`'s fast subset, plus every app that is not behind the gate."""
from __future__ import annotations

from .base import Outcome, Preview, Step, Verdict, wait_until


class Verify(Step):
    id, title, always = "verify", "Final checks", True

    def preview(self, ctx):
        return Preview(False, "would run doctor's fast checks (swarm, services, image pins, the gate) and probe every app's edge answer")

    def apply(self, ctx):
        return Outcome(False, "the checks below are the whole step")

    def verify(self, ctx):
        from .. import doctor
        from .stacks import edge_answers

        def probe() -> Verdict:
            # The same checks `sk-estate doctor` runs, minus anything that changes the host or asks the internet.
            bad = [r for r in doctor.run_checks(ctx, doctor.FAST, doctor.Opts(no_outside=True)) if r.status == doctor.FAIL]
            if bad:
                return Verdict(False, "; ".join(f"{r.id}: {r.detail or r.title}" for r in bad))
            for app in ctx.apps():
                if app.effective == "sso":
                    continue  # gate.closed has just checked it
                v = edge_answers(ctx, app)
                if not v.ok:
                    return Verdict(False, f"{app.name}: {v.detail}")
            return Verdict(True, f"doctor's fast checks pass; the gate and {len(ctx.apps())} app(s) answer")

        v = wait_until(ctx, probe, 120, 5)
        return Verdict(v.ok, v.detail, None if v.ok else "run `sk-estate doctor` for the full picture, then `sk-estate up --execute`")
