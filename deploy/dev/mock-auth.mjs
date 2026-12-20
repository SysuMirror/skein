// Local mock of a deployment auth service (session verify/revoke API).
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
  return `<!doctype html>
<html lang="zh-CN">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>雁阵 · 身份校验</title>
<style>
:root {
  --bg: #04060e;
  --panel: rgba(10, 16, 36, 0.88);
  --line: #303a54;
  --text: #dfe6ff;
  --muted: #7d89b8;
  --cyan: #4fd8eb;
  --amber: #f5b942;
  --mono: "Cascadia Mono", "Sarasa Mono SC", "JetBrains Mono", ui-monospace, monospace;
  --sans: "Segoe UI", "PingFang SC", "Microsoft YaHei", "Noto Sans CJK SC", sans-serif;
}
* { box-sizing: border-box; }
body {
  margin: 0;
  min-height: 100vh;
  display: grid;
  place-items: center;
  padding: 24px;
  background: radial-gradient(90% 70% at 50% 0%, #0a1024 0%, var(--bg) 55%, #02030a 100%);
  color: var(--text);
  font: 14px/1.6 var(--sans);
}
body::before {
  content: "";
  position: fixed;
  inset: 0;
  pointer-events: none;
  opacity: 0.22;
  background:
    linear-gradient(rgba(79, 216, 235, 0.08) 1px, transparent 1px),
    linear-gradient(90deg, rgba(79, 216, 235, 0.08) 1px, transparent 1px);
  background-size: 48px 48px;
}
.screen { position: relative; width: min(980px, 100%); }
.top {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 16px;
  padding: 0 2px;
}
.brand { display: flex; align-items: baseline; gap: 12px; }
.mark { color: #fff; font-weight: 800; letter-spacing: 0.18em; }
.brand .mono { color: var(--muted); font-size: 10px; letter-spacing: 0.08em; opacity: 0.8; }
.back {
  color: var(--muted);
  font-size: 12px;
  text-decoration: none;
  border-bottom: 1px solid transparent;
}
.back:hover, .back:focus-visible { color: var(--cyan); border-color: currentColor; }
.gate {
  position: relative;
  display: grid;
  grid-template-columns: minmax(0, 0.9fr) minmax(360px, 1.1fr);
  border: 1px solid var(--line);
  background: var(--panel);
  box-shadow: 0 40px 120px -60px #000, inset 0 1px 0 rgba(255, 255, 255, 0.03);
  animation: enter 0.6s cubic-bezier(0.2, 0.7, 0.2, 1) both;
}
.gate::before {
  content: "";
  position: absolute;
  inset: -1px;
  pointer-events: none;
  opacity: 0.65;
  background:
    linear-gradient(var(--cyan), var(--cyan)) left top / 18px 1px no-repeat,
    linear-gradient(var(--cyan), var(--cyan)) left top / 1px 18px no-repeat,
    linear-gradient(var(--cyan), var(--cyan)) right bottom / 18px 1px no-repeat,
    linear-gradient(var(--cyan), var(--cyan)) right bottom / 1px 18px no-repeat;
}
@keyframes enter {
  from { transform: translateY(10px); }
  to { transform: translateY(0); }
}
.intro {
  display: flex;
  flex-direction: column;
  justify-content: center;
  padding: clamp(26px, 4vw, 44px);
}
.kicker {
  margin: 0 0 18px;
  color: var(--cyan);
  font: 11px/1 var(--mono);
  letter-spacing: 0.18em;
}
h1 {
  margin: 0;
  color: #fff;
  font-size: clamp(44px, 7vw, 72px);
  line-height: 1;
  letter-spacing: 0.06em;
  text-shadow: 0 0 24px rgba(79, 216, 235, 0.22);
}
.copy {
  max-width: 28em;
  margin: 18px 0 0;
  color: var(--muted);
  font-size: 13px;
  line-height: 1.9;
}
.policy {
  margin-top: 28px;
  border-top: 1px solid var(--line);
}
.policy span {
  display: block;
  padding: 9px 0;
  border-bottom: 1px solid rgba(48, 58, 84, 0.55);
  color: var(--muted);
  font-size: 11px;
  letter-spacing: 0.03em;
}
.policy span::before {
  content: "";
  display: inline-block;
  width: 4px;
  height: 4px;
  margin-right: 8px;
  vertical-align: 1px;
  background: var(--cyan);
}
.options {
  display: flex;
  flex-direction: column;
  justify-content: center;
  gap: 10px;
  padding: clamp(20px, 3vw, 32px);
  border-left: 1px solid var(--line);
  background: linear-gradient(180deg, rgba(79, 216, 235, 0.035), transparent 50%);
}
.identity {
  display: grid;
  grid-template-columns: 44px minmax(0, 1fr) auto 16px;
  align-items: center;
  gap: 14px;
  padding: 14px;
  border: 1px solid var(--line);
  background: rgba(4, 6, 14, 0.55);
  color: var(--text);
  text-decoration: none;
  transition: border-color 0.18s ease, background 0.18s ease, box-shadow 0.18s ease;
}
.identity:hover, .identity:focus-visible {
  border-color: var(--cyan);
  background: rgba(79, 216, 235, 0.08);
  box-shadow: 0 12px 30px -22px var(--cyan);
}
.identity:focus-visible { outline: 1px solid var(--cyan); outline-offset: 2px; }
.avatar {
  width: 44px;
  height: 44px;
  display: grid;
  place-items: center;
  border: 1px solid rgba(79, 216, 235, 0.45);
  background: rgba(79, 216, 235, 0.06);
  color: var(--cyan);
  font-size: 16px;
  font-weight: 700;
}
.identity--outside .avatar {
  border-color: var(--line);
  background: transparent;
  color: var(--muted);
}
.identity__body { display: flex; flex-direction: column; gap: 2px; min-width: 0; }
.identity__name { color: #fff; font-size: 14px; font-weight: 600; }
.identity__mail {
  overflow: hidden;
  color: var(--muted);
  font: 11px/1.4 var(--mono);
  text-overflow: ellipsis;
  white-space: nowrap;
}
.identity__role { color: var(--muted); font-size: 11px; white-space: nowrap; }
.identity__go {
  color: var(--muted);
  font-family: var(--mono);
  transition: color 0.18s ease, transform 0.18s ease;
}
.identity:hover .identity__go, .identity:focus-visible .identity__go {
  color: var(--cyan);
  transform: translateX(2px);
}
.foot {
  display: flex;
  justify-content: space-between;
  gap: 16px;
  margin-top: 14px;
  padding: 0 2px;
  color: var(--muted);
  font-size: 10px;
  letter-spacing: 0.08em;
  opacity: 0.7;
}
@media (max-width: 760px) {
  .gate { grid-template-columns: minmax(0, 1fr); }
  .options {
    justify-content: flex-start;
    border-top: 1px solid var(--line);
    border-left: none;
  }
  .identity { grid-template-columns: 40px minmax(0, 1fr) 16px; }
  .identity__role { display: none; }
  .foot { flex-direction: column; gap: 4px; }
}
@media (prefers-reduced-motion: reduce) {
  .gate { animation: none; }
  * { transition: none !important; }
}
</style>
<main class="screen">
  <header class="top">
    <div class="brand"><span class="mark">雁阵</span><span class="mono">SKEIN // IDENTITY</span></div>
    <a class="back" href="http://localhost:7800/console/">返回控制台</a>
  </header>
  <section class="gate">
    <div class="intro">
      <p class="kicker">外部身份 · 本地演示</p>
      <h1>身份校验</h1>
      <p class="copy">选择一个演示身份进入雁阵。真实部署会跳到你的 SSO，Skein 不保存密码，只接收身份和角色。</p>
      <div class="policy">
        <span>身份由外部系统签发</span>
        <span>角色随身份一起返回</span>
        <span>登录后回到控制台</span>
      </div>
    </div>
    <div class="options" role="group" aria-label="演示身份">
      <a class="identity" href="/login?as=admin">
        <span class="avatar">管</span>
        <span class="identity__body">
          <span class="identity__name">管理员</span>
          <span class="identity__mail">admin@example.com</span>
        </span>
        <span class="identity__role">管理员 · 派单与验收</span>
        <span class="identity__go" aria-hidden="true">→</span>
      </a>
      <a class="identity" href="/login?as=member">
        <span class="avatar">员</span>
        <span class="identity__body">
          <span class="identity__name">普通成员</span>
          <span class="identity__mail">member@example.com</span>
        </span>
        <span class="identity__role">成员 · 只读与建单</span>
        <span class="identity__go" aria-hidden="true">→</span>
      </a>
      <a class="identity identity--outside" href="/login?as=outsider">
        <span class="avatar">外</span>
        <span class="identity__body">
          <span class="identity__name">外部用户</span>
          <span class="identity__mail">outsider@example.com</span>
        </span>
        <span class="identity__role">外部 · 由部署策略决定</span>
        <span class="identity__go" aria-hidden="true">→</span>
      </a>
    </div>
  </section>
  <footer class="foot">
    <span class="mono">MOCK AUTH / DEV ONLY</span>
    <span>生产环境请配置 SKEIN_AUTH_PROVIDER 指向你的 SSO。</span>
  </footer>
</main>
</html>`;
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
