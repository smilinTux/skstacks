"""notify_push reaches Nextcloud by its stack-qualified service name.

notify_push sits on cloud-public as well, and there a bare "nextcloud" (or
"web" in FPM mode) also resolves to another stack's service of that name.
Docker then answers with both addresses and the push server talks to the
wrong Nextcloud: its self-test fails with a 404 and clients get no pushes.
"""
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "ansible/optional/skhub/src/config/skhub"


def test_compose_url_is_stack_qualified():
    text = (SRC / "skhub.yml.j2").read_text()
    assert "NEXTCLOUD_URL=http://skhub-{{ env }}_{{ 'web' if _php_mode == 'fpm' else 'nextcloud' }}" in text
    assert "NEXTCLOUD_URL=http://{{ 'web'" not in text


def test_env_file_never_uses_a_bare_service_name():
    text = (SRC / "notify_push.env.j2").read_text()
    assert "NEXTCLOUD_URL=http://{{ app }}-{{ env }}_nextcloud" in text
    assert "=nextcloud\n" not in text and "http://nextcloud\n" not in text
