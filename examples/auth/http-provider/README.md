# Example: calling an HTTP session-verify auth API

> **Status: example. Not the core contract.** The core ships no login protocol and no UniSSO
> code. The built-in `http` authenticator calls your own session-verify API; this page shows
> the shape for a UniSSO deployment. Every host and credential below is a placeholder.

## How it works

The browser holds the central SSO's session cookie (for example `unisso_sid`). Skein sends
that value to the deployment's verify endpoint on every request that is not cached and
turns the response into a `Principal`. No user, password or session is stored in Skein.

```ini
SKEIN_AUTH_PROVIDER=http
SKEIN_AUTH_SESSION_COOKIE=unisso_sid
SKEIN_AUTH_VERIFY_URL=https://sso.example.com/api/oauth/session/verify
SKEIN_AUTH_REVOKE_URL=https://sso.example.com/api/oauth/session/revoke
SKEIN_AUTH_VERIFY_FORMAT=form
SKEIN_AUTH_CLIENT_ID=<client id>
SKEIN_AUTH_CLIENT_SECRET=<client secret>
SKEIN_AUTH_LOGIN_URL=https://sso.example.com/login
SKEIN_AUTH_LOGOUT_URL=https://sso.example.com/logout
SKEIN_AUTH_REQUIRE_INTERNAL=1
SKEIN_AUTH_DEFAULT_ROLE=member
```

The control plane sends:

```
POST /api/oauth/session/verify
Content-Type: application/x-www-form-urlencoded

session=<cookie value>&client_id=…&client_secret=…
```

## Accepted responses

A `200` response may be the user object directly or `{"user": {…}}`:

```json
{
  "user": {
    "sub": "u-123",
    "name": "Ada",
    "email": "ada@example.com",
    "internal": true,
    "is_admin": true
  }
}
```

Role mapping:

- `role` (`owner` / `admin` / `member`) wins when present.
- Otherwise `is_super_admin` → `owner`, `is_admin` → `admin`.
- Otherwise `groups` are checked against `SKEIN_AUTH_OWNER_GROUPS` and
  `SKEIN_AUTH_ADMIN_GROUPS`.
- Otherwise `SKEIN_AUTH_DEFAULT_ROLE` applies; set it empty to deny.
- `SKEIN_AUTH_REQUIRE_INTERNAL=1` rejects `internal: false`.

`401` / `403` / `404` mean “not signed in”; `429` / `5xx` / timeout means “auth service
unavailable” and Skein answers `503` instead of logging the person out.

## Signing out

`POST /api/session/logout` posts the session to `SKEIN_AUTH_REVOKE_URL`, clears the cookie as
a best effort, and the console navigates to `SKEIN_AUTH_LOGOUT_URL`. The central SSO's logout
page is authoritative: it owns the parent-domain cookie.

## If your system is not HTTP-session-shaped

Use `SKEIN_AUTH_PROVIDER=headers` behind an authenticating reverse proxy, or write a
`module:<module>:<factory>` plugin. The plugin contract is in
[`docs/authentication.md`](../../../docs/authentication.md).
