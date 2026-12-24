"""Nextcloud must see the real client address, and nobody but the edge may
choose it.

Brute-force throttling, rate limits and the audit log all key on the address
Nextcloud resolves. If a whole private range is trusted to send
X-Forwarded-For, any host in it can make its failures land on someone else's
address (or spread its own over many). If CF-Connecting-IP is honored on an
estate that is not behind Cloudflare, every client can set its own address.
And an unbounded Redis session lock let one dead request stall a session for
up to two hours, filling the Apache worker pool until the site stopped."""
import configparser
import pathlib

import jinja2
import pytest
import yaml

SKHUB = pathlib.Path(__file__).resolve().parents[1] / "ansible/optional/skhub"
ENV = SKHUB / "src/config/skhub/skhub.env.j2"
NOTIFY = SKHUB / "templates/notify-push.config.php.j2"
SESSION = SKHUB / "src/config/skhub/php-redis-session.ini.j2"
REMOTEIP = SKHUB / "src/config/skhub/apache-remoteip.conf.j2"
COMPOSE = SKHUB / "src/config/skhub/skhub.yml.j2"
PLAYBOOKS = sorted(SKHUB.glob("deploy_skhub-*.yml"))
BASE = {"CLUSTERNAME": "cluster1", "DOMAIN": "example.com"}
OVERLAY = ["172.16.200.0/24", "172.16.201.0/24", "172.16.202.0/24"]


def render(path, top=None, **over):
    env = jinja2.Environment(undefined=jinja2.ChainableUndefined, trim_blocks=True,
                             keep_trailing_newline=True)
    env.filters.setdefault("to_json", __import__("json").dumps)
    return env.from_string(path.read_text()).render(
        app="skhub", env="prod", skhub=dict(BASE, **over), fence_service_name="skfenceha",
        _hostname="skhub.cluster1.example.com", **(top or {}))


def env_value(text, key):
    return next(l.split("=", 1)[1] for l in text.splitlines() if l.startswith(key + "="))


def test_trusted_proxies_default_is_the_edge_overlay_only():
    value = env_value(render(ENV), "TRUSTED_PROXIES").split()
    assert value == OVERLAY
    assert "10.0.0.0/8" not in value and "172.16.0.0/12" not in value


def test_trusted_proxies_follows_the_nextcloud_list_and_explicit_override():
    assert env_value(render(ENV, notify_push_trusted_proxies=["172.16.9.0/24"]),
                     "TRUSTED_PROXIES") == "172.16.9.0/24"
    assert env_value(render(ENV, trusted_proxies="172.16.8.0/24"),
                     "TRUSTED_PROXIES") == "172.16.8.0/24"


def test_image_private_range_rewrite_stays_off():
    assert env_value(render(ENV), "APACHE_DISABLE_REWRITE_IP") == "1"


def test_cf_connecting_ip_only_trusted_behind_cloudflare():
    direct = render(NOTIFY)
    assert "HTTP_CF_CONNECTING_IP" not in direct
    assert '["HTTP_X_FORWARDED_FOR"]' in direct
    tunnel = render(NOTIFY, CLOUDFLARED=True)
    assert '["HTTP_CF_CONNECTING_IP", "HTTP_X_FORWARDED_FOR"]' in tunnel


def test_nextcloud_trusted_proxies_default_is_the_edge_overlay_only():
    assert '"trusted_proxies" ' not in render(NOTIFY)  # PHP array, not JSON keys
    assert "'trusted_proxies' => " + __import__("json").dumps(OVERLAY) in render(NOTIFY)


def ini(text):
    cp = configparser.ConfigParser()
    cp.read_string("[s]\n" + text)
    return cp["s"]


def test_redis_session_lock_is_bounded_by_default():
    s = ini(render(SESSION))
    assert s["redis.session.locking_enabled"] == "1"
    expire, retries, wait = (int(s["redis.session.lock_expire"]),
                             int(s["redis.session.lock_retries"]),
                             int(s["redis.session.lock_wait_time"]))
    assert 0 < expire <= 300, "0 means max_execution_time (7200 here)"
    assert retries > 0, "-1 spins forever on an orphaned lock"
    assert retries * wait / 1e6 <= 60, "a waiter must give up within a minute"
    assert s["redis.session.lock_failure_readonly"] == "1", (
        "without it a waiter that gives up fails session_start and is answered as logged out")


def test_redis_session_lock_is_tunable():
    s = ini(render(SESSION, PHP_REDIS_SESSION_LOCK_EXPIRE=30,
                   PHP_REDIS_SESSION_LOCK_RETRIES=100, PHP_REDIS_SESSION_LOCK_WAIT_TIME=50000))
    assert (s["redis.session.lock_expire"], s["redis.session.lock_retries"],
            s["redis.session.lock_wait_time"]) == ("30", "100", "50000")


def nextcloud_volumes(**over):
    return yaml.safe_load(render(COMPOSE, **over))["services"]["nextcloud"]["volumes"]


@pytest.mark.parametrize("mode", ["apache", "fpm"])
def test_session_ini_is_mounted_last_in_both_modes(mode):
    assert ("/var/data/config/skhub-prod/php-redis-session.ini:"
            "/usr/local/etc/php/conf.d/zz-redis-session-custom.ini:ro") in nextcloud_volumes(PHP_MODE=mode)


def test_remoteip_is_opt_in_and_apache_only():
    target = "/etc/apache2/conf-enabled/zz-skhub-remoteip.conf"
    assert not any(target in v for v in nextcloud_volumes())
    assert any(target in v for v in nextcloud_volumes(APACHE_REMOTEIP=True))
    assert not any(target in v for v in nextcloud_volumes(APACHE_REMOTEIP=True, PHP_MODE="fpm"))


def test_remoteip_trusts_only_the_nextcloud_proxy_list():
    lines = [l for l in render(REMOTEIP).splitlines() if l and not l.startswith("#")]
    assert lines[0] == "RemoteIPHeader X-Forwarded-For"
    assert lines[1:] == ["RemoteIPInternalProxy " + p for p in OVERLAY]
    custom = render(REMOTEIP, notify_push_trusted_proxies=["172.16.9.0/24"])
    assert "RemoteIPInternalProxy 172.16.9.0/24" in custom and "172.16.200.0/24" not in custom


@pytest.mark.parametrize("playbook", PLAYBOOKS, ids=lambda p: p.name)
def test_playbooks_render_the_new_files(playbook):
    text = playbook.read_text()
    assert 'src: "php-redis-session.ini.j2"' in text
    assert 'src: "apache-remoteip.conf.j2"' in text


HUB_OVERLAY = "172.16.81.0/24"


def test_play_default_trust_adds_the_hubs_own_overlay():
    """notify_push calls http://nextcloud from the hub's own overlay; with only the
    edge trusted its self-test fails, so the computed default must include it."""
    for play in PLAYBOOKS:
        tasks = [t for pl in yaml.safe_load(play.read_text())
                 for t in (pl.get("pre_tasks") or []) + (pl.get("tasks") or [])]
        fact = next(t for t in tasks if "skhub_trusted_proxies_default" in (t.get("set_fact") or {}))
        assert "always" in fact.get("tags", []), play.name
        expr = fact["set_fact"]["skhub_trusted_proxies_default"]
        env_name = play.stem.split("-")[-1]
        nets = [{"name": f"skhub-{env_name}", "subnet": HUB_OVERLAY},
                {"name": f"cloud-public-{env_name}", "subnet": "172.16.200.0/24"}]
        out = jinja2.Environment().from_string(expr).render(app="skhub", env=env_name, app_networks=nets)
        value = __import__("ast").literal_eval(out)
        assert value == OVERLAY + [HUB_OVERLAY], (play.name, value)
        empty = jinja2.Environment().from_string(expr).render(app="skhub", env=env_name)
        assert __import__("ast").literal_eval(empty) == OVERLAY, play.name


def test_templates_use_the_play_default_when_the_vault_is_silent():
    dflt = {"skhub_trusted_proxies_default": OVERLAY + [HUB_OVERLAY]}
    assert env_value(render(ENV, top=dflt), "TRUSTED_PROXIES").split() == OVERLAY + [HUB_OVERLAY]
    assert HUB_OVERLAY in render(NOTIFY, top=dflt)
    assert HUB_OVERLAY in render(REMOTEIP, top=dflt, APACHE_REMOTEIP=True)
    # an explicit vault list still wins
    assert env_value(render(ENV, top=dflt, notify_push_trusted_proxies=["172.16.9.0/24"]),
                     "TRUSTED_PROXIES") == "172.16.9.0/24"


def test_notify_push_self_test_is_a_failing_post_deploy_verify():
    for play in PLAYBOOKS:
        tasks = [t for pl in yaml.safe_load(play.read_text())
                 for t in (pl.get("pre_tasks") or []) + (pl.get("tasks") or [])]
        t = next(t for t in tasks if "notify_push:self-test" in str(t.get("shell", "")))
        assert "|| true" not in t["shell"], play.name
        assert t.get("failed_when") == "_notify_push_selftest_fatal and notify_push_selftest.rc != 0", play.name
        assert "default(true)" in t["vars"]["_notify_push_selftest_fatal"], play.name
        assert "post-deploy" in t.get("tags", []), play.name
        assert "not ansible_check_mode" in t.get("when", ""), play.name
