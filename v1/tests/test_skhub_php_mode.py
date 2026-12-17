import pathlib
import subprocess

import jinja2
import yaml

REPO = pathlib.Path(__file__).resolve().parents[2]
COMPOSE = REPO / "v1/ansible/optional/skhub/src/config/skhub/skhub.yml.j2"
BASE = {"CLUSTERNAME": "cluster1", "DOMAIN": "example.com"}


def render(source, **over):
    env = jinja2.Environment(undefined=jinja2.ChainableUndefined, trim_blocks=True,
                             keep_trailing_newline=True)
    return env.from_string(source).render(app="skhub", env="prod",
        skhub=dict(BASE, **over), fence_service_name="skfenceha")


def test_apache_mode_is_byte_identical_to_pre_feature_template():
    old = subprocess.check_output(["git", "show", "HEAD:v1/ansible/optional/skhub/src/config/skhub/skhub.yml.j2"], cwd=REPO, text=True)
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
