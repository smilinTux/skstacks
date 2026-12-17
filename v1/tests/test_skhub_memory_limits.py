"""skhub memory limits are configurable without changing the default render."""

import pathlib

import jinja2
import yaml


SKHUB = pathlib.Path(__file__).resolve().parents[1] / "ansible/optional/skhub"
COMPOSE = SKHUB / "src/config/skhub/skhub.yml.j2"
README = SKHUB / "README.md"
BASE = {"CLUSTERNAME": "cluster1", "DOMAIN": "example.com"}


def _render(**overrides):
    env = jinja2.Environment(undefined=jinja2.ChainableUndefined, trim_blocks=True,
                             keep_trailing_newline=True)
    return env.from_string(COMPOSE.read_text()).render(
        app="skhub", env="prod", skhub=dict(BASE, **overrides),
        fence_service_name="skfenceha",
    )


def _resources(rendered, service):
    compose = yaml.safe_load(rendered)
    return compose["services"][service]["deploy"]["resources"]


def test_default_render_is_byte_identical_to_explicit_defaults():
    default = _render()
    explicit_defaults = _render(
        NEXTCLOUD_MEMORY_LIMIT="2G", NEXTCLOUD_MEMORY_RESERVATION="512M",
        CRON_MEMORY_LIMIT="1G", CRON_MEMORY_RESERVATION="256M",
    )
    assert default == explicit_defaults
    assert _resources(default, "nextcloud") == {
        "reservations": {"memory": "512M"}, "limits": {"memory": "2G"},
    }
    assert _resources(default, "cron") == {
        "reservations": {"memory": "256M"}, "limits": {"memory": "1G"},
    }


def test_memory_overrides_reach_nextcloud_and_cron_only():
    rendered = _render(
        NEXTCLOUD_MEMORY_LIMIT="6G", NEXTCLOUD_MEMORY_RESERVATION="3G",
        CRON_MEMORY_LIMIT="2G", CRON_MEMORY_RESERVATION="768M",
    )
    assert _resources(rendered, "nextcloud") == {
        "reservations": {"memory": "3G"}, "limits": {"memory": "6G"},
    }
    assert _resources(rendered, "cron") == {
        "reservations": {"memory": "768M"}, "limits": {"memory": "2G"},
    }
    assert _resources(rendered, "db")["limits"]["memory"] == "2G"


def test_readme_explains_prefork_memory_sizing():
    text = README.read_text()
    assert "30 to 100 MB" in text
    assert "MaxRequestWorkers * per-worker RSS" in text
    assert "memory.events" in text
    assert "exit 137" in text
    assert "`NEXTCLOUD_MEMORY_LIMIT`" in text
