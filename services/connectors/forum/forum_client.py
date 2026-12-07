"""Forum HTTP client for the example connector.

The example forum is fictional. ``ExampleForumClient`` talks to
``FORUM_API_BASE`` with the standard library only:

- ``GET  {base}/posts?since=<id>&limit=50`` → ``{"posts": [post, ...]}``
- ``POST {base}/threads/{thread_id}/replies`` with ``{"text": "..."}``
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any, Protocol

_UA = "skein-forum-connector"
UrlOpen = Callable[..., Any]


class ForumClient(Protocol):
    """The two calls the poller and the callback handler need."""

    def new_posts(self, since: str | None) -> list[dict[str, Any]]: ...

    def post_reply(self, thread_id: str, text: str) -> None: ...


class ForumClientError(Exception):
    """The example forum API rejected a call or could not be reached."""

    def __init__(self, status: int) -> None:
        self.status = status
        super().__init__(f"forum request failed ({status})")


class ExampleForumClient:
    """``urllib`` implementation of :class:`ForumClient`.

    Pass ``urlopen`` in tests. It is called as ``urlopen(request, timeout=...)``
    and should match :func:`urllib.request.urlopen`. The default opener ignores
    proxy environment variables so a local base URL is not redirected.
    """

    def __init__(
        self,
        base_url: str,
        *,
        urlopen: UrlOpen | None = None,
        timeout: float = 10.0,
    ) -> None:
        base = base_url.strip().rstrip("/")
        if not base.startswith(("http://", "https://")):
            raise ValueError("FORUM_API_BASE must be an http(s) URL")
        self._base = base
        self._timeout = timeout
        self._urlopen = urlopen if urlopen is not None else _opener()

    def new_posts(self, since: str | None) -> list[dict[str, Any]]:
        query: dict[str, str] = {"limit": "50"}
        if since:
            query["since"] = since
        url = f"{self._base}/posts?{urllib.parse.urlencode(query)}"
        request = urllib.request.Request(
            url,
            headers={"Accept": "application/json", "User-Agent": _UA},
            method="GET",
        )
        payload = json.loads(self._read(request).decode("utf-8"))
        if isinstance(payload, list):
            posts = payload
        elif isinstance(payload, dict):
            posts = payload.get("posts") or []
        else:
            raise ForumClientError(0)
        if not isinstance(posts, list):
            raise ForumClientError(0)
        return [item for item in posts if isinstance(item, dict)]

    def post_reply(self, thread_id: str, text: str) -> None:
        thread = str(thread_id).strip()
        if not thread:
            raise ForumClientError(0)
        quoted = urllib.parse.quote(thread, safe="")
        url = f"{self._base}/threads/{quoted}/replies"
        body = json.dumps({"text": text}, ensure_ascii=False).encode()
        request = urllib.request.Request(
            url,
            data=body,
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json; charset=utf-8",
                "User-Agent": _UA,
            },
            method="POST",
        )
        self._read(request)

    def _read(self, request: urllib.request.Request) -> bytes:
        try:
            with _adopt(self._urlopen(request, timeout=self._timeout)) as response:
                status = int(getattr(response, "status", None) or getattr(response, "code", 200))
                body = response.read()
        except urllib.error.HTTPError as exc:
            exc.read()
            raise ForumClientError(int(exc.code)) from exc
        except urllib.error.URLError as exc:
            raise ForumClientError(0) from exc
        if status >= 400:
            raise ForumClientError(status)
        return body


class _Adopt:
    """Context manager around a fake or a real ``urlopen`` result."""

    def __init__(self, response: Any) -> None:
        self._response = response

    def __enter__(self) -> Any:
        enter = getattr(self._response, "__enter__", None)
        if callable(enter):
            return enter()
        return self._response

    def __exit__(self, *args: object) -> bool:
        exit_ = getattr(self._response, "__exit__", None)
        if callable(exit_):
            return bool(exit_(*args))
        close = getattr(self._response, "close", None)
        if callable(close):
            close()
        return False


def _adopt(response: Any) -> _Adopt:
    return _Adopt(response)


def _opener() -> UrlOpen:
    return urllib.request.build_opener(urllib.request.ProxyHandler({})).open
