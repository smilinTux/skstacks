"""cf_status parses the whole stdout of `cf_api.py status`, which prints indented JSON.

The door step and the doctor door check both go through cf_status. cf_api.py ends its output with
`json.dump(..., indent=2)` and a newline, so its last line is only "}". The output here is real
cf_api output (the module is loaded and run), so a future format change is caught.
"""
from __future__ import annotations

import importlib.util
import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from sk_estate.steps.base import Proc  # noqa: E402
from sk_estate.steps.stacks import cf_status  # noqa: E402

CF_API = HERE.parent / "v1" / "ansible" / "optional" / "skdoor" / "src" / "skdoor" / "cf_api.py"
TOKEN = "test-token-not-real"

_spec = importlib.util.spec_from_file_location("skdoor_cf_api", CF_API)
cf = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cf)


class Runner:
    def __init__(self, proc):
        self.proc = proc

    def run(self, argv, env=None, timeout=None):
        return self.proc


def ctx_for(proc):
    return SimpleNamespace(runner=Runner(proc), venv_bin=Path("/venv/bin"), path=lambda p: Path(p),
                           env_for_children=lambda extra=None: dict(extra or {}),
                           redact=lambda t: t.replace(TOKEN, "[redacted]"))


DOOR = {"CLOUDFLARE_API_TOKEN": TOKEN}


def cf_api_output(monkeypatch, tmp_path, status=None, token=None):
    """What `cf_api.py status` prints, taken from the real module."""
    spec = tmp_path / "spec.json"
    spec.write_text(json.dumps({"version": 1, "mode": "tunnel", "tunnel_source": "api", "zone": "example.com",
                                "hosts": [], "tunnel_name": "t", "origin_service": "https://x:443"}))
    if token:
        monkeypatch.setenv("CF_API_TOKEN", token)
    else:
        monkeypatch.delenv("CF_API_TOKEN", raising=False)
    if status is not None:  # a healthy status needs the Cloudflare API: stand in for the door, keep the real printer
        monkeypatch.setattr(cf, "load_spec", lambda p: {})
        monkeypatch.setattr(cf, "Door", _door_with(status))
    out = io.StringIO()
    cf.run(["status", "--spec", str(spec), "--record", str(tmp_path / "record.json")], out=out)
    return out.getvalue()


def _door_with(status):
    class FakeDoor:
        changed, actions, tunnel_id, warnings, connector_token = False, [], "tid", [], ""

        def __init__(self, *a, **kw):
            self.status = status

        def report_status(self):
            pass

    return FakeDoor


def test_real_cf_api_output_is_multiline_json(monkeypatch, tmp_path):
    text = cf_api_output(monkeypatch, tmp_path, status={"tunnel": {"status": "healthy"}}, token=TOKEN)
    assert len(text.strip().splitlines()) > 3 and text.strip().splitlines()[-1] == "}"


def test_indented_cf_api_output_is_parsed(monkeypatch, tmp_path):
    status = {"tunnel": {"status": "healthy", "connections": 4}, "ingress_matches": True, "dns": []}
    text = cf_api_output(monkeypatch, tmp_path, status=status, token=TOKEN)
    body, bad = cf_status(ctx_for(Proc(0, text)), DOOR)
    assert bad is None
    assert body["status"] == status and body["errors"] == []


def test_real_cf_api_error_output_gives_the_error_verdict(monkeypatch, tmp_path):
    text = cf_api_output(monkeypatch, tmp_path)  # no token: the real module reports an error, indented
    body, bad = cf_status(ctx_for(Proc(2, text)), DOOR)
    assert body is None and not bad.ok
    assert bad.detail.startswith("Cloudflare status: ") and "CF_API_TOKEN" in bad.detail


def test_the_token_is_redacted_from_the_error_verdict():
    out = json.dumps({"errors": [f"bad header {TOKEN}"]}, indent=2) + "\n"
    body, bad = cf_status(ctx_for(Proc(1, out)), DOOR)
    assert body is None and TOKEN not in bad.detail and "[redacted]" in bad.detail


@pytest.mark.parametrize("out", ["", "\n", "not json at all\n", "noise\n{broken\n", "[1, 2]\n"])
def test_garbage_or_empty_output_prints_no_json_verdict(out):
    body, bad = cf_status(ctx_for(Proc(0, out)), DOOR)
    assert body is None and not bad.ok and "printed no JSON" in bad.detail


def test_no_token_is_refused_before_running():
    body, bad = cf_status(ctx_for(Proc(0, "")), {})
    assert body is None and "no Cloudflare API token" in bad.detail
