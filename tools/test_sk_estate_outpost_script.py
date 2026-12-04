"""The script gate.admin runs in `ak shell` to set the embedded outpost's authentik_host.

authentik is not installed here, so fake `authentik.outposts.models.Outpost` modules are put in
sys.modules and the real script text is run against them.
"""
from __future__ import annotations

import json
import sys
import types
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from sk_estate.authentik import outpost_script  # noqa: E402

HOST = "https://sso.example.com/"


class FakeOutpost:
    row = None
    saved = 0

    class objects:
        @staticmethod
        def filter(name):
            class Q:
                @staticmethod
                def first():
                    return FakeOutpost.row if FakeOutpost.row and FakeOutpost.row.name == name else None
            return Q

    def __init__(self, name, config, managed="goauthentik.io/outposts/embedded"):
        self.name, self._config, self.managed = name, config, managed

    def save(self):
        FakeOutpost.saved += 1


@pytest.fixture
def ak(monkeypatch):
    for mod in ("authentik", "authentik.outposts", "authentik.outposts.models"):
        monkeypatch.setitem(sys.modules, mod, types.ModuleType(mod))
    sys.modules["authentik.outposts.models"].Outpost = FakeOutpost
    FakeOutpost.row, FakeOutpost.saved = None, 0

    def run(mode="set", outpost="authentik Embedded Outpost", capsys=None):
        monkeypatch.setenv("SKESTATE_OUTPOST", json.dumps({"mode": mode, "outpost": outpost, "host": HOST}))
        with pytest.raises(SystemExit) as e:
            exec(compile(outpost_script(), "outpost_host.py", "exec"), {"__name__": "__ak__"})
        assert e.value.code == 0
        lines = [ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("outpost: ")]
        return lines[-1]
    return run


@pytest.mark.parametrize("empty", [{}, {"authentik_host": ""}, {"authentik_host": "  "}, {"authentik_host": None}])
def test_empty_host_is_set_and_other_config_is_kept(ak, capsys, empty):
    FakeOutpost.row = FakeOutpost("authentik Embedded Outpost", dict(empty, log_level="info"))
    assert ak(capsys=capsys) == "outpost: ok (set)"
    assert FakeOutpost.row._config == {**empty, "authentik_host": HOST, "log_level": "info"}
    assert FakeOutpost.saved == 1


def test_a_host_somebody_set_is_never_overwritten(ak, capsys):
    FakeOutpost.row = FakeOutpost("authentik Embedded Outpost", {"authentik_host": "https://login.example.org/"})
    assert ak(capsys=capsys) == "outpost: ok (already set: https://login.example.org/)"
    assert FakeOutpost.row._config["authentik_host"] == "https://login.example.org/" and FakeOutpost.saved == 0


def test_missing_outpost_is_waiting_not_created(ak, capsys):
    assert ak(capsys=capsys).startswith("outpost: waiting") and FakeOutpost.saved == 0


def test_query_never_writes(ak, capsys):
    FakeOutpost.row = FakeOutpost("authentik Embedded Outpost", {})
    assert ak(mode="query", capsys=capsys) == "outpost: empty"
    FakeOutpost.row._config = {"authentik_host": HOST}
    assert ak(mode="query", capsys=capsys) == "outpost: set" and FakeOutpost.saved == 0


NOT_EMBEDDED = [None, "other/managed", ""]


@pytest.mark.parametrize("managed", NOT_EMBEDDED)
def test_an_empty_host_on_an_outpost_that_is_not_the_embedded_one_is_refused_never_written(ak, capsys, managed):
    FakeOutpost.row = FakeOutpost("authentik Embedded Outpost", {}, managed=managed)
    assert ak(mode="set", capsys=capsys).startswith("outpost: refused")
    assert ak(mode="query", capsys=capsys) == "outpost: empty"
    assert FakeOutpost.row._config == {} and FakeOutpost.saved == 0


@pytest.mark.parametrize("managed", NOT_EMBEDDED)
def test_a_host_the_operator_set_on_a_standalone_outpost_counts_as_set_and_is_never_written(ak, capsys, managed):
    FakeOutpost.row = FakeOutpost("authentik Embedded Outpost", {"authentik_host": "https://login.example.org/"}, managed=managed)
    assert ak(mode="query", capsys=capsys) == "outpost: set"
    assert ak(mode="set", capsys=capsys) == "outpost: ok (already set: https://login.example.org/)"
    assert FakeOutpost.row._config == {"authentik_host": "https://login.example.org/"} and FakeOutpost.saved == 0
