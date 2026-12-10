"""sksso branding: the skworld pack and the optional-parts contract of
tasks/branding.yml. No network, no Authentik: static checks on the pack files
and on the task YAML."""
import os
import py_compile
import re
from pathlib import Path

import pytest
import yaml

ROLE = Path(__file__).resolve().parents[1] / "ansible" / "optional" / "sksso"
PACK = ROLE / "branding" / "skworld"
TASKS = ROLE / "tasks" / "branding.yml"


def test_pack_ships_media_and_apply_script():
    for name in ("skworld-logo.svg", "skworld-favicon.svg", "skworld.css", "apply_branding.py"):
        assert (PACK / "media" / name).is_file(), name
    script = PACK / "apply-branding.sh"
    assert script.is_file()
    text = script.read_text()
    assert "/media/public/skworld/apply_branding.py" in text
    assert "SKWORLD_BRAND_TITLE" in text
    assert "sksso-prod" in text


def test_pack_is_self_contained():
    assert not (PACK / "nextcloud-theming.sh").exists()


def test_apply_branding_compiles_and_sets_brand_and_recovery(tmp_path):
    src = PACK / "media" / "apply_branding.py"
    py_compile.compile(str(src), cfile=str(tmp_path / "x.pyc"), doraise=True)
    code = src.read_text()
    assert "default-recovery-flow" in code
    for field in ("branding_title", "branding_logo", "branding_favicon"):
        assert field in code, field
    assert "flow_recovery" in code
    assert "recovery_flow" in code
    assert "flows-recovery-email-verification.yaml" in code
    for prefix in ("brand", "flow", "stage", "missing"):
        assert re.search(r'print\("%s ' % prefix, code), prefix


def _tasks():
    return yaml.safe_load(TASKS.read_text())


def _all_tasks():
    out = []
    for t in _tasks():
        out.append(t)
        for key in ("block", "always", "rescue"):
            out.extend(t.get(key, []))
    return out


def test_branding_yml_templates_and_nextcloud_helper_are_optional():
    tasks = _tasks()
    stat = next(t for t in tasks if "stat" in t and "loop" in t)
    assert set(stat["loop"]) == {"templates", "nextcloud-theming.sh"}
    assert stat["register"] == "sksso_branding_optional"
    copy_tpl = next(t for t in tasks if t.get("name", "").startswith("Copy branded email templates"))
    assert "templates" in copy_tpl["when"] and ".stat.exists" in copy_tpl["when"]
    helpers = next(t for t in tasks if t.get("name", "").startswith("Install the branding helpers"))
    srcs = {i["src"] for i in helpers["loop"]}
    assert srcs == {"apply-branding.sh", "nextcloud-theming.sh"}
    assert "nextcloud-theming.sh" in helpers["when"] and ".stat.exists" in helpers["when"]
    # apply-branding itself is always installed
    assert "apply-branding.sh" not in helpers["when"].replace("item.src", "")


def test_only_framework_packs_ship():
    """A pack that belongs to one instance lives in that instance's repo
    (sksso.branding_dir), never in this public role."""
    shipped = {p.name for p in (ROLE / "branding").iterdir() if p.is_dir()}
    assert shipped == {"_email", "skworld"}, shipped


def _pack_files():
    return sorted(f for f in PACK.rglob("*") if f.is_file())


class _BadEntry(Exception):
    pass


def _compile_denylist():
    """Same source and format as the CI estate denylist gate: the ESTATE_DENYLIST env var, one
    regex per line, blank lines and `#` comments ignored, case-insensitive. There is deliberately no
    built-in list here. Returns (compiled list, None) or (None, safe message): a bad entry is named
    by number only, with `from None` like v2/skred/denylist.py."""
    compiled = []
    try:
        for ln in os.environ.get("ESTATE_DENYLIST", "").splitlines():
            ln = ln.strip()
            if not ln or ln.startswith("#"):
                continue
            try:
                compiled.append(re.compile(ln, re.I))
            except re.error:
                raise _BadEntry(f"denylist entry {len(compiled) + 1} is not a valid regex") from None
    except _BadEntry as e:
        return None, str(e)
    return compiled, None


def _read_lines(path):
    """The file's lines, or None for a binary or undecodable file (skipped, like the CI scanner)."""
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if b"\0" in data[:8192]:
        return None
    try:
        return data.decode("utf-8").splitlines()
    except UnicodeDecodeError:
        return None


def _scan(rx_list):
    """Return safe failure strings only: file and line, plus the entry number.

    The patterns, the compiled regexes, the matched text and the file content stay inside this
    helper, so neither a failure message nor a traceback can print them (CI masks exact secret
    values only)."""
    out = []
    for f in _pack_files():
        rel = f.relative_to(PACK)
        lines = _read_lines(f)
        if lines is None:
            continue
        for n, line in enumerate(lines, 1):
            for i, rx in enumerate(rx_list, 1):
                if rx.search(line):
                    out.append(f"{rel}:{n} matched denylist entry {i}")
    return out


_IPV4 = re.compile(r"\b\d{1,3}(\.\d{1,3}){3}\b")
_DASHES = re.compile("[\u2013\u2014]")


def _scan_generic():
    out = []
    for f in _pack_files():
        rel = f.relative_to(PACK)
        for n, line in enumerate(_read_lines(f) or [], 1):
            if _IPV4.search(line):
                out.append(f"{rel}:{n} has an IPv4 address")
            if _DASHES.search(line):
                out.append(f"{rel}:{n} has an em or en dash")
    return out


def _estate_check():
    """-> ("skip" | "fail" | "ok", safe message). Every pattern, compiled regex and file content lives
    in frames that have returned by the time the test calls pytest.fail, so not even `-l --full-trace`
    has a value to print."""
    patterns, err = _compile_denylist()
    if err:
        return "fail", err
    if not patterns:
        return "skip", "ESTATE_DENYLIST is not set; the CI denylist gate covers this check"
    hits = _scan(patterns)
    return ("fail", "; ".join(hits)) if hits else ("ok", "")


def test_no_ip_addresses_or_typographic_dashes_in_pack():
    hits = _scan_generic()
    if hits:
        pytest.fail("; ".join(hits), pytrace=False)


def test_no_estate_identifiers_in_pack():
    kind, msg = _estate_check()
    if kind == "skip":
        pytest.skip(msg)
    if kind == "fail":
        pytest.fail(msg, pytrace=False)


# --- sksso.branding_dir: instance-owned packs -------------------------------

def _resolve_task():
    return next(t for t in _tasks() if t.get("name") == "Resolve the branding pack source dir")


def test_every_pack_path_goes_through_the_resolved_src():
    text = TASKS.read_text()
    # playbook_dir is used for the resolver's default and for the shared
    # branding/_email set, never for a pack file
    assert "{{ playbook_dir }}/branding/{{ sksso.branding }}" in _resolve_task()["set_fact"]["sksso_branding_src"]
    other = [l for l in text.splitlines() if "playbook_dir" in l and "branding/_email/" not in l]
    assert len(other) == 1, other
    srcs = [t["copy"]["src"] for t in _all_tasks() if "copy" in t and "src" in t["copy"]]
    pack = [s for s in srcs if "_email" not in s and "sksso_email_tmp" not in s]
    assert pack and all(s.startswith("{{ sksso_branding_src }}") for s in pack), srcs


def _render(branding, branding_dir, inventory_dir="/inst/envs/prod", playbook_dir="/fw/sksso"):
    from jinja2 import Environment
    import re as _re
    env = Environment()
    env.filters["regex_replace"] = lambda s, pat, rep: _re.sub(pat, rep, s)
    tpl = _resolve_task()["set_fact"]["sksso_branding_src"]
    sksso = {"branding": branding}
    if branding_dir is not None:
        sksso["branding_dir"] = branding_dir
    out = env.from_string(tpl).render(sksso=sksso, inventory_dir=inventory_dir, playbook_dir=playbook_dir)
    return out.strip()


def test_resolver_default_is_role_pack():
    assert _render("skworld", None) == "/fw/sksso/branding/skworld"
    assert _render("acme", "") == "/fw/sksso/branding/acme"


def test_resolver_relative_is_inventory_dir_and_absolute_is_kept():
    assert _render("acme", "../../branding/sksso/acme/") == "/inst/envs/prod/../../branding/sksso/acme"
    assert _render("acme", "/srv/brand/acme//") == "/srv/brand/acme"


def test_pack_name_must_be_plain():
    check = next(t for t in _tasks() if t.get("name", "").startswith("Fail on a branding pack name"))
    cond = check["assert"]["that"]
    rx = re.search(r"match\('([^']+)'\)", cond).group(1)
    for good in ("skworld", "acme", "acme-2.x"):
        assert re.match(rx, good) and ".." not in good
    for bad in ("../x", "a/b", "", ".hidden"):
        assert not (re.match(rx, bad) and ".." not in bad), bad
    names = [t.get("name", "") for t in _tasks()]
    assert names.index(check["name"]) < names.index("Resolve the branding pack source dir") < names.index("Check the branding pack exists")
