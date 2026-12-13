"""skpatch-hosts dashboard watch (tools/skpatch_watch.py): the immediate alert
classes the dashboard cannot send itself, and the daily summary. Tested on
synthetic reports and through a fake ssh that serves one."""
import datetime as dt
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

V1 = Path(__file__).resolve().parents[1]
ROLE = V1 / "ansible" / "optional" / "skpatch-hosts"
TOOL = ROLE / "tools" / "skpatch_watch.py"

spec = importlib.util.spec_from_file_location("skpatch_watch", TOOL)
sw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sw)

NOW = dt.datetime(2026, 11, 14, 12, 0, tzinfo=dt.timezone.utc)


def system(name, **kw):
    base = {"id": 7, "name": name, "reachable": True, "needs_reboot": False, "boot_id": "b1", "package_issues": 0,
            "updates": 0, "security": 0, "lifecycle": {"status": "supported"}, "sudo_denied": [], "failed": []}
    return {**base, **kw}


REPORT = {"systems": [
    system("ok-1"),
    system("fail-1", failed=[{"action": "upgrade_all", "at": "2026-11-14T07:00:00Z", "error": "E: dpkg was interrupted",
                              "tail": ["dpkg: error processing package foo (--configure):", "E: dpkg was interrupted"],
                              "tail_is_raw": False}]),
    system("sudo-1", sudo_denied=[{"action": "upgrade_package", "pkgManager": "apt", "at": "2026-11-14T02:00:00Z",
                                    "error": "sudo: a password is required",
                                    "command": "apt-get -o DPkg::Lock::Timeout=60 install --only-upgrade -y vim"}]),
    system("repair-1", package_issues=2, package_issue_list=[{"title": "APT needs repair", "message": "dpkg was interrupted.",
                                                             "detected_at": "2026-11-09T17:44:36Z"}]),
    system("boot-1", needs_reboot=True, boot_id="b9"),
    system("eol-1", updates=4, security=1, lifecycle={"status": "eol", "label": "Debian 11", "eol": "2026-08-31",
                                                       "days_to_eol": -75}),
    system("down-1", reachable=False, updates=2),
], "schedules": [
    {"name": "Nightly 01", "type": "update", "enabled": True, "last_run_at": "2026-11-14T06:30:00Z",
     "status": "success", "message": "Checked 6 systems, upgraded 6, skipped 0"},
    {"name": "Nightly 02", "type": "update", "enabled": True, "last_run_at": "2026-11-14T08:40:00Z",
     "status": "warning", "message": "Checked 1 system, upgraded 0, skipped 0, 1 failed"},
    {"name": "Last week", "type": "reboot", "enabled": True, "last_run_at": "2026-11-05T09:00:00Z",
     "status": "success", "message": "old"},
    {"name": "Refresh", "type": "refresh", "enabled": True, "last_run_at": "2026-11-14T11:00:00Z",
     "status": "success", "message": "not a run of interest"},
]}


GAPS = {"upgrade_package": {"gap": "selected upgrades need a wrapper", "fix": "PR #403", "until": "use Upgrade all"}}
URL = "https://dash.example.test"


def test_each_immediate_class_is_one_issue_per_host_and_kind():
    issues, levels, _ = sw.watch_issues(REPORT, {}, NOW, 8, URL, GAPS)
    assert set(issues) == {"fail-1|upgrade-failed:upgrade_all", "sudo-1|sudo-denied:upgrade_package",
                           "repair-1|package-manager"}
    assert levels["fail-1|upgrade-failed:upgrade_all"] == "error"
    # unreachable is the dashboard's own immediate channel: never doubled here
    assert not [k for k in issues if k.startswith("down-1")]


def test_an_alert_quotes_the_run_links_the_system_and_says_what_to_do():
    issues, _, _ = sw.watch_issues(REPORT, {}, NOW, 8, URL, GAPS)
    text = issues["fail-1|upgrade-failed:upgrade_all"]
    assert "```\ndpkg: error processing package foo (--configure):\nE: dpkg was interrupted\n```" in text
    assert "Dashboard: https://dash.example.test/systems/7" in text
    assert "\nNext: " in text and "resolves by itself" in text
    assert "no error line recorded" not in "".join(issues.values())
    rep = issues["repair-1|package-manager"]
    assert rep.startswith("APT needs repair since 2026-11-09 17:44Z:") and "press Repair" in rep


def test_a_cut_off_run_is_quoted_and_labelled_never_an_empty_error():
    cut = {"systems": [system("cut-1", failed=[{"action": "upgrade_all", "at": "2026-11-14T07:00:00Z",
                                                "tail": ["Get:6 https://deb.example/x.deb [15.4 M"], "tail_is_raw": True}])]}
    text = sw.watch_issues(cut, {}, NOW, 8, URL, GAPS)[0]["cut-1|upgrade-failed:upgrade_all"]
    assert "it was cut off" in text and "Get:6" in text


def test_a_known_sudo_gap_names_its_fix_instead_of_reprovisioning():
    issues, levels, _ = sw.watch_issues(REPORT, {}, NOW, 8, URL, GAPS)
    text = issues["sudo-1|sudo-denied:upgrade_package"]
    assert "known gap, fix in PR #403; until then use Upgrade all." in text
    assert "provision this host again" not in text and levels["sudo-1|sudo-denied:upgrade_package"] == "warn"
    assert "$ sudo apt-get -o DPkg::Lock::Timeout=60 install --only-upgrade -y vim" in text
    other = {"systems": [system("sudo-2", sudo_denied=[{"action": "reboot", "at": "2026-11-14T02:00:00Z",
                                                        "error": "sudo: a password is required"}])]}
    text, = sw.watch_issues(other, {}, NOW, 8, URL, GAPS)[0].values()
    assert "provision this host again (provision_skpatch_hosts_nodes.yml -l sudo-2" in text


def test_a_sudo_denial_older_than_the_hosts_coverage_stamp_is_resolved():
    rep = {**REPORT, "coverage": {"sudo-1": {"provisioned_at": "2026-11-14T05:00:00Z", "actions": True}}}
    assert "sudo-1|sudo-denied:upgrade_package" not in sw.watch_issues(rep, {}, NOW, 8, URL, GAPS)[0]
    # a stamp from before the denial, or without actions, does not cover it
    for stamp in ({"provisioned_at": "2026-11-14T01:00:00Z", "actions": True},
                  {"provisioned_at": "2026-11-14T05:00:00Z", "actions": False}):
        rep = {**REPORT, "coverage": {"sudo-1": stamp}}
        assert "sudo-1|sudo-denied:upgrade_package" in sw.watch_issues(rep, {}, NOW, 8, URL, GAPS)[0]


def test_each_cleared_issue_gets_a_short_reason():
    rep = {"systems": [system("fail-1", last_ok={"check": "2026-11-14T08:00:00Z"}, last_clean_check="2026-11-14T08:00:00Z"),
                       system("sudo-1"), system("repair-1"), system("up-1", last_ok={"upgrade_all": "2026-11-14T09:00:00Z"})],
           "coverage": {"sudo-1": {"provisioned_at": "2026-11-14T05:00:00Z", "actions": True}}}
    why = sw.resolutions(rep, ["fail-1|upgrade-failed:upgrade_all", "sudo-1|sudo-denied:upgrade_package",
                               "repair-1|package-manager", "up-1|upgrade-failed:upgrade_package", "gone|reboot-pending"])
    assert why == {"fail-1|upgrade-failed:upgrade_all": "a clean check at 2026-11-14 08:00Z",
                   "sudo-1|sudo-denied:upgrade_package": "sudoers now covers it (provisioned 2026-11-14 05:00Z)",
                   "repair-1|package-manager": "the dashboard no longer reports a package manager issue",
                   "up-1|upgrade-failed:upgrade_package": "an upgrade succeeded at 2026-11-14 09:00Z",
                   "gone|reboot-pending": "the system is no longer in the dashboard"}


def test_a_reboot_alerts_only_after_eight_days_on_the_same_boot():
    _, _, ages = sw.watch_issues(REPORT, {}, NOW, 8)
    assert ages == {"boot-1": {"boot_id": "b9", "since": NOW.isoformat(timespec="seconds")}}
    later = NOW + dt.timedelta(days=8, hours=1)
    issues, _, ages2 = sw.watch_issues(REPORT, ages, later, 8, URL, GAPS)
    assert "boot-1|reboot-pending" in issues and ages2 == ages
    # a new boot (the host was rebooted, then needed another) starts the clock again
    rebooted = {"systems": [system("boot-1", needs_reboot=True, boot_id="b10")]}
    issues, _, ages3 = sw.watch_issues(rebooted, ages, later, 8)
    assert not issues and ages3["boot-1"]["boot_id"] == "b10"
    # no longer required: forgotten
    assert sw.watch_issues({"systems": [system("boot-1")]}, ages, later, 8)[2] == {}


def test_the_digest_has_updates_runs_lifecycle_and_open_issues():
    text = sw.digest_text(REPORT, {"sudo-1|sudo-denied:upgrade_package": {}}, NOW, 90, "skpatch daily summary")
    assert "Updates: 6 on 2 of 7 systems, 1 security" in text
    assert "- eol-1: 4 (1 security)" in text
    assert "Last 24 hours of scheduled runs: 2" in text and "Last week" not in text and "Refresh" not in text
    assert "⚠️ Nightly 02: Checked 1 system, upgraded 0, skipped 0, 1 failed" in text
    assert "- eol-1: Debian 11, eol, end of life 75 days ago (2026-08-31)" in text
    assert "Open issues: 1\n- sudo-1|sudo-denied:upgrade_package" in text
    assert "Unreachable now: down-1" in text


def test_a_support_end_inside_the_warning_window_is_listed():
    rep = {"systems": [system("lts-1", lifecycle={"status": "supported", "label": "Ubuntu 22.04",
                                                  "support_end": "2027-01-01", "days_to_support_end": 48})]}
    assert sw.lifecycle_lines(rep, 90) == ["- lts-1: Ubuntu 22.04, supported, end of standard support in 48 days (2027-01-01)"]
    assert sw.lifecycle_lines(rep, 30) == []


def _fake_ssh(tmp_path, report, rc=0, coverage=None):
    stub = tmp_path / "bin" / "ssh"
    stub.parent.mkdir()
    out = tmp_path / "report.out"
    out.write_text("noise\n@@SKP-COVERAGE@@" + json.dumps(coverage or {}) + "\n@@SKP-REPORT@@" + json.dumps(report) + "\n")
    stub.write_text(f"#!/bin/sh\ncat > {tmp_path}/stdin\nprintf '%s\\n' \"$@\" > {tmp_path}/argv\n"
                    f"cat {out}\nexit {rc}\n")
    stub.chmod(0o755)
    return stub.parent


def _run(tmp_path, *extra, report=REPORT, rc=0, coverage=None):
    bindir = _fake_ssh(tmp_path, report, rc, coverage)
    log = tmp_path / "hook.log"
    hook = tmp_path / "hook.sh"
    # like the Talk hook: print a message id on raise, log the ref on resolve
    hook.write_text(f'#!/bin/sh\nprintf "%s|%s|%s%s\\n" "$1" "$2" "$3" "${{5:+|ref=$5}}" >> {log}\n'
                    '[ "$1" = raise ] && echo 4242\n[ "$1" = post ] && echo 5151\nexit 0\n')
    hook.chmod(0o755)
    env = {"PATH": f"{bindir}:/usr/bin:/bin"}
    proc = subprocess.run([sys.executable, str(TOOL), "--ssh", "dash-node", "--register-as", "admin",
                           "--state", str(tmp_path / "state" / "e.json"), "--alert-hook", str(hook), *extra],
                          capture_output=True, text=True, env=env, timeout=60)
    return proc, log


def test_watch_raises_once_then_resolves_through_the_hook(tmp_path):
    proc, log = _run(tmp_path)
    assert proc.returncode == 1, proc.stderr
    assert sorted(log.read_text().splitlines()) == ["raise|fail-1|upgrade-failed:upgrade_all|error",
                                                    "raise|repair-1|package-manager|warn",
                                                    "raise|sudo-1|sudo-denied:upgrade_package|warn"]
    stdin = json.loads((tmp_path / "stdin").read_text())
    assert stdin == {"register_as": "admin", "history_days": 3}
    argv = (tmp_path / "argv").read_text()
    assert "BatchMode=yes" in argv and "dash-node" in argv and "docker" in argv and "node --no-warnings" in argv
    assert (tmp_path / "state" / "e.reboot.json").exists()


def test_watch_is_quiet_on_an_unchanged_fleet_and_resolves_a_fixed_host(tmp_path):
    _run(tmp_path)
    (tmp_path / "bin").rename(tmp_path / "bin1")
    fixed = {"systems": [s for s in REPORT["systems"] if s["name"] != "repair-1"], "schedules": []}
    proc, log = _run(tmp_path, report=fixed)
    assert proc.returncode == 1
    assert log.read_text().splitlines()[3:] == ["resolve|repair-1|package-manager|info|ref=4242"]


def test_a_reprovisioned_host_resolves_its_sudo_denial_in_the_same_thread(tmp_path):
    _run(tmp_path)
    state = json.loads((tmp_path / "state" / "e.json").read_text())
    assert state["sudo-1|sudo-denied:upgrade_package"]["ref"] == "4242"
    (tmp_path / "bin").rename(tmp_path / "bin1")
    proc, log = _run(tmp_path, coverage={"sudo-1": {"provisioned_at": "2026-11-14T05:00:00Z", "actions": True}})
    assert log.read_text().splitlines()[3:] == ["resolve|sudo-1|sudo-denied:upgrade_package|info|ref=4242"]
    assert "sudo-1|sudo-denied:upgrade_package" not in json.loads((tmp_path / "state" / "e.json").read_text())


def test_the_digest_posts_one_message_without_vulnerabilities(tmp_path):
    clean = {"systems": [s for s in REPORT["systems"] if not s.get("security")], "schedules": []}
    proc, log = _run(tmp_path, "--digest", report=clean)
    assert proc.returncode == 0, proc.stderr
    assert log.read_text().splitlines() == ["post|digest|info"]
    assert "skpatch daily summary" in proc.stdout
    assert "Vulnerabilities (pending security updates): none" in proc.stdout


def test_the_digest_posts_the_full_vulnerability_list_as_a_reply_in_its_thread(tmp_path):
    images = tmp_path / "images.json"
    images.write_text(json.dumps(IMAGES))
    proc, log = _run(tmp_path, "--digest", "--image-vulns", str(images), report=VULN_REPORT)
    assert proc.returncode == 0, proc.stderr
    assert log.read_text().splitlines() == ["post|digest|info", "post|digest-detail|info|ref=5151"]
    assert "Image vulnerabilities: 3 critical, 7 high (fix available) in 2 of 3 images" in proc.stdout
    assert "- CRITICAL CVE-2022-48174 busybox 1.36.0-r9 -> 1.36.1-r1" in proc.stdout


# --- vulnerabilities in the digest ---------------------------------------------

def _sec(name, *pkgs):
    ups = [{"package": p, "pkgManager": "apt", "current": "1.0", "new": "1.1", "repository": "jammy-security"} for p in pkgs]
    return system(name, updates=len(pkgs) + 1, security=len(pkgs), security_updates=ups)


VULN_REPORT = {"systems": [_sec("zeta-1", "openssl"), system("clean-1", updates=3),
                           _sec("alpha-1", "curl", "libssl3", "openssl", "sudo", "tzdata")], "schedules": []}


def _image(ref, services, vulns, **kw):
    return {"image": ref, "services": services, "status": "ok", "error": None, "ignored": 0, "cached": False,
            "critical": sum(v["severity"] == "CRITICAL" for v in vulns),
            "high": sum(v["severity"] == "HIGH" for v in vulns), "vulns": vulns, **kw}


def _v(sev, cve, pkg, inst="1.36.0-r9", fix="1.36.1-r1"):
    return {"id": cve, "severity": sev, "package": pkg, "installed": inst, "fixed": fix}


IMAGES = {"estate": "lab", "generated_at": "2026-11-14T06:15:00+00:00", "error": None,
          "totals": {"images": 3, "scanned": 2, "failed": 1, "critical": 3, "high": 7, "ignored": 2},
          "images": [
              _image("traefik:v3.1@sha256:" + "1" * 64, ["skproxy_traefik"], [_v("HIGH", "CVE-2025-1", "stdlib", "1.22", "1.22.9")]),
              _image("alpine:3.18.0@sha256:" + "2" * 64, ["skweb_app", "skweb_worker"],
                     [_v("CRITICAL", "CVE-2022-48174", "busybox"), _v("CRITICAL", "CVE-2022-48174", "busybox-binsh"),
                      _v("CRITICAL", "CVE-2022-48174", "ssl_client")] + [_v("HIGH", f"CVE-2024-{n}", "libssl3") for n in range(6)]),
              {"image": "ghcr.io/example/private:1@sha256:" + "3" * 64, "services": ["skpriv_x"], "status": "failed",
               "error": "trivy exit 1: UNAUTHORIZED", "critical": 0, "high": 0, "vulns": [], "ignored": 0}]}


def test_the_digest_lists_security_updates_by_host_compactly():
    text = sw.digest_text(VULN_REPORT, {}, NOW, 90, "skpatch daily summary")
    assert "Vulnerabilities (pending security updates): 6 on 2 host(s)" in text
    # sorted by host, the first three packages in the main message
    assert "- alpha-1: curl, libssl3, openssl (+2 more)\n- zeta-1: openssl" in text
    assert "clean-1:" not in text.split("Vulnerabilities")[1]
    assert "Image vulnerabilities" not in text  # not configured: no line at all


def test_the_digest_without_any_vulnerability_says_none_and_has_no_reply():
    rep = {"systems": [system("clean-1", updates=3)], "schedules": []}
    assert "Vulnerabilities (pending security updates): none" in sw.digest_text(rep, {}, NOW, 90, "t")
    assert sw.digest_detail(rep, None, "t") is None
    clean = {**IMAGES, "totals": {"images": 1, "scanned": 1, "failed": 0, "critical": 0, "high": 0},
             "images": [_image("a:1", ["s"], [])]}
    assert "Image vulnerabilities: 0 critical, 0 high (fix available) in 0 of 1 images" in sw.digest_text(rep, {}, NOW, 90, "t", clean)
    assert sw.digest_detail(rep, clean, "t") is None


def test_the_digest_counts_image_vulnerabilities_and_ranks_the_worst_images_first():
    text = sw.digest_text(VULN_REPORT, {}, NOW, 90, "t", IMAGES)
    assert "Image vulnerabilities: 3 critical, 7 high (fix available) in 2 of 3 images, 2 ignored" in text
    block = text.split("Image vulnerabilities")[1]
    assert block.index("alpine:3.18.0 (skweb_app, skweb_worker): 3 critical, 6 high") < block.index("traefik:v3.1 (skproxy_traefik): 0 critical, 1 high")
    assert "sha256:" not in block
    wide = {**IMAGES, "images": [_image("w:1", [f"svc{n}" for n in range(5)], [_v("HIGH", "CVE-1", "p")])]}
    assert "- w:1 (svc0, svc1, svc2 +2 more): 0 critical, 1 high" in sw.digest_text(VULN_REPORT, {}, NOW, 90, "t", wide)
    assert "- scan failed for 1 image(s): ghcr.io/example/private:1" in block
    assert "CVE-" not in text  # the ids go in the reply only


def test_the_reply_lists_every_package_and_cve_with_versions():
    detail = sw.digest_detail(VULN_REPORT, IMAGES, "skpatch lab daily summary")
    lines = detail.splitlines()
    assert lines[0] == "🔎 skpatch lab daily summary: vulnerabilities, full list"
    assert lines[1:3] == ["Security updates by host:", "alpha-1: 5"]
    assert "- sudo 1.0 -> 1.1 (apt)" in lines and "zeta-1: 1" in lines
    assert lines.index("alpha-1: 5") < lines.index("zeta-1: 1")
    assert "alpine:3.18.0 (skweb_app, skweb_worker): 3 critical, 6 high" in lines
    assert "- CRITICAL CVE-2022-48174 busybox-binsh 1.36.0-r9 -> 1.36.1-r1" in lines
    assert "ghcr.io/example/private:1: scan failed: trivy exit 1: UNAUTHORIZED" in lines


def test_a_report_without_package_names_still_lists_the_host():
    rep = {"systems": [system("old-1", updates=4, security=2)]}
    assert "- old-1: 2 security update(s), names not in this report" in sw.digest_text(rep, {}, NOW, 90, "t")
    assert "- (package names not in this report)" in sw.digest_detail(rep, None, "t")


def test_a_long_list_is_cut_to_the_limit_with_an_and_n_more_line():
    many = {**IMAGES, "images": [_image("big:1", ["s"], [_v("HIGH", f"CVE-2026-{n:05d}", f"pkg{n}") for n in range(2000)])]}
    detail = sw.digest_detail({"systems": []}, many, "t", limit=4000)
    assert len(detail) <= 4000
    last = detail.splitlines()[-1]
    assert last.startswith("... and ") and last.endswith(" more lines (cut to fit one Talk message)")
    shown = sum(l.startswith("- HIGH") for l in detail.splitlines())
    assert int(last.split()[2]) == 2000 - shown
    # the default limit leaves room under Talk's 32000 characters
    assert len(sw.digest_detail({"systems": []}, many, "t")) <= 30000
    assert sw.fit(["a", "b"], 100) == "a\nb"


def test_a_failed_or_stale_image_scan_is_said_not_hidden(tmp_path):
    text = sw.digest_text(VULN_REPORT, {}, NOW, 90, "t", {"error": "docker service ls failed (exit 255): x"})
    assert "Image vulnerabilities: scan failed: docker service ls failed (exit 255): x" in text
    stale = sw.digest_text(VULN_REPORT, {}, NOW + dt.timedelta(days=2), 90, "t", IMAGES)
    assert "(stale: last scan 2026-11-14 06:15Z)" in stale
    missing = sw.load_image_vulns(tmp_path / "nope.json")
    assert "no scan result at" in missing["error"]


def test_a_failed_report_is_exit_2_and_alerts_nothing(tmp_path):
    proc, log = _run(tmp_path, rc=3)
    assert proc.returncode == 2 and "report failed" in proc.stderr
    assert not log.exists()


def test_the_watch_units_share_state_and_the_talk_env():
    units = ROLE / "tools" / "systemd"
    watch = (units / "skpatch-watch@.service").read_text()
    digest = (units / "skpatch-watch-digest@.service").read_text()
    for u in (watch, digest):
        assert "StateDirectory=skpatch-hosts/watch" in u and '--state "$STATE_DIRECTORY/%i.json"' in u
        assert "EnvironmentFile=-%h/.config/skpatch-talk/%i.env" in u
    assert "SuccessExitStatus=1" in watch and "--digest" in digest
    assert "OnCalendar=*:0/15" in (units / "skpatch-watch@.timer").read_text()
    assert "OnCalendar=*-*-* 07:00:00" in (units / "skpatch-watch-digest@.timer").read_text()


def _node_ssh(tmp_path, report, dash_node):
    """Fake ssh: only `dash_node` runs the dashboard container; every other node
    answers like the real remote command does (exit 3, no container)."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    out = tmp_path / "report.out"
    out.write_text("@@SKP-COVERAGE@@{}\n@@SKP-REPORT@@" + json.dumps(report) + "\n")
    stub = bindir / "ssh"
    stub.write_text("#!/bin/sh\n"
                    "for a in \"$@\"; do last_host=\"$prev\"; prev=\"$a\"; done\n"
                    f"echo \"$last_host\" >> {tmp_path}/tried\n"
                    f"[ \"$last_host\" = {dash_node} ] || {{ echo 'no dashboard container on this node' >&2; exit 3; }}\n"
                    f"cat > /dev/null; cat {out}\n")
    stub.chmod(0o755)
    return bindir


def _run_nodes(tmp_path, nodes, dash_node, report=REPORT):
    bindir = _node_ssh(tmp_path, report, dash_node)
    args = [a for n in nodes for a in ("--ssh", n)]
    return subprocess.run([sys.executable, str(TOOL), *args, "--register-as", "admin",
                           "--state", str(tmp_path / "state" / "e.json")],
                          capture_output=True, text=True, env={"PATH": f"{bindir}:/usr/bin:/bin"}, timeout=60)


def test_watch_finds_the_dashboard_after_swarm_moves_it(tmp_path):
    # The swarm rescheduled the dashboard from the first node to the third.
    proc = _run_nodes(tmp_path, ["wrk1", "wrk2", "wrk3"], dash_node="wrk3")
    assert "watch failed" not in proc.stderr, proc.stderr
    assert "open issue(s)" in proc.stdout
    assert (tmp_path / "tried").read_text().split() == ["wrk1", "wrk2", "wrk3"]


def test_watch_fails_when_no_listed_node_runs_the_dashboard(tmp_path):
    proc = _run_nodes(tmp_path, ["wrk1", "wrk2"], dash_node="wrk9")
    assert proc.returncode == 2
    assert "no dashboard container" in proc.stderr
    assert "wrk1" in proc.stderr and "wrk2" in proc.stderr


def test_watch_does_not_try_other_nodes_after_a_real_failure(tmp_path):
    # exit 3 means "not here"; any other failure on the dashboard's node is reported as is.
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "ssh").write_text(f"#!/bin/sh\necho x >> {tmp_path}/tried\necho 'boom' >&2\nexit 1\n")
    (bindir / "ssh").chmod(0o755)
    proc = subprocess.run([sys.executable, str(TOOL), "--ssh", "a", "--ssh", "b", "--register-as", "admin",
                           "--state", str(tmp_path / "e.json")],
                          capture_output=True, text=True, env={"PATH": f"{bindir}:/usr/bin:/bin"}, timeout=60)
    assert proc.returncode == 2 and "boom" in proc.stderr
    assert (tmp_path / "tried").read_text().count("x") == 1
