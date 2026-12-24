"""Serve a single-file UI with a small, operator-approved read-only test API."""

from __future__ import annotations

import base64
import hashlib
import json
import re
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException
from fastapi.responses import HTMLResponse, JSONResponse

from skein.agent.delivery import _link

MAX_PAGE = 8 * 1024 * 1024
MAX_REPLY = 512 * 1024

# Only the trusted shell has access to the control-plane origin. Bundle bytes are
# never interpolated into executable HTML in the parent document.
SHELL = """<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>UI preview</title><style>body{margin:0}iframe{display:block;width:100%;height:100dvh;border:0}</style>
<iframe title="UI" sandbox="allow-scripts" referrerpolicy="no-referrer"></iframe>
<script>
const frame = document.querySelector('iframe');
window.addEventListener('message', async event => {
  if (event.origin !== 'null' || event.source !== frame.contentWindow) return;
  const {id,path} = event.data || {};
  if (!Number.isSafeInteger(id) || typeof path !== 'string' || path.length>256) return;
  let result = {id, status:502};
  try {
    const reply = await fetch(location.pathname, {method:'POST', cache:'no-store',
      headers:{'Content-Type':'application/json'}, body:JSON.stringify({method:'GET',path})});
    result.status = reply.status;
    if (reply.ok) result.data = await reply.json();
  } catch {}
  frame.contentWindow.postMessage(result,'*');
});
frame.srcdoc = new TextDecoder().decode(Uint8Array.from(atob('BUNDLE'), x=>x.charCodeAt(0)));
</script>"""

BRIDGE = b"""<!doctype html><meta charset=utf-8>
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline';
style-src 'unsafe-inline'; img-src data:; font-src data:; base-uri 'none'; form-action 'none'">
<script>
(() => {
  const pending = new Map();
  let sequence = 0;
  addEventListener('message', event => {
    if (event.source !== parent) return;
    const {id,status,data} = event.data || {};
    if (!pending.has(id)) return;
    pending.get(id)(new Response(JSON.stringify(data ?? null), {
      status,headers:{'Content-Type':'application/json'}
    }));
    pending.delete(id);
  });
  window.fetch = async (input, options={}) => {
    const path = typeof input === 'string' ? input : input.url;
    const method = options.method || input.method || 'GET';
    if (method !== 'GET' || options.body || !path?.startsWith('/')) return new Response('',{status:403});
    return new Promise(resolve => {
      const id = ++sequence;
      pending.set(id,resolve);
      parent.postMessage({id,path},'*');
    });
  };
})();
</script>"""


def validate(resource):
    routes = resource["read_api"]
    if (resource["modes"] != ["frontend"] or not isinstance(routes, dict) or not routes
            or not Path(resource.get("bundle_root", "")).is_absolute()
            or resource.get("probe") not in routes):
        raise ValueError("expected frontend bundle directory and test API probe")
    for path, url in routes.items():
        if (not re.fullmatch(r"/[a-zA-Z0-9_/-]{1,200}", path)
                or urlsplit(_link(url)).scheme != "https"):
            raise ValueError("invalid test API route")


def bundle(resource, project, trial):
    # A trusted builder publishes a sealed, immutable artifact tree. Never point
    # this directory at a checkout or at a folder writable by the preview.
    root = Path(resource["bundle_root"]).resolve()
    file = root / project / trial / "index.html"
    if file.resolve() != file or not file.is_file() or not 0 < file.stat().st_size <= MAX_PAGE:
        raise ValueError("missing or unsafe frontend bundle")
    return file.read_bytes()


async def query(resource, path):
    if not isinstance(path, str) or path not in resource["read_api"]:
        raise HTTPException(403, "test_route_denied")
    async with (
        httpx.AsyncClient(trust_env=False, timeout=8, follow_redirects=False) as client,
        client.stream("GET", resource["read_api"][path]) as reply,
    ):
        if reply.status_code != 200 or "application/json" not in reply.headers.get("content-type", ""):
            raise ValueError("invalid response")
        raw = bytearray()
        async for chunk in reply.aiter_bytes():
            raw.extend(chunk)
            if len(raw) > MAX_REPLY:
                raise ValueError("oversized response")
        return json.loads(raw)


async def verify(resource, project, trial):
    try:
        data = bundle(resource, project, trial)
        await query(resource, resource["probe"])
        return hashlib.sha256(data).hexdigest()
    except (OSError, httpx.HTTPError, ValueError):
        raise HTTPException(502, "请检查单文件前端构建和测试接口") from None


async def serve(resource, project, trial, body, digest):
    if body is None:
        page = bundle(resource, project, trial)
        if hashlib.sha256(page).hexdigest() != digest:
            raise HTTPException(409, "bundle_changed")
        encoded = base64.b64encode(BRIDGE + page).decode("ascii")
        return HTMLResponse(SHELL.replace("BUNDLE", encoded), headers={"X-Frame-Options": "DENY"})
    args = json.loads(body)
    if not isinstance(args, dict) or args.get("method") != "GET" or set(args) != {"path", "method"}:
        raise HTTPException(403, "read_only")
    return JSONResponse(await query(resource, args["path"]))
