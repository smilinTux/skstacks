"""framework.py: the root, the version, and the app_schema loader (with a fake module)."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from sk_estate import EstateError, framework  # noqa: E402


def fake_root(tmp_path, body):
    d = tmp_path / "fw" / "v1" / "ansible" / "optional" / "skapp"
    d.mkdir(parents=True)
    (d / "app_schema.py").write_text(body)
    return tmp_path / "fw"


GOOD = '''
def validate(data, stem):
    return [] if data.get("port") else ["port: required"]
def effective_visibility(visibility, tailnet_only, private_cidrs):
    return (visibility, None)
'''


def test_root_defaults_to_the_checkout_and_honours_the_override(monkeypatch, tmp_path):
    monkeypatch.delenv("SK_ESTATE_FRAMEWORK_ROOT", raising=False)
    assert framework.framework_root() == HERE.parent
    monkeypatch.setenv("SK_ESTATE_FRAMEWORK_ROOT", str(tmp_path))
    assert framework.framework_root() == tmp_path


def test_loader_imports_the_module_by_path_and_it_works(monkeypatch, tmp_path):
    monkeypatch.setenv("SK_ESTATE_FRAMEWORK_ROOT", str(fake_root(tmp_path, GOOD)))
    mod = framework.load_app_schema()
    assert mod.validate({"port": 80}, "x") == [] and mod.validate({}, "x") == ["port: required"]
    assert mod.effective_visibility("sso", False, []) == ("sso", None)
    assert mod.__name__ == "skstacks_app_schema"


def test_loader_takes_an_explicit_root(tmp_path):
    assert framework.load_app_schema(fake_root(tmp_path, GOOD)).validate({"port": 1}, "x") == []


def test_loader_fails_cleanly_when_the_module_does_not_exist(tmp_path):
    with pytest.raises(EstateError) as exc:
        framework.load_app_schema(tmp_path)
    assert exc.value.code == 69 and "app_schema.py" in str(exc.value) and exc.value.next_action


def test_loader_fails_cleanly_on_a_broken_or_incomplete_module(tmp_path):
    with pytest.raises(EstateError) as exc:
        framework.load_app_schema(fake_root(tmp_path / "a", "raise RuntimeError('x')"))
    assert exc.value.code == 69 and "failed to import" in str(exc.value)
    with pytest.raises(EstateError) as exc:
        framework.load_app_schema(fake_root(tmp_path / "b", "def validate(d, s): return []\n"))
    assert exc.value.code == 69 and "effective_visibility" in str(exc.value)


def test_version_is_unknown_outside_git_and_running_tag_is_none(tmp_path):
    assert framework.framework_version(tmp_path) == "unknown"
    assert framework.running_tag(tmp_path) is None


def test_tag_pattern():
    assert framework.TAG_RE.match("skstacks-v2.26.39")
    for bad in ("v2.26.39", "skstacks-v2.26", "skstacks-v2.26.39-rc1", "main"):
        assert not framework.TAG_RE.match(bad)


def test_loader_registers_the_module_so_dataclasses_with_future_annotations_work(tmp_path):
    body = (
        "from __future__ import annotations\n"
        "from dataclasses import dataclass\n"
        "@dataclass\nclass Row:\n    name: str\n    port: int = 80\n"
        "def validate(data, stem):\n    return [] if Row(stem).port == 80 else ['x']\n"
        "def effective_visibility(v, t, c):\n    return (v, None)\n")
    mod = framework.load_app_schema(fake_root(tmp_path, body))
    assert mod.validate({}, "x") == [] and mod.Row("a").port == 80
    assert sys.modules["skstacks_app_schema"] is mod


def test_a_failed_import_does_not_stay_registered(tmp_path):
    with pytest.raises(EstateError):
        framework.load_app_schema(fake_root(tmp_path, "raise RuntimeError('x')"))
    assert "skstacks_app_schema" not in sys.modules


def test_effective_visibility_passes_the_planned_docker_ranges_to_a_current_framework(tmp_path):
    body = GOOD + '''
def planned_docker_nets(swarm_pool=""):
    return ["planned:" + (swarm_pool or "default")]
def effective_visibility(visibility, tailnet_only, private_cidrs, docker_nets=None):
    return ((visibility, tailnet_only, tuple(private_cidrs), tuple(docker_nets)), None)
'''
    mod = framework.load_app_schema(fake_root(tmp_path, body))
    assert framework.effective_visibility(mod, "private", False, ["198.51.100.0/24"], "172.30.0.0/16") == (
        ("private", False, ("198.51.100.0/24",), ("planned:172.30.0.0/16",)), None)
    assert framework.effective_visibility(mod, "private", True, [], "")[0][3] == ("planned:default",)


def test_effective_visibility_keeps_the_old_call_for_a_framework_without_the_live_range_check(tmp_path):
    mod = framework.load_app_schema(fake_root(tmp_path, GOOD))   # a pinned older release: three arguments only
    assert framework.effective_visibility(mod, "sso", False, [], "172.30.0.0/16") == ("sso", None)
