import pathlib
import subprocess

import jinja2
import yaml

REPO = pathlib.Path(__file__).resolve().parents[2]
COMPOSE = REPO / "v1/ansible/optional/skhub/src/config/skhub/skhub.yml.j2"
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
