// Local mock of a deployment auth service (UniSSO-style).
// It owns the browser session cookie and answers session verify/revoke for Skein.
// No dependencies; run with: node deploy/dev/mock-auth.mjs
import { createServer } from "node:http";
import { randomUUID } from "node:crypto";

const PORT = Number(process.env.MOCK_AUTH_PORT || 13099);
const HOST = process.env.MOCK_AUTH_HOST || "127.0.0.1";
const COOKIE = "dev_sid";
const SESSIONS = new Map();

const USERS = {
  admin: {
    sub: "u-admin",
    name: "管理员",
    email: "admin@example.com",
    internal: true,
    is_admin: true,
  },
  member: {
    sub: "u-member",
    name: "普通成员",
    email: "member@example.com",
    internal: true,
    is_admin: false,
  },
  outsider: {
    sub: "u-outsider",
    name: "外部用户",
    email: "outsider@example.com",
    internal: false,
    is_admin: false,
  },
};

function cookies(req) {
  const raw = req.headers.cookie || "";
  const found = {};
  for (const part of raw.split(";")) {
    const [key, ...rest] = part.trim().split("=");
    if (key) found[key] = rest.join("=");
  }
  return found;
}

function sessionUser(req) {
  const session = cookies(req)[COOKIE];
  return session && SESSIONS.has(session) ? SESSIONS.get(session) : null;
}

async function body(req) {
  let raw = "";
  for await (const chunk of req) raw += chunk;
  const type = String(req.headers["content-type"] || "");
  if (type.includes("application/json")) {
    try {
      return JSON.parse(raw || "{}");
    } catch {
      return {};
    }
  }
  return Object.fromEntries(new URLSearchParams(raw));
}

function redirect(res, location) {
  res.writeHead(302, { location });
  res.end();
}

function json(res, status, data) {
  const raw = JSON.stringify(data);
  res.writeHead(status, {
    "content-type": "application/json; charset=utf-8",
    "content-length": Buffer.byteLength(raw),
    "cache-control": "no-store",
  });
  res.end(raw);
}

function loginPage() {
  return `<!doctype html><meta charset="utf-8">
<title>Mock SSO</title>
<style>
body{font:15px/1.6 system-ui,sans-serif;background:#0b1020;color:#dfe6ff;display:grid;place-items:center;min-height:100vh;margin:0}
main{width:min(420px,90vw);border:1px solid #303a54;padding:28px}
h1{font-size:20px;margin:0 0 8px}p{color:#7d89b8;margin:0 0 22px}
a{display:block;margin:8px 0;padding:10px 12px;border:1px solid #303a54;color:#4fd8eb;text-decoration:none}
a:hover{border-color:#4fd8eb}small{color:#7d89b8}
</style>
<main><h1>Mock SSO</h1><p>选择一个人，模拟外部登录。</p>
<a href="/login?as=admin">管理员 admin@example.com</a>
<a href="/login?as=member">普通成员 member@example.com</a>
<a href="/login?as=outsider">外部用户 outsider@example.com</a>
<p><small>这是本地演示用的假鉴权服务，不是核心登录实现。</small></p></main>`;
}

const server = createServer(async (req, res) => {
  const url = new URL(req.url || "/", `http://${req.headers.host}`);
  if (req.method === "GET" && url.pathname === "/health") {
    return json(res, 200, { status: "ok" });
  }
  if (req.method === "GET" && url.pathname === "/login") {
    const who = url.searchParams.get("as");
    if (!who) {
      res.writeHead(200, { "content-type": "text/html; charset=utf-8" });
      return res.end(loginPage());
    }
    const user = USERS[who];
    if (!user) return json(res, 404, { detail: "unknown user" });
    const session = randomUUID();
    SESSIONS.set(session, user);
    const next = url.searchParams.get("next") || "http://localhost:7800/console/";
    const safe = next.startsWith("/") || /^http:\/\/localhost(:\d+)?\//.test(next);
    res.writeHead(302, {
      location: safe ? next : "http://localhost:7800/console/",
      "set-cookie": `${COOKIE}=${session}; Path=/; HttpOnly; SameSite=Lax`,
    });
    return res.end();
  }
  if (req.method === "GET" && url.pathname === "/logout") {
    const session = cookies(req)[COOKIE];
    if (session) SESSIONS.delete(session);
    res.writeHead(302, {
      location: "/login",
      "set-cookie": `${COOKIE}=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax`,
    });
    return res.end();
  }
  if (req.method === "POST" && url.pathname === "/session/verify") {
    const payload = await body(req);
    const user = SESSIONS.get(String(payload.session || ""));
    return user ? json(res, 200, { user }) : json(res, 401, { detail: "invalid session" });
  }
  if (req.method === "POST" && url.pathname === "/session/revoke") {
    const payload = await body(req);
    SESSIONS.delete(String(payload.session || ""));
    res.writeHead(204);
    return res.end();
  }
  return json(res, 404, { detail: "not found" });
});

server.listen(PORT, HOST, () => {
  console.log(`mock auth on http://localhost:${PORT}/login (bind ${HOST}:${PORT})`);
});
