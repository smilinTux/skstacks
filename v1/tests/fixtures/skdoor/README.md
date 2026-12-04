# skdoor fixtures

Hand-written (not yet recorded) Cloudflare API v4 answers in the shape the API returns them
(envelope `success`, `errors`, `messages`, `result`). Every id is a made-up hex
string, every token is `test-token-not-real` or a base64 of fake values, and
every name is under `example.com`. `test_skdoor_cf_api.py` serves them from a
loopback fake (`http_test_server.py`); nothing here ever reached Cloudflare.

- `zones.json`: `GET /zones?name=example.com`, one active zone and its account.
- `token_verify.json`: `GET /user/tokens/verify` for an active token.
- `tunnel.json`: one remotely managed tunnel object (`GET`/`POST .../cfd_tunnel`).
- `tunnel_token.json`: `GET .../cfd_tunnel/{id}/token` (result is a string).
- `configurations.json`: `GET .../cfd_tunnel/{id}/configurations`.
- `dns_record.json`: one DNS record object.
- `error_auth.json`: a 403 for a token without the permission.
- `error_not_found.json`: a 404 for a DNS record id that does not exist.

These get replaced by answers recorded against a lab zone (ids and tokens
scrubbed) once the kit's lab pass has Cloudflare credentials.
