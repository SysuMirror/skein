# Authentication

Skein has **no built-in human login**. There is no token login, no local password account and
no login form in the console. An external authenticator resolves each request to a
`Principal`; Skein only decides what that person may do with the permission matrix in
`skein/access.py`. This lets every deployment connect its own SSO, gateway or auth service.

The master token (`SKEIN_TOKEN`) is a **machine** credential for `/internal/*` and the CLI.
It is not accepted as a human sign-in.

Deployments install with `SKEIN_REQUIRE_AUTH=1`. In that mode an empty
`SKEIN_AUTH_PROVIDER` (or the explicit value `none`) stops the control plane at startup
instead of leaving the console half-open. A closed development install must opt out
explicitly with `SKEIN_REQUIRE_AUTH=0`; `SKEIN_AUTH_PROVIDER=none` documents that choice.

## The request pipeline

`AuthMiddleware` (`skein/auth_middleware.py`) runs before the routes:

1. Public paths pass through: `/health`, `/metrics`, `/api/v1/*` (connector keys),
   `/api/agent/channel` (node registration), `/internal/worker/turn` (node token), and the
   static `/console` bundle.
2. A valid `X-Skein-Token` becomes the machine principal.
3. Otherwise the configured authenticator resolves the request. No identity means `401`;
   an unreachable auth service means `503`.
4. The resolved principal is put in `request.state.principal`; every route declares its
   permission with `require(...)`.

The console is static and loads without a session; `/api/session` returns the provider,
`login_url`, `logout_url` and, when signed in, the user and permissions. The landing page
links to the deployment's login URL.

## Providers

Set exactly one `SKEIN_AUTH_PROVIDER`:

| Value | What it does |
| --- | --- |
| `http` | Posts the browser's session cookie value to an external verify endpoint. This is the UniSSO-style integration. |
| `headers` | Trusts identity headers injected by an authenticating reverse proxy (oauth2-proxy, Authelia, Cloudflare Access, an internal gateway). |
| `module:<module>:<factory>` | Imports your Python factory and uses the object it returns. |
| `none` | Explicitly no human login; allowed only when `SKEIN_REQUIRE_AUTH=0`. |
| empty | No human login. The console and `/internal/*` remain closed; machines still work. Rejected when `SKEIN_REQUIRE_AUTH=1`. |

### `http`: call your existing auth API

This is for a deployment whose auth system already owns a session cookie and exposes a
verify/revoke API. The contract is small:

```http
POST /session/verify
Content-Type: application/json

{"session":"<cookie value>","client_id":"…","client_secret":"…"}
```

- `200` → the user object, either directly or under `{"user": …}`.
- `401` / `403` / `404` → no valid session.
- `429` / `5xx` / timeout → auth service unavailable (Skein answers `503`, not a logout).

The user object needs a subject and can carry a direct role, admin flags, or groups:

```json
{
  "sub": "u-123",
  "name": "Ada",
  "email": "ada@example.com",
  "role": "owner",
  "groups": ["staff", "ops"]
}
```

UniSSO's `session/verify` response works as-is: `{"user": {"sub": "...", "internal": true,
"is_admin": true}}`. Set `SKEIN_AUTH_VERIFY_FORMAT=form` if the endpoint expects form fields
instead of JSON; `session`, `client_id` and `client_secret` are sent in both formats.

A UniSSO-shaped configuration:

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

Use `https://` for the verify and revoke URLs outside local development: the client secret
travels in that request. Successful identities are cached for `SKEIN_AUTH_CACHE_TTL` seconds;
revoking the browser session upstream takes effect at the next cache miss.

See [examples/auth/legacy-provider/README.md](../examples/auth/legacy-provider/README.md)
for the complete recipe and the security notes.

### `headers`: terminate authentication at the proxy

```ini
SKEIN_AUTH_PROVIDER=headers
SKEIN_AUTH_HEADER_USER=X-Forwarded-User
SKEIN_AUTH_HEADER_EMAIL=X-Forwarded-Email
SKEIN_AUTH_HEADER_GROUPS=X-Forwarded-Groups
SKEIN_AUTH_HEADER_ROLE=X-Forwarded-Role
SKEIN_AUTH_OWNER_GROUPS=owners
SKEIN_AUTH_ADMIN_GROUPS=admins
SKEIN_AUTH_PROXY_SECRET=<shared secret>
```

Only enable this when the ingress strips client-supplied versions of those headers and is
the only way to reach the control plane. The optional shared secret must arrive as
`X-Skein-Auth-Secret`; without it, anyone who can reach the port could impersonate a user.

### `module:<module>:<factory>`: connect an arbitrary system

Install a Python package next to the control plane and point at its factory:

```ini
SKEIN_AUTH_PROVIDER=module:my_company_auth:build
SKEIN_AUTH_SETTINGS={"tenant":"acme"}
```

The factory receives the `Config` and returns an object with `name` and
`async authenticate(request) -> Principal | None`. It may also expose `login_url`,
`logout_url`, `session_cookie`, `async logout(request)` and `async aclose()`. Raise
`skein.auth.AuthRejected(code, status)` to deny and `AuthUnavailable` when the upstream is
down. `skein.auth.Principal` carries `sub`, `name`, `email`, `groups`, `role` and `kind`.

## Roles

Roles are always external:

- `role` (configurable field, default `role`) may be `owner`, `admin` or `member`.
- Otherwise `super_admin` / `is_super_admin` maps to `owner`, and `admin` / `is_admin` to
  `admin`; `roles` lists and groups are checked too.
- Groups map through `SKEIN_AUTH_OWNER_GROUPS` and `SKEIN_AUTH_ADMIN_GROUPS`.
- `SKEIN_AUTH_DEFAULT_ROLE` (default `member`) catches everything else; set it empty to
  deny authenticated users who do not match.
- `SKEIN_AUTH_REQUIRE_INTERNAL=1` rejects identities whose response says `internal: false`.

There is no user table and no role override inside Skein. Changing someone's groups in the
identity system changes their access on the next request. The permission matrix itself does
not change: a member can read and file a manual ticket; an admin can dispatch, review, use
the Router and manage connectors.

## Console sign-in and sign-out

The console has no login form. When `/api/session` returns no user, the landing page shows a
button to `SKEIN_AUTH_LOGIN_URL`. After the external login sets its cookie, reloading the
console resolves the session.

`POST /api/session/logout` calls the provider's revoke endpoint when configured, clears the
configured session cookie as a best effort, and returns `logout_url`; the console navigates
there. Some providers own a parent-domain cookie that Skein cannot clear; the upstream
logout page is the authoritative sign-out.

## Failure codes

| Code | HTTP | Meaning |
| --- | --- | --- |
| `sign_in_required` | 401 | No identity on a protected route |
| `auth_not_configured` | 503 | `SKEIN_AUTH_PROVIDER` is empty |
| `auth_unavailable` | 503 | The external auth service failed or timed out |
| `not_internal` | 403 | `SKEIN_AUTH_REQUIRE_INTERNAL=1` and the identity is external |
| `not_authorized` | 403 | The identity did not map to a Skein role |
| `invalid_token` | 401 | `X-Skein-Token` is present but wrong (machine path) |
| `connector_key_not_allowed` | 403 | A connector key was used on an internal route |

## What was removed

The previous token login, local email/password accounts, user-management CLI/API, password
hashing and Skein-issued login sessions are gone. A v1 database is rejected; start with a
fresh data directory. The only management CLI left is `skein connector`.
