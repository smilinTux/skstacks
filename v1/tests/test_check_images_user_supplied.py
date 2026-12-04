"""check_images.sh skips exactly skapp's user-supplied image line (its app file's `image`,
validated by app_schema.py) and nothing else: the skip must not widen."""
import os
import re
import subprocess
import tempfile
import textwrap
from pathlib import Path

from test_no_latest_images import USER_SUPPLIED_IMAGES

V1 = Path(__file__).resolve().parents[1]
SCRIPT = V1 / "scripts" / "check_images.sh"


def run_script(tmp_path, rows):
    """Run the real script with a docker that always fails and a canned image list."""
    tmp_path = Path(tempfile.mkdtemp(dir=tmp_path))
    bindir = tmp_path / "bin"
    bindir.mkdir()
    docker = bindir / "docker"
    docker.write_text("#!/bin/sh\necho 'manifest unknown' >&2\nexit 1\n")
    docker.chmod(0o755)
    lister = tmp_path / "list.py"
    lister.write_text("rows = " + repr(rows) + "\nfor s, i in rows:\n    print(s + '\\t' + i)\n")
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", SKSTACKS_LIST_IMAGES=str(lister))
    proc = subprocess.run(["bash", str(SCRIPT)], capture_output=True, text=True, env=env)
    return proc.returncode, proc.stdout


def test_the_skapp_line_is_skipped():
    expr = USER_SUPPLIED_IMAGES["skapp"]
    assert SCRIPT.read_text().count(expr) == 1


def test_only_that_service_and_that_expression_are_skipped(tmp_path):
    expr = USER_SUPPLIED_IMAGES["skapp"]
    rc, out = run_script(tmp_path, [("skapp", expr)])
    assert rc == 0 and "SKIP (user-supplied" in out
    for rows in ([("skother", expr)], [("skapp,skother", expr)], [("skapp", "nginx:1.27.0")],
                 [("skapp", expr + " ")], [("skapp", "{{ b.image | to_json }}")]):
        rc, out = run_script(tmp_path, rows)
        assert rc == 1 and "FAIL" in out, rows


def test_the_script_has_exactly_one_user_supplied_skip():
    text = SCRIPT.read_text()
    assert len(re.findall(r"user-supplied", text)) == 1
    assert textwrap.dedent(text).count("SKIP (") == 2  # the existing unresolved skip plus this one
