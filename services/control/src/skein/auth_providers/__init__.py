"""Build the configured external authenticator.

No built-in login is the default: with ``SKEIN_AUTH_PROVIDER`` empty the console and the
internal API stay closed, while machine credentials (master token, node token, connectors)
keep working. Three ways to bring your own identity system:

- ``http``     call an external session-verify API (UniSSO-style);
- ``headers``  trust identity headers injected by an authenticating reverse proxy;
- ``module:<module>:<factory>`` load a Python plugin. The factory receives the Config and
  returns an object implementing :class:`skein.auth.Authenticator`.

A plugin may also expose ``login_url`` / ``logout_url`` / ``session_cookie`` attributes and
an ``async logout(request)`` / ``async aclose()`` method.
"""

from __future__ import annotations

import importlib
from typing import Any

from skein.auth import Authenticator
from skein.auth_providers.headers import HeaderAuthenticator
from skein.auth_providers.http import HTTPAuthenticator

PROVIDERS = ("http", "headers")


def _plugin(spec: str, config: Any) -> Authenticator:
    module_name, sep, factory_name = spec.rpartition(":")
    if not sep or not module_name or not factory_name:
        raise ValueError(
            "SKEIN_AUTH_PROVIDER plugin form is module:<module>:<factory>"
        )
    try:
        module = importlib.import_module(module_name)
        factory = getattr(module, factory_name)
    except ImportError as exc:
        raise ValueError(f"cannot import auth plugin {module_name!r}: {exc}") from exc
    except AttributeError as exc:
        raise ValueError(
            f"auth plugin {module_name!r} has no factory {factory_name!r}"
        ) from exc
    authenticator = factory(config)
    if not hasattr(authenticator, "authenticate") or not getattr(
        authenticator, "name", ""
    ):
        raise ValueError(
            f"auth plugin {module_name}:{factory_name} did not return an Authenticator"
        )
    return authenticator


def build(config: Any) -> Authenticator | None:
    provider = (getattr(config, "auth_provider", "") or "").strip()
    if not provider or provider.lower() == "none":
        return None
    if provider == "http":
        return HTTPAuthenticator(config)
    if provider == "headers":
        return HeaderAuthenticator(config)
    if provider.startswith("module:"):
        return _plugin(provider[len("module:") :], config)
    raise ValueError(f"unknown SKEIN_AUTH_PROVIDER {provider!r}")


__all__ = ["PROVIDERS", "build"]
