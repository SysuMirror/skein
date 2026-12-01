# Example: UniSSO provider

> **Status: example. Not the core contract.** The core login contract is
> `IdentityProvider`; a generic OIDC provider is roadmap. This in-tree provider is kept for
> compatibility with existing deployments. It is **not OIDC**.

## Protocol

Three plain POST endpoints on the provider's base URL:

- `POST /api/oauth/password/verify` (JSON): credentials → user + `sso_session` + cookie
  parameters.
- `POST /api/oauth/session/verify` (form: `session`, `client_id`, `client_secret`): session →
  user.
- `POST /api/oauth/session/revoke` (form, same fields): logout.

The session cookie value is not self-verifying; the provider must be asked. `401`/`403` mean
"not signed in / session invalid"; `429`/`5xx`/timeout mean "provider temporarily
unavailable" — keep those two apart.

The default cookie name is `unisso_sid`; the legacy name `sse_sso` is also accepted. A
deployment can override the cookie name and domain with `SKEIN_SSO_COOKIE_NAME` and
`SKEIN_COOKIE_DOMAIN`.

## Configuration

```ini
SKEIN_SSO_PROVIDER=unisso
SKEIN_SSO_BASE=https://sso.example.com
SKEIN_SSO_CLIENT_ID=…
SKEIN_SSO_CLIENT_SECRET=…
# SKEIN_SSO_COOKIE_NAME=
# SKEIN_COOKIE_DOMAIN=host
# SKEIN_SSO_REQUIRE_INTERNAL=1
```

Setting the client id and secret enables the provider. `SKEIN_SSO_REQUIRE_INTERNAL=1`
requires the provider's "internal member" flag; set it to `0` for a deployment that also
serves the public. The default `1` is a compatibility leftover.

## Why this is an example

- It is a proprietary password-verify + shared-cookie protocol, not OIDC.
- It carries legacy cookie names and parent-domain heuristics.
- The core only needs `IdentityProvider`: `login`, `verify`, `revoke`, `name`,
  `cookie_names`. A generic OIDC provider can implement the same interface without any of
  this provider's details.

Do not copy these endpoint names or cookie names into the core. If you are starting fresh,
use token mode or local accounts; add a generic OIDC provider when it lands.
