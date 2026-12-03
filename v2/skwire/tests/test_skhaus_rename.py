"""The v2 Home Assistant pack is `skhaus`. The old name `skhome` clashed with the
v1 HomeCenter role of the same name, so it survives only as a deprecated alias that
resolves to `skhaus` and says so."""
from __future__ import annotations

import warnings

import pytest

from skwire import (
    install_offering, list_offerings, load_builtin_catalog, clear_catalog,
    list_packs, clear_registry, recommend,
)


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.setenv("SKWIRE_CATALOG_URL", "http://127.0.0.1:9/none.json")
    monkeypatch.setenv("SKWIRE_LLM_DISABLE", "1")
    clear_catalog(); clear_registry(); yield; clear_catalog(); clear_registry()


def test_catalog_lists_skhaus_and_not_the_old_name():
    load_builtin_catalog()
    names = {o.name for o in list_offerings()}
    assert "skhaus" in names
    assert "skhome" not in names            # an alias is not a second offering


def test_skhaus_installs_its_pack_without_a_warning():
    load_builtin_catalog()
    with warnings.catch_warnings():
        warnings.simplefilter("error")      # any warning would fail the canonical name
        res = install_offering("skhaus")
    assert res == {"installed": True, "via": "builtin", "name": "skhaus"}
    assert "skhaus" in list_packs()


def test_skhome_alias_resolves_to_skhaus_with_a_deprecation_warning():
    load_builtin_catalog()
    with pytest.warns(DeprecationWarning, match="skhaus"):
        res = install_offering("skhome")
    assert res["installed"] is True and res["name"] == "skhaus"
    assert "skhaus" in list_packs() and "skhome" not in list_packs()


def test_unknown_offering_still_raises_keyerror():
    load_builtin_catalog()
    with pytest.raises(KeyError):
        install_offering("no-such-pack")


def test_home_automation_intent_recommends_skhaus():
    load_builtin_catalog()
    assert recommend("home automation with cameras")[0].name == "skhaus"


def test_skhaus_pack_carries_the_new_name():
    from skwire.packs.skhaus import pack
    assert pack().name == "skhaus"


def test_web_add_with_old_name_reports_the_canonical_pack():
    from skwire.web import server as web
    with pytest.warns(DeprecationWarning):
        res = web.api_add("skhome")
    assert res["installed"] is True and res["name"] == "skhaus"
    assert res["questions"]                 # questions came from the skhaus pack


def test_cli_add_with_old_name_points_at_skhaus(capsys):
    from skwire import cli
    with pytest.warns(DeprecationWarning):
        rc = cli._add("skhome")
    out = capsys.readouterr().out
    assert rc == 0
    assert "Added skhaus" in out
    assert "?" in out                       # the pack's questions were found
