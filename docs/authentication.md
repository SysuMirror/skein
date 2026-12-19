# Authentication

Skein has **no built-in human login**. There is no token login, no local password account
and no login form in the console. An external authenticator resolves each request to a
`Principal`; Skein only decides what that person may do with the permission matrix in
`skein/access.py`. This lets every deployment connect its own SSO, gateway or auth service.

The master token (`SKEIN_TOKEN`) is a **machine** credential for `/internal/*`. It is not
accepted as a human sign-in.

Deployments install with `SKEIN_REQUIRE_AUTH=1`. In that mode an empty
`SKEIN_AUTH_PROVIDER` (or the explicit value `none`) stops the control plane at startup
instead of leaving the console half-open. A closed development install must opt out
explicitly with `SKEIN_REQUIRE_AUTH=0`; `SKEIN_AUTH_PROVIDER=none` documents that choice.

## The request pipeline

`AuthMiddleware` (`skein/auth_middleware.py`) runs before the routes:

1. Public paths pass through: `/health`, `/metrics`, `/api/session` (which resolves the
   optional session itself), `/console`, `/docs`, `/openapi.json` and `/`.
2. A valid `X-Skein-Token` becomes the machine principal.
3. Otherwise the configured authenticator resolves the request. No identity means `401`; an
   unreachable auth service means `503`.
4. The resolved principal is put in `request.state.principal`; every route declares its
   permission with `require(...)`.

The console is static and loads without a session; `/api/session` returns the provider,
`login_url`, `logout_url` and, when signed in, the user and permissions. The landing page
links to the deployment's login URL.

## Providers

Set exactly one `SKEIN_AUTH_PROVIDER`:

| Value | What it does |
| --- | --- |
| `http` | Posts the browser's session cookie value to an external verify endpoint (SSO-style). |
| `headers` | Trusts identity headers injected by an authenticating reverse proxy (oauth2-proxy, Authelia, Cloudflare Access, an internal gateway). |
| `module:<module>:<factory>` | Imports your Python factory and uses the object it returns. |
| `none` | Explicitly no human login; allowed only when `SKEIN_REQUIRE_AUTH=0`. |
| empty | No human login. The console and `/internal/*` remain closed; the master token still works. Rejected when `SKEIN_REQUIRE_AUTH=1`. |

### `http`: call your existing auth API

The deployment's auth system owns a session cookie and exposes a verify/revoke API:

```http
POST {SKEIN_AUTH_VERIFY_URL}
{"session": "<cookie value>", "client_id": "…", "client_secret": "…"}
```

`SKEIN_AUTH_VERIFY_FORMAT=form` sends the same fields form-encoded. A `200` returns the user
object directly or under `{"user": …}`; `401/403/404` mean not signed in; `429/5xx/network`
mean the service is unavailable. Successful identities are cached for
`SKEIN_AUTH_CACHE_TTL` seconds. `SKEIN_AUTH_REVOKE_URL` is called on logout, and the cookie
named by `SKEIN_AUTH_SESSION_COOKIE` is cleared.

### `headers`: trust a reverse proxy

The proxy strips any client-supplied identity headers and injects the ones named by
`SKEIN_AUTH_HEADER_*` (`X-Forwarded-User` enables the provider). Set
`SKEIN_AUTH_PROXY_SECRET` so the control plane also requires `X-Skein-Auth-Secret`; expose
the port only through that proxy.

### `module:` plugin

```python
class MyAuth:
    name = "my-sso"
    login_url = "/login"          # optional
    logout_url = "/logout"        # optional
    session_cookie = "sid"        # optional

    async def authenticate(self, request):  # request.headers / request.cookies
        return Principal(sub="u1", name="…", role="member")  # or None

    async def logout(self, request) -> str: ...  # optional
    async def aclose(self) -> None: ...          # optional
```

`SKEIN_AUTH_PROVIDER=module:my_module:build` calls `build(config)`; it returns this object.
`SKEIN_AUTH_SETTINGS` is passed to the plugin as `config.auth_settings`.

## Roles and permissions

The external identity system supplies claims; `auth_providers/claims.py` maps them to one
of `owner` (> `admin` > `member`) using `SKEIN_AUTH_ROLE_FIELD` (`role`, plus
`is_admin`/`super_admin` flags) or `SKEIN_AUTH_GROUPS_FIELD` matched against
`SKEIN_AUTH_OWNER_GROUPS` / `SKEIN_AUTH_ADMIN_GROUPS`; users without a match get
`SKEIN_AUTH_DEFAULT_ROLE` (empty denies them). `SKEIN_AUTH_REQUIRE_INTERNAL=1` additionally
requires the `internal` flag.

`skein/access.py` is the only place roles are interpreted:

| Permission | Member | Admin / Owner | Master token |
| --- | --- | --- | --- |
| `read` | ✓ | ✓ | ✓ |
| `work.file` | ✓ | ✓ | ✓ |
| `work.operate` | | ✓ | ✓ |
| `memory.manage` | | ✓ | ✓ |
| `work.review` | | ✓ | never (signed-in only) |
| `agent.chat` | | ✓ | never (signed-in only) |

The machine token can never perform the `HUMAN_ONLY` actions (`work.review`,
`agent.chat`): humans and machines are distinct.
