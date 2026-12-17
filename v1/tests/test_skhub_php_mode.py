import pathlib
import subprocess
import importlib.util

import jinja2
import yaml

REPO = pathlib.Path(__file__).resolve().parents[2]
COMPOSE = REPO / "v1/ansible/optional/skhub/src/config/skhub/skhub.yml.j2"
DRIFT = REPO / "v1/ansible/optional/skhub/files/skhub_mount_drift.py"
BASE = {"CLUSTERNAME": "cluster1", "DOMAIN": "example.com"}
FPM_DEFAULT = "nextcloud:35.0.2-fpm@sha256:a04e3bb8df30769a5edbb01434893d3873a11e6e42a53b984c06e27944a014c2"
NGINX_DEFAULT = "nginx:1.29.3-alpine@sha256:5616878291a2eed594aee8db4dade5878cf7edcb475e59193904b198d9b830de"


def render(source, **over):
    env = jinja2.Environment(undefined=jinja2.ChainableUndefined, trim_blocks=True,
                             keep_trailing_newline=True)
    return env.from_string(source).render(app="skhub", env="prod",
        skhub=dict(BASE, **over), fence_service_name="skfenceha")


def test_apache_mode_is_byte_identical_to_pre_feature_template():
    old = subprocess.check_output(["git", "show", "38b11871:v1/ansible/optional/skhub/src/config/skhub/skhub.yml.j2"], cwd=REPO, text=True)
    assert render(COMPOSE.read_text()) == render(old)


def test_fpm_uses_fpm_image_and_routes_from_web_service():
    doc = yaml.safe_load(render(COMPOSE.read_text(), PHP_MODE="fpm",
        NEXTCLOUD_FPM_IMAGE="nextcloud:35.0.2-fpm@sha256:" + "a" * 64))
    assert doc["services"]["nextcloud"]["image"].endswith("a" * 64)
    assert doc["services"]["cron"]["image"].endswith("a" * 64)
    assert doc["services"]["web"]["deploy"]["labels"]
    assert not doc["services"]["nextcloud"]["deploy"].get("labels")
    assert any("zz-skhub-pool.conf" in m and m.endswith(":ro")
               for m in doc["services"]["nextcloud"]["volumes"])
    assert any("nginx.conf" in m and m.endswith(":ro")
               for m in doc["services"]["web"]["volumes"])


def test_fpm_web_has_the_complete_apache_traefik_label_set():
    apache = yaml.safe_load(render(COMPOSE.read_text()))["services"]["nextcloud"]["deploy"]["labels"]
    fpm = yaml.safe_load(render(COMPOSE.read_text(), PHP_MODE="fpm"))["services"]["web"]["deploy"]["labels"]
    assert set(fpm) == set(apache)


def test_fpm_images_are_version_matched_and_digest_pinned():
    services = yaml.safe_load(render(COMPOSE.read_text(), PHP_MODE="fpm"))["services"]
    assert services["nextcloud"]["image"] == FPM_DEFAULT
    assert services["cron"]["image"] == FPM_DEFAULT
    assert services["notify_push"]["image"] == FPM_DEFAULT
    assert services["web"]["image"] == NGINX_DEFAULT


def test_apache_mpm_override_is_absent_by_default_and_opt_in():
    default = yaml.safe_load(render(COMPOSE.read_text()))["services"]["nextcloud"]["volumes"]
    tuned = yaml.safe_load(render(COMPOSE.read_text(), APACHE_MPM_MAX_REQUEST_WORKERS=120))["services"]["nextcloud"]["volumes"]
    assert not any("apache-mpm.conf" in mount for mount in default)
    assert any("apache-mpm.conf:/etc/apache2/conf-enabled/zz-skhub-mpm.conf:ro" in mount for mount in tuned)


def test_fpm_memory_and_internal_http_consumers_follow_the_frontend():
    services = yaml.safe_load(render(COMPOSE.read_text(), PHP_MODE="fpm"))["services"]
    assert services["nextcloud"]["deploy"]["resources"]["limits"]["memory"] == "2048M"
    assert services["nextcloud"]["healthcheck"]["test"] == ["CMD-SHELL", "php-fpm -t"]
    assert services["web"]["healthcheck"]["start_period"] == "1800s"
    assert "NEXTCLOUD_URL=http://web" in services["notify_push"]["environment"]
    for name in ("nextcloud", "cron", "webhook-worker", "notify_push"):
        assert services[name]["image"] == FPM_DEFAULT


def test_fpm_pool_defaults_derive_children_from_memory():
    env = jinja2.Environment(undefined=jinja2.ChainableUndefined, trim_blocks=True,
                             keep_trailing_newline=True)
    pool = (COMPOSE.parent / "skhub-pool.conf.j2").read_text()
    rendered = env.from_string(pool).render(skhub={"FPM_MEMORY_LIMIT_MB": 2048,
        "FPM_WORKER_MEMORY_MB": 160})
    assert "pm.max_children = 9" in rendered
    assert "pm.start_servers = 2" in rendered
    assert "clear_env = no" in rendered


def test_mode_switch_ignores_only_framework_mode_config_mounts():
    spec = importlib.util.spec_from_file_location("skhub_mount_drift", DRIFT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    rendered = {"services": {"nextcloud": {"volumes": []}}}
    live = {"skhub-prod_nextcloud": [
        {"Type": "bind", "Target": "/usr/local/etc/php-fpm.d/zz-skhub-pool.conf", "Source": "/x"},
        {"Type": "bind", "Target": "/etc/apache2/conf-enabled/zz-skhub-mpm.conf", "Source": "/y"},
        {"Type": "bind", "Target": "/mnt/custom", "Source": "/z"},
    ]}
    assert module.drops(rendered, live, "skhub-prod") == [
        ("skhub-prod_nextcloud", "/mnt/custom", "/z")]


def test_opcache_template_preserves_defaults_and_exposes_optional_knobs():
    source = (COMPOSE.parent / "php-opcache.ini.j2").read_text()
    env = jinja2.Environment(undefined=jinja2.ChainableUndefined, trim_blocks=True,
                             keep_trailing_newline=True)
    template = env.from_string(source)
    defaults = template.render(skhub={})
    assert "opcache.interned_strings_buffer=64" in defaults
    assert "opcache.revalidate_freq=2" in defaults
    assert "apc.shm_size=32M" in defaults
    tuned = template.render(skhub={"PHP_OPCACHE_INTERNED_STRINGS_BUFFER": 96,
        "PHP_OPCACHE_REVALIDATE_FREQ": 10, "PHP_APCU_SHM_SIZE": "64M"})
    assert "opcache.interned_strings_buffer=96" in tuned
    assert "opcache.revalidate_freq=10" in tuned
    assert "apc.shm_size=64M" in tuned


def test_deploy_playbooks_render_mode_configs_only_when_selected():
    for env_name in ("dev", "staging", "prod"):
        playbook = REPO / f"v1/ansible/optional/skhub/deploy_skhub-{env_name}.yml"
        tasks = [task for play in yaml.safe_load(playbook.read_text())
                 if isinstance(play, dict) for block in play.get("tasks", [])
                 for task in ([block] if isinstance(block, dict) else [])]
        by_name = {task.get("name"): task for task in tasks}
        assert "fpm" in by_name["Template PHP-FPM pool override"]["when"]
        assert "fpm" in by_name["Template PHP-FPM nginx configuration"]["when"]
        assert "apache" in " ".join(by_name["Template Apache prefork MPM override when configured"]["when"])
