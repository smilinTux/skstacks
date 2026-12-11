"""Authentik API response shapes per release, for the provisioner tests.

See fixtures/authentik_api/README.md for where each shape comes from."""
import json
from pathlib import Path

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "authentik_api"

# An old release this repo still runs on, the last release before the API
# change, and the release that changed /admin/version/.
VERSION_TAGS = ("2024.4.4", "2026.8.7", "2026.11.0", "2026.11.0-no-update-check")


def admin_version(tag):
    """The GET /admin/version/ body of one release."""
    return json.loads((FIXTURES / f"admin-version.{tag}.json").read_text())
