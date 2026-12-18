"""estate.yml schema 1 (settings.py) and the answers file (answers.py)."""
from __future__ import annotations

import copy
import sys
from pathlib import Path

import pytest
import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import sk_estate_testkit as kit  # noqa: E402
from sk_estate import EstateError, answers, settings  # noqa: E402

STARTER = HERE.parent / "templates" / "config-repo" / "starter"


@pytest.fixture
def raw():
    return yaml.safe_load((STARTER / "estate.yml.example").read_text())


def test_the_shipped_example_is_valid_and_loads(raw):
    assert settings.validate(raw) == []
    s = settings.normalize(raw)
    assert s["profile"] == "tunnel" and s["firewall"]["enabled"] is True
    assert s["private_client_cidrs"] is None


@pytest.mark.parametrize("mutate,needle", [
    (lambda e: e.update(unknown_key=1), "unknown_key: unknown key"),
    (lambda e: e["sso"].update(extra=1), "sso.extra: unknown key"),
    (lambda e: e.update(schema=2), "schema"),
    (lambda e: e.update(schema=True), "schema"),
    (lambda e: e.update(domain="Example.com"), "domain"),
    (lambda e: e.update(domain="com"), "domain"),
    (lambda e: e.update(cluster_name="A"), "cluster_name"),
    (lambda e: e.update(env="dev"), "env"),
    (lambda e: e.update(profile="mesh"), "profile"),
    (lambda e: e.update(hostnames="cluster"), "tunnel profile requires flat"),
    (lambda e: e.update(framework_ref="main"), "framework_ref"),
    (lambda e: e.update(vault_password_file="relative/pass"), "vault_password_file"),
    (lambda e: e.update(acme_email="nobody"), "acme_email"),
    (lambda e: e["sso"].update(image="ghcr.io/goauthentik/server:latest"), "sso.image"),
    (lambda e: e["tailscale"].update(enabled="yes"), "tailscale.enabled"),
    (lambda e: e["cloudflare"].update(tunnel_source="both"), "tunnel_source"),
    (lambda e: e.update(overrides={"nonsuch": {}}), "overrides.nonsuch"),
    (lambda e: e.update(overrides={"skdoor": {"TUNNEL_TOKEN": "x"}}), "overrides.skdoor.TUNNEL_TOKEN"),
    (lambda e: e.update(overrides={"sksso": {"postgres_password": "x"}}), "overrides.sksso.postgres_password"),
    (lambda e: e.update(overrides={"sktailnet": {"AUTH_KEY": "x"}}), "overrides.sktailnet.AUTH_KEY"),
    (lambda e: e.update(overrides={"skfence": {"CLOUDFLARE_DNS_API_TOKEN": "x"}}), "CLOUDFLARE_DNS_API_TOKEN"),
    (lambda e: e["cloudflare"].update(account_id="acct-1"), "account_id"),
    (lambda e: e["cloudflare"].update(account_id="A" * 32), "account_id"),
    (lambda e: e["swarm"].update(default_addr_pool="not-a-cidr"), "default_addr_pool"),
    (lambda e: e["swarm"].update(default_addr_pool="198.51.100.5/24"), "default_addr_pool"),
    (lambda e: e.update(private_client_cidrs=["nope"]), "private_client_cidrs"),
    (lambda e: e["dashboard"].update(label="a.b"), "dashboard.label"),
    (lambda e: e["sso"].update(label="a.b"), "sso.label: one DNS label"),
    (lambda e: e["sso"].update(label="Login"), "sso.label: one DNS label"),
    (lambda e: e["sso"].update(label=""), "sso.label: one DNS label"),
    (lambda e: e["sso"].update(label="a" * 64), "sso.label: one DNS label"),
    (lambda e: e["sso"].update(label=7), "sso.label: one DNS label"),
    (lambda e: e["sso"].update(label="-x"), "sso.label: one DNS label"),
    (lambda e: e.update(cluster_name="demo\n"), "cluster_name"),
    (lambda e: e.update(framework_ref="skstacks-v1.2.3\n"), "framework_ref"),
    (lambda e: e.update(acme_email="ops@example.com\n"), "acme_email"),
    (lambda e: e["sso"].update(admin_email="ops@example.com\n"), "sso.admin_email"),
    (lambda e: e["sso"].update(image=settings.DEFAULT_SSO_IMAGE + "\n"), "sso.image"),
    (lambda e: e["cloudflare"].update(account_id="a" * 32 + "\n"), "account_id"),
    (lambda e: e["sso"].update(label="login\n"), "sso.label: one DNS label"),
    (lambda e: e["dashboard"].update(label="panel\n"), "dashboard.label: one DNS label"),
    (lambda e: e.update(domain="example.com\n"), "domain"),
    (lambda e: (e["sso"].update(label="same"), e["dashboard"].update(label="same")),
     "sso.label: must differ from dashboard.label"),
    (lambda e: e["sso"].update(label="traefik"), "sso.label: must differ from dashboard.label"),
    (lambda e: (e["sso"].update(label="traefik"), e["dashboard"].update(label="panel")), "sso.label: 'traefik' is reserved"),
    (lambda e: e["sso"].update(label="www"), "sso.label: 'www' is reserved"),
    (lambda e: e["sso"].update(label="capauth"), "sso.label: 'capauth' is reserved"),
    (lambda e: e["sso"].update(label="skfence"), "sso.label: 'skfence' is reserved"),
    (lambda e: e.update(profile="tailnet", firewall={"enabled": False}), "firewall.enabled"),
    (lambda e: e.update(profile="tailnet", tailscale={"enabled": False}), "tailscale.enabled"),
    (lambda e: e.update(profile="direct", tailscale={"enabled": False}), "public_address"),
    (lambda e: e.update(ssh={"tailnet_only": True}, tailscale={"enabled": False}, profile="direct",
                        public_address={"ipv4": "192.0.2.10"}), "ssh.tailnet_only"),
    (lambda e: e.update(public_address={"ipv4": "999.1.1.1"}), "public_address.ipv4"),
    (lambda e: e.update(tls={"ca_bundle": "ca.pem"}), "tls.ca_bundle"),
    (lambda e: e.update(tls={"ca_bundle": 7}), "tls.ca_bundle"),
    (lambda e: e.update(tls={"ca_bundle": "/etc/ca.pem\n"}), "tls.ca_bundle"),
    (lambda e: e.update(tls={"ca_bundle": "/etc/ca.pem\r"}), "tls.ca_bundle"),
    (lambda e: e.update(tls={"ca_bundle": "/etc/ca\t.pem"}), "tls.ca_bundle"),
    (lambda e: e.update(tls={"bundle": "/etc/ca.pem"}), "tls.bundle: unknown key"),
])
def test_invalid_settings_are_refused(raw, mutate, needle):
    e = copy.deepcopy(raw)
    mutate(e)
    assert any(needle in x for x in settings.validate(e)), settings.validate(e)


@pytest.mark.parametrize("profile", ["tunnel", "tailnet"])
def test_profiles_validate(raw, profile):
    e = copy.deepcopy(raw)
    e["profile"] = profile
    if profile == "tailnet":
        assert any("must be true for tailnet" in x for x in settings.validate(e))  # the example is the Cloudflare door
        e["tailscale"]["enabled"] = True
    assert settings.validate(e) == []


def test_tls_ca_bundle_is_optional_and_may_name_a_missing_file(raw):
    e = copy.deepcopy(raw)
    assert settings.validate(e) == [] and settings.normalize(e)["tls"] == {"ca_bundle": ""}
    e["tls"] = {"ca_bundle": "/etc/not-there-yet/ca.pem"}
    assert settings.validate(e) == []
    assert settings.normalize(e)["tls"] == {"ca_bundle": "/etc/not-there-yet/ca.pem"}
    assert "tls:" in settings.dump(settings.normalize(e))
    assert "tls:" not in settings.dump(settings.normalize(raw))


def test_direct_profile_with_address_or_auto(raw):
    e = copy.deepcopy(raw)
    e.update(profile="direct", tailscale={"enabled": False}, public_address={"ipv4": "auto"})
    assert settings.validate(e) == []
    e["public_address"] = {"ipv4": "192.0.2.10", "ipv6": ""}
    assert settings.validate(e) == []


def test_parse_raises_65_with_the_problems(raw):
    raw["profile"] = "mesh"
    with pytest.raises(EstateError) as exc:
        settings.parse(raw)
    assert exc.value.code == 65 and "profile" in str(exc.value)


def test_load_missing_or_broken_file_is_65(tmp_path):
    for content in (None, "key: [unclosed"):
        p = tmp_path / "estate.yml"
        p.unlink(missing_ok=True)
        if content:
            p.write_text(content)
        with pytest.raises(EstateError) as exc:
            settings.load(p)
        assert exc.value.code == 65


def test_defaults_follow_the_profile(raw):
    raw["profile"] = "direct"
    raw["tailscale"].pop("enabled")
    raw["public_address"] = {"ipv4": "192.0.2.10"}
    s = settings.normalize(raw)
    assert s["tailscale"]["enabled"] is False
    assert settings.effective_private_client_cidrs(s) == []
    raw["profile"] = "tailnet"
    assert settings.normalize(raw)["tailscale"]["enabled"] is True


def test_private_client_cidrs_default_explicit_and_none(raw):
    s = settings.normalize(raw)
    assert s["tailscale"]["enabled"] is False  # the shipped example: the Cloudflare door alone
    assert settings.effective_private_client_cidrs(s) == []  # nobody is private, so private apps are refused
    s["tailscale"]["enabled"] = True
    assert settings.effective_private_client_cidrs(s) == list(settings.TAILNET_CIDRS)
    s["private_client_cidrs"] = ["203.0.113.0/24"]
    assert settings.effective_private_client_cidrs(s) == ["203.0.113.0/24"]


def test_hostnames_schemes(raw):
    s = settings.normalize(raw)
    assert settings.sso_host(s) == "sso.example.com" and settings.dashboard_host(s) == "traefik.example.com"
    s["hostnames"] = "cluster"
    assert settings.sso_host(s) == "sso.estate.example.com"


def test_dump_round_trips_and_omits_unset(raw):
    s = settings.normalize(raw)
    s["framework_ref"] = None
    text = settings.dump(s)
    assert "private_client_cidrs" not in text and "framework_ref" not in text
    assert settings.validate(yaml.safe_load(text)) == []


def test_tailnet_literals_live_in_one_file_only():
    needles = settings.TAILNET_CIDRS
    hits = [p.name for p in sorted(HERE.rglob("*")) if p.is_file() and p.suffix in (".py", ".md", ".txt", ".yml")
            and p.name != Path(__file__).name and any(n in p.read_text() for n in needles)]
    assert hits == ["settings.py"]


# ------------------------------------------------------------- answers ----

def _write(tmp_path, **over):
    return kit.write_answers(tmp_path, **over)


def test_valid_answers_load(tmp_path):
    a = answers.load(_write(tmp_path), env={})
    assert a.settings["domain"] == "example.com" and a.sample_app is True
    assert a.secrets == {"cloudflare_api_token": "test-token-not-real",
                         "cloudflare_acme_token": "test-acme-token-not-real",
                         "tailscale_auth_key": "tskey-auth-not-real"}
    assert "test-token-not-real" not in repr(a)


@pytest.mark.parametrize("uncomment", [False, True])
def test_the_shipped_answers_example_is_well_formed(tmp_path, uncomment):
    text = (STARTER / "answers.yml.example").read_text()
    if uncomment:  # the Tailscale add-on block, as a user turns it on
        text = "\n".join(line[2:] if line.startswith(("# tailscale:", "#   ")) else line for line in text.splitlines())
    raw = yaml.safe_load(text)
    for sect, key in (("cloudflare", "api_token_file"), ("cloudflare", "acme_token_file"),
                      ("tailscale", "auth_key_file")):
        if sect not in raw:
            continue
        f = tmp_path / key
        f.write_text("test-token-not-real\n")
        raw[sect][key] = str(f)
    raw["sso"]["admin_password_file"] = ""
    raw["cloudflare"]["tunnel_token_file"] = ""
    a = answers.from_mapping(raw, env={})
    assert a.settings["profile"] == "tunnel" and a.sample_app is True
    assert a.settings["tailscale"]["enabled"] is uncomment and a.tailscale_stated is uncomment
    assert ("tailscale_auth_key" in a.secrets) is uncomment
    assert answers.tailscale_unstated_problem(a) is None


@pytest.mark.parametrize("key,where", [
    ("api_token", "cloudflare"), ("acme_token", "cloudflare"), ("auth_key", "tailscale"),
    ("admin_password", "sso"), ("password", ""),
])
def test_inline_secret_is_refused_with_64(tmp_path, key, where):
    raw = yaml.safe_load(_write(tmp_path).read_text())
    (raw[where] if where else raw)[key] = "test-token-not-real"
    with pytest.raises(EstateError) as exc:
        answers.from_mapping(raw, env={})
    assert exc.value.code == 64 and "test-token-not-real" not in str(exc.value)


@pytest.mark.parametrize("mutate,needle", [
    (lambda r: r.update(bogus=1), "bogus"),
    (lambda r: r["sso"].update(bogus=1), "sso.bogus"),
    (lambda r: r.update(profile="mesh"), "profile"),
    (lambda r: r.update(hostnames="deep"), "hostnames"),
    (lambda r: r["cloudflare"].update(tunnel_source="x"), "tunnel_source"),
    (lambda r: r["tailscale"].update(enabled="yes"), "tailscale.enabled"),
    (lambda r: r.update(sample_app="yes"), "sample_app"),
    (lambda r: r.update(domain=5), "domain"),
    (lambda r: r.pop("domain"), "domain"),
    (lambda r: r["sso"].pop("admin_email"), "sso.admin_email"),
    (lambda r: r.update(profile="direct", tailscale={"enabled": False}), "public_address"),
    (lambda r: r.update(sso="admin"), "sso"),
])
def test_bad_answers_are_65(tmp_path, mutate, needle):
    raw = yaml.safe_load(_write(tmp_path).read_text())
    mutate(raw)
    with pytest.raises(EstateError) as exc:
        answers.from_mapping(raw, env={})
    assert exc.value.code == 65 and needle in str(exc.value)


def test_non_mapping_and_bad_yaml_and_missing_file(tmp_path):
    with pytest.raises(EstateError) as exc:
        answers.from_mapping(["a"], env={})
    assert exc.value.code == 65
    bad = tmp_path / "bad.yml"
    bad.write_text("a: [")
    with pytest.raises(EstateError) as exc:
        answers.load(bad)
    assert exc.value.code == 65
    with pytest.raises(EstateError) as exc:
        answers.load(tmp_path / "missing.yml")
    assert exc.value.code == 64


def test_secret_from_environment_and_file_wins(tmp_path):
    path = _write(tmp_path)
    raw = yaml.safe_load(path.read_text())
    raw["cloudflare"].pop("api_token_file")
    env = {"SK_ESTATE_CLOUDFLARE_API_TOKEN": "env-token-not-real\n",
           "SK_ESTATE_CLOUDFLARE_ACME_TOKEN": "env-acme-not-real"}
    a = answers.from_mapping(raw, env=env)
    assert a.secrets["cloudflare_api_token"] == "env-token-not-real"
    assert a.secrets["cloudflare_acme_token"] == "test-acme-token-not-real"  # file wins


def test_empty_or_missing_secret_file_is_65(tmp_path):
    path = _write(tmp_path)
    (tmp_path / "cf-token").write_text("  \n")
    with pytest.raises(EstateError) as exc:
        answers.load(path, env={})
    assert exc.value.code == 65 and "empty" in str(exc.value)
    (tmp_path / "cf-token").unlink()
    with pytest.raises(EstateError) as exc:
        answers.load(path, env={})
    assert exc.value.code == 65


def test_admin_password_file_is_supplied_not_generated(tmp_path):
    (tmp_path / "admin-pw").write_text("test-admin-not-real\n")
    a = answers.load(_write(tmp_path, sso={"admin_email": "admin@example.com",
                                           "admin_password_file": str(tmp_path / "admin-pw")}), env={})
    assert a.secrets["sksso_bootstrap_password"] == "test-admin-not-real" and a.admin_password_supplied


@pytest.mark.parametrize("profile,ts,source,expect", [
    ("tunnel", True, "api", ["cloudflare_api_token", "cloudflare_acme_token", "tailscale_auth_key"]),
    ("tunnel", True, "token", ["cloudflare_api_token", "cloudflare_acme_token", "cloudflare_tunnel_token",
                               "tailscale_auth_key"]),
    ("tailnet", True, "api", ["cloudflare_api_token", "cloudflare_acme_token", "tailscale_auth_key"]),
])
def test_required_secrets_per_profile(profile, ts, source, expect):
    s = {"profile": profile, "cloudflare": {"tunnel_source": source}, "tailscale": {"enabled": ts, "login": "authkey"}}
    assert answers.required_secrets(s) == expect


def test_required_secrets_direct_without_tailscale_and_url_login():
    s = {"profile": "direct", "cloudflare": {"tunnel_source": "api"}, "tailscale": {"enabled": False, "login": "authkey"}}
    assert answers.required_secrets(s) == ["cloudflare_api_token", "cloudflare_acme_token"]
    s = {"profile": "tailnet", "cloudflare": {"tunnel_source": "api"}, "tailscale": {"enabled": True, "login": "url"}}
    assert "tailscale_auth_key" not in answers.required_secrets(s)


@pytest.mark.parametrize("ts_reply,stated,enabled,want_secrets", [
    ("", False, False, {"cloudflare_api_token", "cloudflare_acme_token"}),  # Enter: the Cloudflare door alone
    ("no", True, False, {"cloudflare_api_token", "cloudflare_acme_token"}),
    ("yes", True, True, {"cloudflare_api_token", "cloudflare_acme_token", "tailscale_auth_key"}),
])
def test_interactive_prompt_asks_and_hides_secrets(tmp_path, ts_reply, stated, enabled, want_secrets):
    replies = iter(["example.com", "estate", "tunnel", "admin@example.com", "", "yes", "api", ts_reply])
    asked_secrets = []

    def secret_fn(q):
        asked_secrets.append(q)
        return "test-token-not-real"

    a = answers.prompt(input_fn=lambda q: next(replies), secret_fn=secret_fn, env={})
    assert a.settings["acme_email"] == "admin@example.com" == a.settings["sso"]["admin_email"]
    assert len(asked_secrets) == len(want_secrets) and all("hidden" in q for q in asked_secrets)
    assert set(a.secrets) == want_secrets
    assert a.tailscale_stated is stated and a.settings["tailscale"]["enabled"] is enabled


# ---- SE-27: the Cloudflare door is the default for a NEW estate, Tailscale is an add-on ----

def _answers_without_tailscale(tmp_path, **over):
    raw = yaml.safe_load(kit.write_answers(tmp_path, **over).read_text())
    raw.pop("tailscale")
    return raw


@pytest.mark.parametrize("profile,extra,want", [
    ("tunnel", {}, False),
    ("direct", {"public_address": {"ipv4": "192.0.2.10", "ipv6": ""}}, False),
    ("tailnet", {}, True),
])
def test_unstated_tailscale_defaults_by_profile_for_a_new_estate(tmp_path, profile, extra, want):
    a = answers.from_mapping(_answers_without_tailscale(tmp_path, profile=profile, **extra), env={})
    assert a.tailscale_stated is False and a.tailscale_intent == []
    assert a.settings["tailscale"]["enabled"] is want is answers.new_estate_tailscale_default(profile)
    assert ("tailscale_auth_key" in answers.required_secrets(a.settings)) is want
    assert answers.tailscale_unstated_problem(a) is None


def test_a_stated_value_always_wins(tmp_path):
    for value in (True, False):
        raw = _answers_without_tailscale(tmp_path)
        raw["tailscale"] = {"enabled": value, "auth_key_file": str(tmp_path / "ts-key")}
        a = answers.from_mapping(raw, env={})
        assert a.tailscale_stated and a.settings["tailscale"]["enabled"] is value
        assert answers.tailscale_unstated_problem(a) is None


@pytest.mark.parametrize("mutate,needle", [
    (lambda r, t: r.update(tailscale={"auth_key_file": str(t / "ts-key")}), "tailscale.auth_key_file"),
    (lambda r, t: r.update(tailscale={"login": "url"}), "tailscale.login: url"),
    (lambda r, t: r.update(tailscale={"login_server": "https://hs.example.com"}), "tailscale.login_server"),
    (lambda r, t: r.update(ssh={"tailnet_only": True}), "ssh.tailnet_only"),
])
def test_tailscale_set_up_but_not_stated_is_named_not_guessed(tmp_path, mutate, needle):
    raw = _answers_without_tailscale(tmp_path)
    mutate(raw, tmp_path)
    a = answers.from_mapping(raw, env={})  # the shape still parses (an old answers file keeps working)
    assert a.tailscale_stated is False and needle in a.tailscale_intent
    problem = answers.tailscale_unstated_problem(a)
    assert problem and needle in problem and "tailscale.enabled is not set" in problem


@pytest.mark.parametrize("login", [None, "authkey"])
def test_the_auth_key_variable_counts_as_setting_tailscale_up(tmp_path, login):
    raw = _answers_without_tailscale(tmp_path)
    if login:
        raw["tailscale"] = {"login": login}
    env = {"SK_ESTATE_TAILSCALE_AUTH_KEY": "tskey-auth-not-real"}
    a = answers.from_mapping(raw, env=env)
    assert "SK_ESTATE_TAILSCALE_AUTH_KEY" in a.tailscale_intent
    problem = answers.tailscale_unstated_problem(a)
    assert problem and "SK_ESTATE_TAILSCALE_AUTH_KEY" in problem and "tskey-auth-not-real" not in problem
    # stated, the variable is just the key; empty, it is no intent
    raw["tailscale"] = {"enabled": True}
    assert answers.tailscale_unstated_problem(answers.from_mapping(raw, env=env)) is None
    raw.pop("tailscale")
    assert answers.from_mapping(raw, env={"SK_ESTATE_TAILSCALE_AUTH_KEY": "  "}).tailscale_intent == []


def test_the_shipped_answers_example_is_the_cloudflare_door_alone():
    raw = yaml.safe_load((STARTER / "answers.yml.example").read_text())
    assert raw["profile"] == "tunnel"
    assert "tailscale" not in raw  # Tailscale is the commented add-on block
    assert (raw.get("ssh") or {}).get("tailnet_only") in (None, False)
    text = (STARTER / "answers.yml.example").read_text()
    assert "# tailscale:" in text and "#   enabled: true" in text


def test_an_estate_file_without_the_key_keeps_its_old_meaning(raw):
    # init always writes tailscale.enabled; a hand-made file without it still reads as before
    for profile, want in (("tunnel", True), ("tailnet", True), ("direct", False)):
        r = copy.deepcopy(raw)
        r["profile"] = profile
        r["tailscale"].pop("enabled", None)
        if profile == "direct":
            r["public_address"]["ipv4"] = "192.0.2.10"
        assert settings.validate(r) == [], profile
        assert settings.normalize(r)["tailscale"]["enabled"] is want, profile


@pytest.mark.parametrize("cidrs,ts,expect_hint", [
    (None, False, True),   # no tailnet and no list: Tailscale is the missing piece
    ([], False, False),    # an explicit empty list is the user's own choice: the framework message stands
    (None, True, False),
])
def test_private_app_hint_names_the_fix_only_when_tailscale_is_the_cause(raw, cidrs, ts, expect_hint):
    s = settings.normalize(raw)
    s["tailscale"]["enabled"] = ts
    s["private_client_cidrs"] = cidrs
    err = "visibility private needs skapp.PRIVATE_CLIENT_CIDRS, which is empty (this estate has no private network)"
    out = settings.private_app_hint(s, err, "private")
    assert out.startswith(err)
    assert ("tailscale.enabled: true" in out) is expect_hint
    assert settings.private_app_hint(s, None, "private") is None
    # the cause is read from the estate and the visibility, never from the framework's wording
    assert settings.private_app_hint(s, "any wording", "private-sso") == (
        "any wording; " + settings.PRIVATE_APP_FIX if expect_hint else "any wording")
    assert settings.private_app_hint(s, "visibility: must be one of x", "secret") == "visibility: must be one of x"
    assert settings.private_app_hint(s, "x", "sso") == "x"


def test_interactive_prompt_needs_a_terminal(monkeypatch):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    with pytest.raises(EstateError) as exc:
        answers.prompt()
    assert exc.value.code == 64


def test_account_id_accepts_32_hex_or_empty_and_non_secret_overrides(raw):
    raw["cloudflare"]["account_id"] = "0123456789abcdef0123456789abcdef"
    raw["overrides"] = {"skdoor": {"REPLICAS": 2}, "skfence": {"SKAPP_ROUTES_ENABLED": False}}
    assert settings.validate(raw) == []
    raw["cloudflare"]["account_id"] = ""
    assert settings.validate(raw) == []


def test_sso_label_defaults_to_sso_and_changes_nothing(raw):
    assert "label" not in raw["sso"]
    s = settings.normalize(raw)
    assert s["sso"]["label"] == "sso"
    assert settings.sso_host(s) == "sso.example.com"
    s["hostnames"] = "cluster"
    assert settings.sso_host(s) == "sso.estate.example.com"
    # the written estate.yml is byte-identical to one from before the setting existed
    assert "label: sso" not in settings.dump(settings.normalize(raw))


def test_sso_label_is_used_in_both_schemes(raw):
    raw["sso"]["label"] = "mylogin"
    assert settings.validate(raw) == []
    s = settings.normalize(raw)
    assert settings.sso_host(s) == "mylogin.example.com" and settings.dashboard_host(s) == "traefik.example.com"
    s["hostnames"] = "cluster"
    assert settings.sso_host(s) == "mylogin.estate.example.com"
    again = yaml.safe_load(settings.dump(settings.normalize(raw)))
    assert again["sso"]["label"] == "mylogin" and settings.validate(again) == []


def test_sso_label_may_not_take_the_dashboard_label_even_when_dashboard_is_default(raw):
    raw["sso"]["label"] = "traefik"
    assert any("sso.label" in x and "dashboard.label" in x for x in settings.validate(raw))
    raw["sso"]["label"] = "mylogin"
    raw["dashboard"]["label"] = "mylogin"
    assert any("sso.label" in x for x in settings.validate(raw))


def test_the_default_label_sso_is_not_reserved_and_the_clash_helper_sees_both_hosts(raw):
    raw["sso"]["label"] = "sso"
    assert settings.validate(raw) == []
    raw["sso"]["label"] = "mylogin"
    s = settings.normalize(raw)
    assert "login host" in settings.framework_host_clash(s, "mylogin")
    assert "dashboard host" in settings.framework_host_clash(s, "traefik")
    assert settings.framework_host_clash(s, "hello") is None


def test_sso_label_of_another_framework_role_is_accepted_for_now(raw):
    """Pins the narrower reserved list (the 7 deployable roles, not framework_role_names()):
    validate() has no framework checkout to read the directory names from."""
    e = copy.deepcopy(raw)
    e["sso"]["label"] = "skmon"
    assert not [x for x in settings.validate(e) if "sso.label" in x]
