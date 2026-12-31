# HomeCenter with OIDC sign-in

Upstream HomeCenter has local accounts and Google sign-in only; other providers are a
stated non-goal of its sign-in design (upstream
`docs/superpowers/specs/2026-12-26-sign-in-security-design.md`). `oidc.patch` adds one more
way in, through any OpenID Connect provider (Authentik here), next to the password form.

- `.github/workflows/homecenter-image.yml` checks out the commit in `source.env`, applies
  the patch, runs its tests, and builds upstream's own Dockerfile. A push to `main` that
  touches this directory publishes `ghcr.io/smilintux/homecenter-oidc:<version>-<patch hash>`.
- With no `OIDC_*` variable set the image behaves like upstream. No database change, so going
  back to the upstream image of the same version is only an image swap.

## Settings (environment, through `skhome.extra_env`)

| Variable | Meaning |
|---|---|
| `OIDC_ISSUER` | Issuer, exactly as the provider publishes it (Authentik: with the trailing slash). Must be `https://` |
| `OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET` | A confidential client. Redirect URI: `https://<host>/api/auth/callback/sso` |
| `OIDC_NAME` | Text on the button: "Sign in with ..." |
| `OIDC_AUTO_REDIRECT` | `1`: a bare `/login` goes straight to the provider |

People are matched to an **existing** HomeCenter account by email address, and only when the
provider says `email_verified: true`. Nobody is created. Authentik sends `false` by default:
give the provider its own `email` scope mapping, and only do that when users cannot change
their own address there. `/login?message=local` always shows the password form.

HomeCenter's own two-factor step is skipped for these sign-ins, as it is for Google: require
MFA at the provider.

## Updating

Set the new version and commit in `source.env`, then rebase:

```bash
git clone https://github.com/yatzin/home-center && cd home-center
git switch -c oidc <new tag> && git apply --3way <this dir>/oidc.patch
npm ci && npx tsc --noEmit && npx vitest run lib/oidc lib/google
git add -A && git diff --cached > <this dir>/oidc.patch
```

## License

HomeCenter has been under the **PolyForm Noncommercial License 1.0.0** since 3.0.0 (2.4.0 was
the last MIT release). `oidc.patch` and the image are changes to it, so they are under those
terms, not this repository's: noncommercial use only. The image carries the license at
`/app/LICENSE`.
