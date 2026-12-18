"""The docs show real commands.

`docs/starter-estate/QUICKSTART.md` and the "Starter Estate: agent runbook" section of the
repo's `AGENTS.md` show `sk-estate <command> [--flags]` lines. This test pulls every one out
of code blocks and inline code and checks it against the real argparse parser in
`tools/sk_estate/cli.py`: the command (and sub-command) must exist, every flag must belong to
that command, and the line must parse. Rename or remove a flag and a doc that still shows it
fails here.
"""
from __future__ import annotations

import io
import ipaddress
import json
import re
import shlex
import sys
from contextlib import redirect_stderr
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
import sk_estate  # noqa: E402
from sk_estate import answers, cli, doctor, framework, preflight, settings, up  # noqa: E402
from sk_estate.steps import STEP_IDS  # noqa: E402

QUICKSTART = ROOT / "docs" / "starter-estate" / "QUICKSTART.md"
AGENTS = ROOT / "AGENTS.md"
RUNBOOK_HEADING = "## Starter Estate: agent runbook"

# `sk-estate` as a command word: after start, whitespace or a path slash (tools/sk-estate),
# followed by whitespace. `/etc/sk-estate/x`, `.sk-estate/` and `SK_ESTATE` do not match.
INVOCATION = re.compile(r"(?:^|(?<=[\s/]))sk-estate(?=\s)")
OPERATORS = {"|", "||", "&&", ";", ">", ">>", "<", "<<", "2>", "2>&1", "&"}
FENCE = re.compile(r"^(\s*)```")
INLINE = re.compile(r"`([^`\n]+)`")


# ----------------------------------------------------------------- extraction --

def runbook_section(text: str) -> str:
    start = text.index(RUNBOOK_HEADING)
    nxt = re.search(r"^## ", text[start + len(RUNBOOK_HEADING):], re.M)
    end = start + len(RUNBOOK_HEADING) + nxt.start() if nxt else len(text)
    return text[start:end]


def code_snippets(text: str) -> list[str]:
    """Every fenced code line (backslash continuations joined) and every inline code span."""
    out: list[str] = []
    in_fence = False
    pending = ""
    for line in text.splitlines():
        if FENCE.match(line):
            in_fence = not in_fence
            pending = ""
            continue
        if in_fence:
            joined = (pending + line.strip()) if pending else line.strip()
            if joined.endswith("\\"):
                pending = joined[:-1].rstrip() + " "
                continue
            pending = ""
            out.append(joined)
        else:
            out.extend(m.group(1) for m in INLINE.finditer(line))
    return out


def invocations(text: str) -> list[list[str]]:
    """Token lists, one per `sk-estate ...` found in code, cut at the first shell operator."""
    found: list[list[str]] = []
    for snippet in code_snippets(text):
        for m in INVOCATION.finditer(snippet):
            rest = snippet[m.end():]
            try:
                tokens = shlex.split(rest)
            except ValueError:
                tokens = rest.split()
            cut: list[str] = []
            for tok in tokens:
                if tok in OPERATORS or tok.startswith(("#", ">", "2>")):
                    break
                cut.append(tok)
            if cut:  # a bare `sk-estate` (as in "sk-estate means ...") names no command
                found.append(cut)
    return found


# ------------------------------------------------------------------ checking --

def _subparsers(parser):
    for action in parser._actions:  # noqa: SLF001 (argparse has no public way to list them)
        if hasattr(action, "choices") and isinstance(action.choices, dict) and action.dest != "help":
            return action.choices
    return {}


def _normalise(tok: str) -> str:
    tok = tok.strip("[]")
    tok = re.sub(r"\.\.\.$", "", tok)
    return tok


def check(tokens: list[str]) -> list[str]:
    """Problems with one documented invocation (an empty list means it is real)."""
    toks = [t for t in (_normalise(t) for t in tokens) if t]
    if not toks:
        return []
    parser = cli.build_parser()
    problems: list[str] = []
    line = "sk-estate " + " ".join(tokens)

    # walk to the (sub)command parser
    node = parser
    path: list[str] = []
    i = 0
    while True:
        choices = _subparsers(node)
        if not choices or i >= len(toks) or toks[i].startswith("-"):
            break
        word = toks[i]
        if word not in choices:
            if not path:
                return [f"{line}: no such command {word!r} (have: {', '.join(sorted(choices))})"]
            break  # a positional of the command (an app name, a variable), not a sub-command
        node = choices[word]
        path.append(word)
        i += 1
    if not path:
        return [f"{line}: names no command"]
    # a command that needs a sub-command must have one
    if _subparsers(node) and i >= len(toks):
        problems.append(f"{line}: {' '.join(path)} needs one of {', '.join(sorted(_subparsers(node)))}")

    # every flag must exist on this command's parser
    known = set(node._option_string_actions)  # noqa: SLF001
    for tok in toks[i:]:
        if tok.startswith("--"):
            flag = tok.split("=", 1)[0]
            if flag not in known:
                problems.append(f"{line}: {' '.join(path)} has no flag {flag}")
    if problems:
        return problems

    # and the whole line must parse; placeholders (<name>) become plain words
    argv = [re.sub(r"<([^>]*)>", r"\1", t) for t in toks]
    err = io.StringIO()
    try:
        with redirect_stderr(err):
            parser.parse_args(argv)
    except SystemExit as exc:
        problems.append(f"{line}: does not parse (exit {exc.code}): {err.getvalue().strip().splitlines()[-1:]}")
    return problems


def check_text(text: str) -> list[str]:
    problems: list[str] = []
    for toks in invocations(text):
        problems += check(toks)
    return problems


# --------------------------------------------------------------------- tests --

@pytest.fixture(scope="module")
def quickstart() -> str:
    return QUICKSTART.read_text()


@pytest.fixture(scope="module")
def runbook() -> str:
    return runbook_section(AGENTS.read_text())


def command_path(tokens: list[str]) -> str:
    """'app add', 'doctor' ...: the command words of an invocation (first non-flag words)."""
    node = cli.build_parser()
    words: list[str] = []
    for tok in (_normalise(t) for t in tokens):
        choices = _subparsers(node)
        if not choices or tok.startswith("-") or tok not in choices:
            break
        words.append(tok)
        node = choices[tok]
    return " ".join(words)


def test_quickstart_commands_exist(quickstart):
    assert check_text(quickstart) == []


def test_runbook_commands_exist(runbook):
    assert check_text(runbook) == []


def test_every_command_is_shown_somewhere(quickstart, runbook):
    """If the tool grows a command nobody documented, say so (add it to the quickstart)."""
    shown = {command_path(t) for t in invocations(quickstart)}
    real = {name for name in cli.COMMANDS if name != "app"} | {"app add", "app list", "app remove", "app secret set"}
    assert real <= shown, f"the quickstart never shows: {sorted(real - shown)}"
    # the agent runbook must cover the build path and the app and teardown commands
    in_runbook = {command_path(t) for t in invocations(runbook)}
    assert {"init", "preflight", "up", "doctor", "status", "app add", "app secret set", "down"} <= in_runbook


def test_the_documented_flags_are_the_ones_the_tool_has(quickstart, runbook):
    """Spot checks that mean something: the flags the docs lean on are really defined."""
    flags = {tok.split("=")[0] for toks in invocations(quickstart) + invocations(runbook)
             for tok in toks if tok.startswith("--")}
    assert {"--answers", "--execute", "--from", "--no-outside", "--check", "--image", "--port",
            "--visibility", "--health", "--teardown-cloudflare", "--json"} <= flags
    parser = cli.build_parser()
    up = _subparsers(parser)["up"]
    assert {"--execute", "--only", "--from", "--console"} <= set(up._option_string_actions)  # noqa: SLF001


# ---- the checker itself must be able to fail ---------------------------------

@pytest.mark.parametrize("text, fragment", [
    ("`sk-estate dcotor`", "no such command"),
    ("```\nsudo tools/sk-estate doctor --everything\n```", "no flag --everything"),
    ("```\nsk-estate doctor --execute\n```", "no flag --execute"),            # a flag of another command
    ("`sk-estate up --run`", "no flag --run"),                                # a renamed --execute
    ("`sk-estate app`", "needs one of"),
    ("`sk-estate app add notes --imagee x`", "no flag --imagee"),
    ("`sk-estate app delete notes`", "does not parse"),                        # no such sub-command
    ("`sk-estate reveal password`", "does not parse"),                        # not a valid choice
    ("```\nsk-estate down \\\n  --teardown-cloud\n```", "no flag --teardown-cloud"),  # continuation joined
])
def test_checker_catches_wrong_commands(text, fragment):
    problems = check_text(text)
    assert problems, f"expected a problem in {text!r}"
    assert any(fragment in p for p in problems), problems


@pytest.mark.parametrize("text", [
    "`sk-estate`",                                    # no command named: prose
    "see `/etc/sk-estate/estate.vault-pass`",         # a path, not an invocation
    "`.sk-estate/state.json`",
    "```\nsudo tools/sk-estate up --execute --only edge --only gate\n```",
    "```\nsk-estate doctor --json > \"$OUT\"; echo \"exit $?\"\n```",
    "```\nsk-estate app secret set notes DB_PASSWORD < /root/db-password\n```",
    "```\nprintf %s x | sudo tools/sk-estate app secret set notes DB_PASSWORD\n```",
    "`sk-estate app add NAME --image REF --port N [--visibility V] [--health PATH]`",
    "`sk-estate up --execute [--only STEP]... [--from STEP]`",
    "`sk-estate reveal sso-admin-password`",
])
def test_checker_accepts_real_commands(text):
    assert check_text(text) == []


def test_a_renamed_flag_in_the_tool_fails_the_docs(monkeypatch, quickstart):
    """Rename --teardown-cloudflare in the real definition: the docs that show it must now fail."""
    def renamed(p):
        p.add_argument("--execute", action="store_true")
        p.add_argument("--teardown-cf", action="store_true")

    monkeypatch.setitem(cli.COMMANDS, "down", cli.Command(renamed, cli.COMMANDS["down"].run, help="x"))
    problems = check_text(quickstart)
    assert any("--teardown-cloudflare" in p for p in problems), problems


# ---- what the runbook says about --json and exit codes matches the tool --------

def _exit_code_rows(text: str, heading: str | None = None) -> set[int]:
    if heading:
        start = text.index(heading)
        nxt = re.search(r"^## ", text[start + len(heading):], re.M)
        text = text[start:start + len(heading) + nxt.start()] if nxt else text[start:]
    return {int(m.group(1)) for m in re.finditer(r"^\| (\d+) \|", text, re.M)}


# every EXIT_* constant the tool defines, so a new code must be documented
ALL_CODES = {v for k, v in vars(sk_estate).items() if k.startswith("EXIT_") and isinstance(v, int)}


def test_runbook_exit_codes_match_the_tool(runbook):
    assert _exit_code_rows(runbook) == ALL_CODES


def test_quickstart_exit_codes_match_the_tool(quickstart):
    # success needs no row in "When a step fails"
    assert _exit_code_rows(quickstart, "## When a step fails") == ALL_CODES - {sk_estate.EXIT_OK}


def test_runbook_json_fields_are_the_fields_the_tool_prints(runbook, capsys):
    import argparse
    res = cli.Result("doctor")
    cli.emit(res, argparse.Namespace(json=True, instance="/srv/estate"))
    obj = json.loads(capsys.readouterr().out)
    documented = ("ok", "exit_code", "summary", "checks", "steps", "needs_human", "next_action")
    for key in documented:
        assert key in obj, f"the tool no longer prints {key!r}"
        assert f"`{key}`" in runbook, f"the runbook no longer mentions {key!r}"
    for status in ("planned", "skipped", "done", "changed", "failed", "pending"):
        assert f"`{status}`" in runbook


def test_the_runbook_section_exists_and_is_linked():
    text = AGENTS.read_text()
    assert RUNBOOK_HEADING in text
    assert "docs/starter-estate/QUICKSTART.md" in text
    assert (ROOT / "docs" / "starter-estate" / "QUICKSTART.md").is_file()


# ---- free-form ids: --check, --from, --only, --visibility ----------------------

FLAG_VALUE = re.compile(r"--(check|from|only|visibility)(?:[ =]+)[\"']?([A-Za-z][\w.\-]*)")
COMMAND_WORD = re.compile(r"\b(doctor|preflight)\b")


def flag_values(text: str) -> list[tuple[str, str, str | None]]:
    """(flag, value, command) for every id-like value. `command` is the last `doctor` or `preflight`
    before it on the same line, else None. ALL-CAPS words (STEP, ID, V) are placeholders."""
    out = []
    for snippet in code_snippets(text):  # code only: prose that mentions a flag in passing is not a command
        for m in FLAG_VALUE.finditer(snippet):
            if m.group(2).isupper():
                continue
            words = COMMAND_WORD.findall(snippet[:m.start()])
            out.append((m.group(1), m.group(2), words[-1] if words else None))
    return out


def check_ids(text: str) -> list[str]:
    schema = framework.load_app_schema(ROOT)
    problems = []
    for flag, value, command in flag_values(text):
        if flag == "check":
            valid = {"doctor": set(doctor.CHECKS), "preflight": set(preflight.CHECKS)}.get(
                command, set(doctor.CHECKS) | set(preflight.CHECKS))  # prose that names no command: either
        elif flag in ("from", "only"):
            valid = set(STEP_IDS)
        else:
            valid = set(schema.VISIBILITIES)
        if value not in valid:
            problems.append(f"--{flag} {value}: not a real id" + (f" for {command}" if command else ""))
    return problems


def test_ids_in_the_docs_are_real(quickstart, runbook):
    assert check_ids(quickstart) == []
    assert check_ids(runbook) == []


def test_the_id_extraction_is_not_vacuous(quickstart, runbook):
    seen = {flag for flag, _, _ in flag_values(quickstart + runbook)}
    assert {"check", "from", "visibility"} <= seen, seen
    assert len(invocations(quickstart)) >= 10 and len(invocations(runbook)) >= 6
    assert len(runbook_section(AGENTS.read_text())) > 2000


@pytest.mark.parametrize("text, fragment", [
    ("`sk-estate doctor --check no.such.check`", "--check no.such.check"),
    ("`sk-estate doctor --check cf.zone`", "--check cf.zone"),            # a preflight id, not a doctor id
    ("`sk-estate preflight --check gate.closed`", "--check gate.closed"),  # a doctor id, not a preflight id
    ('`sk-estate up --execute --from="nosuchstep"`', "--from nosuchstep"),
    ('`sk-estate doctor --check "bogus"`', "--check bogus"),
    ("`sk-estate up --execute --from nosuchstep`", "--from nosuchstep"),
    ("`sk-estate up --execute --only gate.adm`", "--only gate.adm"),
    ("`sk-estate app add a --image x --port 1 --visibility secret`", "--visibility secret"),
])
def test_bogus_ids_are_caught(text, fragment):
    assert any(fragment in p for p in check_ids(text))


def test_prose_is_ignored_but_a_bogus_id_in_code_still_fails():
    assert check_ids("Use --check nonsense in plain prose, or --from nowhere.") == []
    assert check_ids("Use it:\n\n```\nsk-estate doctor --check nonsense\n```\n")


def test_real_ids_are_accepted():
    assert check_ids("`sk-estate doctor --check gate.closed`, `sk-estate preflight --check cf.zone`, "
                     "`--check cf.zone` (no command), `--from edge`, `--from=\"edge\"`, `--only gate.admin`, "
                     "`--visibility private-sso`, `--check ID`") == []


def test_runbook_security_steps_equal_the_tools(runbook):
    bullet = re.search(r"\*\*Do not skip security steps\.\*\*(.*?)(?=\n- \*\*|\Z)", runbook, re.S)
    assert bullet, "the runbook lost its 'Do not skip security steps' item"
    named = {w for w in re.findall(r"`([\w.]+)`", bullet.group(1)) if w in STEP_IDS}
    assert named == set(up.SECURITY_STEPS)


def test_documented_env_secret_names_match_the_tool(quickstart, runbook):
    mentioned = set(re.findall(r"\bSK_ESTATE_[A-Z_]+\b", quickstart + runbook))
    assert mentioned, "no SK_ESTATE_* name extracted"
    allowed = set(answers.ENV_SECRETS.values()) | {"SK_ESTATE_INSTANCE", "SK_ESTATE_FRAMEWORK_ROOT"}
    assert mentioned <= allowed, mentioned - allowed
    assert set(answers.ENV_SECRETS.values()) <= set(re.findall(r"\bSK_ESTATE_[A-Z_]+\b", quickstart))


# the --json extras the runbook names, read from the tool's own source with ast (never a text grep)
def _extra_key_sets(source: str) -> list[set[str]]:
    """The keys of the dict literal passed as `extra=` in every `Result(...)` call."""
    import ast
    out = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "Result":
            for kw in node.keywords:
                if kw.arg == "extra" and isinstance(kw.value, ast.Dict):
                    out.append({k.value for k in kw.value.keys if isinstance(k, ast.Constant)})
    return out


def _collect_keys(source: str) -> set[str]:
    """The keys of the dict `status.collect` returns (run_status passes it as extra=data)."""
    import ast
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.FunctionDef) and node.name == "collect":
            for ret in ast.walk(node):
                if isinstance(ret, ast.Return) and isinstance(ret.value, ast.Dict):
                    return {k.value for k in ret.value.keys if isinstance(k, ast.Constant)}
    return set()


# (module, keys that must sit together in one Result(extra=...) or in status.collect)
EXTRAS = [
    ("status.py", {"profile", "hosts", "services", "login", "backups"}),   # status
    ("apps_cmd.py", {"apps", "problems"}),                                  # app list
    ("apps_cmd.py", {"app", "warnings"}),                                   # app add
    ("up.py", {"execute", "changes", "run_dir", "warnings"}),               # up
]


def extras_missing(module: str, keys: set[str], source: str) -> bool:
    sets = [_collect_keys(source)] if module == "status.py" else _extra_key_sets(source)
    return not any(keys <= have for have in sets)


@pytest.mark.parametrize("module, keys", EXTRAS)
def test_runbook_json_extras_exist_in_the_source(module, keys, runbook):
    src = (HERE / "sk_estate" / module).read_text()
    assert not extras_missing(module, keys, src), f"{module} no longer builds {sorted(keys)} together"
    for key in keys:
        assert f"`{key}`" in runbook, f"the runbook no longer names {key!r}"


@pytest.mark.parametrize("module, key", [("apps_cmd.py", "app"), ("up.py", "execute"), ("status.py", "login"),
                                         ("apps_cmd.py", "problems"), ("up.py", "run_dir")])
def test_dropping_a_json_extra_from_the_code_fails_the_check(module, key):
    """The check is not vacuous: rename the key in the source and it must notice."""
    src = (HERE / "sk_estate" / module).read_text()
    assert f'"{key}"' in src
    mutated = src.replace(f'"{key}":', f'"{key}_gone":')
    assert mutated != src
    wanted = [keys for m, keys in EXTRAS if m == module and key in keys]
    assert wanted and all(extras_missing(module, keys, mutated) for keys in wanted)


# ---- the visibility lists in the quickstart are the schema's -------------------

def test_quickstart_visibility_lists_equal_the_schema(quickstart):
    real = set(framework.load_app_schema(ROOT).VISIBILITIES)
    table = set(re.findall(r"^\| `([a-z-]+)` \|", section(quickstart, r"^\| Visibility \| Who gets in \|.*?(?=^$)"), re.M))
    assert table == real, table
    bullet = section(quickstart, r"^- `--visibility` is [^\n]*")
    assert set(re.findall(r"`([a-z-]+)`", bullet.split(" is ", 1)[1])) == real


# ---- hygiene the docs must keep -------------------------------------------------

DOC_NETS = [ipaddress.ip_network(n) for n in ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24")]
TAILNET_NETS = [ipaddress.ip_network(n) for n in settings.TAILNET_CIDRS]
IPV4 = re.compile(r"(?<![\w.])\d{1,3}(?:\.\d{1,3}){3}(?![\w.]*\d)")
IPV6 = re.compile(r"(?<![\w:])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}(?![\w:])")


def ip_tokens(text: str) -> list[ipaddress._BaseAddress]:
    out = []
    for tok in IPV4.findall(text) + IPV6.findall(text):
        try:
            out.append(ipaddress.ip_address(tok))
        except ValueError:
            pass
    return out


def tailnet_hits(text: str) -> list[str]:
    return [str(ip) for ip in ip_tokens(text) if any(ip.version == n.version and ip in n for n in TAILNET_NETS)]


def stray_addresses(text: str) -> list[str]:
    """Addresses that are not 0.0.0.0, loopback, a documentation address, nor a tailnet one (those are reported apart)."""
    return [str(ip) for ip in ip_tokens(text)
            if str(ip) != "0.0.0.0" and not ip.is_loopback and not any(ip.version == n.version and ip in n for n in DOC_NETS)]


def section(text: str, pattern: str) -> str:
    m = re.search(pattern, text, re.S | re.M)
    assert m, f"nothing matched {pattern!r}: the doc text this test guards moved"
    assert m.group(0).strip()
    return m.group(0)


def new_pointers() -> dict[str, str]:
    """The prose this card adds outside the quickstart and the runbook."""
    catalog = (ROOT / "docs" / "v1-service-catalog.md").read_text()
    readme = (ROOT / "README.md").read_text()
    v1readme = (ROOT / "v1" / "README.md").read_text()
    glance = [ln for ln in catalog.splitlines()
              if re.match(r"\| \[(skapp|skdoor|skhostfw|sktailnet)\]\(#", ln)]
    assert len(glance) == 4, glance
    return {
        "catalog glance rows": "\n".join(glance),
        "catalog skfence note": section(catalog, r"^\*\*Starter Estate wiring\*\*.*?(?=^\*\*Dashboard default\*\*)"),
        "catalog sksso note": section(catalog, r"^\*\*Single node and the starter kit\*\*.*?(?=^### )"),
        "README pointer": section(readme, r"^## Starter Estate: one machine.*?(?=^---$)"),
        "v1 README pointer": section(v1readme, r"^\*\*Single machine\?\*\*.*?(?=^See the catalog)"),
    }


def catalog_role_sections() -> str:
    text = (ROOT / "docs" / "v1-service-catalog.md").read_text()
    found = re.findall(r"(?ms)^### (?:skapp|skdoor|skhostfw|sktailnet)\n.*?(?=^### |^---$)", text)
    assert len(found) == 4, "a starter role's catalog section moved"
    return "\n".join(found)


def test_no_em_or_en_dashes_in_what_this_card_wrote(quickstart):
    pieces = {"quickstart": quickstart, "runbook": runbook_section(AGENTS.read_text()),
              "catalog roles": catalog_role_sections(), **new_pointers()}
    for name, text in pieces.items():
        assert not re.search("[\\u2013\\u2014]", text), name
    assert not re.search("[\\u2013\\u2014]", (ROOT / "tools" / "test_sk_estate_docs.py").read_text())


def test_no_tailnet_addresses_and_only_documentation_addresses(quickstart):
    strict = {"quickstart": quickstart, "runbook": runbook_section(AGENTS.read_text()), **new_pointers()}
    for name, text in strict.items():
        assert tailnet_hits(text) == [], name
        assert stray_addresses(text) == [], name
    assert tailnet_hits(catalog_role_sections()) == []


def test_the_address_scan_can_fail():
    inside4 = str(next(ipaddress.ip_network(settings.TAILNET_CIDRS[0]).hosts()))
    inside6 = str(next(ipaddress.ip_network(settings.TAILNET_CIDRS[1]).hosts()))
    assert tailnet_hits(f"reach {inside4} and {inside6}.") == [inside4, inside6]
    assert stray_addresses("use 192.0.2.7, 0.0.0.0 and 198.18.0.1") == ["198.18.0.1"]
    assert stray_addresses("version 1.4.2 at 12:30 on 2026.11.2") == []


def test_the_quickstart_keeps_its_placeholder_and_honest_sections(quickstart):
    for heading in ("## Footprint (measured in the lab)", "## What the kit does not do", "## Not yet proven",
                    "## When a step fails", "## Tear down", "## Add your own app", "## Pick a profile"):
        assert heading in quickstart, heading
    for profile in ("`tunnel`", "`tailnet`", "`direct`"):
        assert profile in quickstart


# ---- the hardware requirements ----------------------------------------------------

REQUIREMENTS = ROOT / "docs" / "starter-estate" / "REQUIREMENTS.md"


def requirements_table(text: str) -> dict[str, tuple[float, float]]:
    """The quickstart's "Requirements" table as {row label: (minimum, recommended)}."""
    start = text.index("\n## Requirements\n")
    nxt = re.search(r"^## ", text[start + 5:], re.M)
    section = text[start:start + 5 + nxt.start()] if nxt else text[start:]
    rows: dict[str, tuple[float, float]] = {}
    for line in section.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) == 3 and re.fullmatch(r"\d+(\.\d+)?", cells[1]) and re.fullmatch(r"\d+(\.\d+)?", cells[2]):
            rows[cells[0]] = (float(cells[1]), float(cells[2]))
    return rows


def test_documented_requirements_equal_the_preflight_thresholds(quickstart):
    """The doc's minimum is where preflight refuses, its recommended value is where it warns."""
    rows = requirements_table(quickstart)
    assert set(rows) == {"CPUs", "RAM, GiB", "Free disk on `/var/data`, GiB"}
    for label, limits in (("CPUs", preflight.CPUS), ("RAM, GiB", preflight.RAM_GIB),
                          ("Free disk on `/var/data`, GiB", preflight.DISK_GIB)):
        minimum, recommended = rows[label]
        warn_below, fail_below = limits
        assert (minimum, recommended) == (fail_below, warn_below), label


def test_requirements_page_is_linked_and_plain():
    text = REQUIREMENTS.read_text()
    assert "REQUIREMENTS.md" in QUICKSTART.read_text()
    assert "#requirements" in (ROOT / "README.md").read_text()
    assert "Requirements" in runbook_section(AGENTS.read_text())
    assert "not measured" in text.lower()
    assert not re.search("[\u2013\u2014]", text)
    assert check_text(text) == []
    assert stray_addresses(text) == [] and tailnet_hits(text) == []


# ---- the Tailscale guide ---------------------------------------------------------

TAILSCALE_GUIDE = ROOT / "docs" / "starter-estate" / "TAILSCALE.md"


def test_tailscale_guide_is_linked_and_its_commands_are_real():
    text = TAILSCALE_GUIDE.read_text()
    assert "TAILSCALE.md" in QUICKSTART.read_text()
    assert "TAILSCALE.md" in AGENTS.read_text()
    assert check_text(text) == []
    assert check_ids(text) == []
    assert len(invocations(text)) >= 1
    assert not re.search("[\u2013\u2014]", text)


def test_runbook_says_the_human_makes_the_key(runbook):
    assert "Tailscale account and auth key" in runbook
    assert "Never ask for the identity-provider" in runbook
    assert "tailscale_login" in runbook


def test_new_key_must_go_through_init_update(runbook):
    cmd = "sk-estate init --answers /root/answers.yml --update"
    assert cmd in TAILSCALE_GUIDE.read_text()
    tail = runbook[runbook.index("Tailscale account and auth key"):runbook.index("### Command order")]
    assert cmd in tail
    start = tail.index("Key expired")
    assert tail.index(cmd, start) < tail.index("sk-estate up --execute --from tailnet", start)
    g = TAILSCALE_GUIDE.read_text()
    s7 = g.index("If the machine is lost")
    assert g.index(cmd, s7) < g.index("sk-estate up --execute --from tailnet", s7)
