# Authentik API response shapes

Response bodies the Authentik API automation in this repo reads, one per
Authentik release it has to work with. Tests load them through
`v1/tests/authentik_api_fixtures.py`.

They are not captured from a running server. Each one is written from the
upstream serializer and the OpenAPI schema (`schema.yml`) at that release's
tag in goauthentik/authentik, so the keys, types and nesting match what the
release returns; the values (versions, URLs) are illustrative.

| File | Release | Source |
|------|---------|--------|
| `admin-version.2024.4.4.json` | 2024.4.4 | `authentik/admin/api/version.py`, `Version` in `schema.yml` |
| `admin-version.2026.8.7.json` | 2026.8.7 | same; adds `outpost_outdated` |
| `admin-version.2026.11.0.json` | 2026.11.0 | same; `version_latest` is an `UpdateVersionInfo` object, `version_latest_valid` is gone |
| `admin-version.2026.11.0-no-update-check.json` | 2026.11.0 | the answer before the first update check: `UpdateVersionInfo.get_invalid()` (`version` 0.0.0, `valid` false) |

The applications list has no file of its own: its items did not change in
2026.11 (the `Application` schema is the same in 2026.8.7 and 2026.11.0),
only which items the list returns. `test_sksso_check_access.py` models both
behaviours.
