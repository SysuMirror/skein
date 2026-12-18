#!/usr/bin/env bash
# Skein control plane installer: data dir → env file → systemd units → start → checks.
# Idempotent: re-running overwrites the env file and units (each keeps a .bak-<ts> copy).
#
# No built-in login: with no SKEIN_AUTH_* variables the console stays closed (the generated
# master token still authenticates machines). A normal deployment sets
# SKEIN_REQUIRE_AUTH=1 (the default here) and must provide an external authenticator;
# a closed development install may pass SKEIN_REQUIRE_AUTH=0. Configure the external
# authenticator below to open the console. Put any of the variables in the calling
# environment; they are written to the env file verbatim. The full list with explanations
# lives in .env.example at the repository root:
#   auth:       SKEIN_AUTH_PROVIDER, SKEIN_AUTH_LOGIN_URL / _LOGOUT_URL,
#               SKEIN_AUTH_SESSION_COOKIE, SKEIN_AUTH_VERIFY_URL / _REVOKE_URL,
#               SKEIN_AUTH_VERIFY_FORMAT, SKEIN_AUTH_CLIENT_ID / _CLIENT_SECRET,
#               SKEIN_AUTH_DEFAULT_ROLE, SKEIN_AUTH_OWNER_GROUPS / _ADMIN_GROUPS,
#               SKEIN_AUTH_REQUIRE_INTERNAL, SKEIN_AUTH_PROXY_SECRET, SKEIN_AUTH_SETTINGS
#   nodes:       SKEIN_NODE_TOKENS (JSON node_id -> token)
#   connectors:  SKEIN_CONNECTORS (JSON), SKEIN_PUBLIC_URL, SKEIN_API_RATE_LIMIT,
#               SKEIN_API_TRACE, SKEIN_API_DOCS
#   repos/PRs:  SKEIN_FORGE, SKEIN_GITHUB_TOKEN, SKEIN_GITHUB_REPOS, SKEIN_GITHUB_BASE,
#               SKEIN_GITHUB_API, SKEIN_GITHUB_PR_DRAFT
#   router/LLM: SKEIN_ROUTER, SKEIN_ROUTER_MODEL, SKEIN_LLM_BASE, SKEIN_LLM_KEY,
#               SKEIN_WORKER_RETAIN
#   watchdog:   SKEIN_WATCHDOG, SKEIN_WATCHDOG_INTERVAL, SKEIN_WATCHDOG_TICKETS,
#               SKEIN_WATCHDOG_AGENT, SKEIN_WATCHDOG_MODEL
#   ops:        SKEIN_LOG_FORMAT, SKEIN_MIGRATION_BACKUP, SKEIN_PILOT_METRICS
# Credentials only ever land in the env file (600) and are never echoed.
set -euo pipefail

SKEIN_REPO=${SKEIN_REPO:-/opt/skein}
SKEIN_ENV=${SKEIN_ENV:-/etc/skein/env}
SKEIN_DATA=${SKEIN_DATA:-/var/lib/skein}
SKEIN_DB="$SKEIN_DATA/skein.db"
UNIT_DIR=${UNIT_DIR:-/etc/systemd/system}
LISTEN=${SKEIN_LISTEN:-127.0.0.1:7800}
TS=$(date +%Y%m%d%H%M%S)

# 可选变量：调用环境里有才写入。格式：变量名|是否需要 shell 引号
OPTIONAL=(
  "SKEIN_AUTH_PROVIDER" "SKEIN_AUTH_LOGIN_URL" "SKEIN_AUTH_LOGOUT_URL"
  "SKEIN_AUTH_SESSION_COOKIE" "SKEIN_AUTH_VERIFY_URL" "SKEIN_AUTH_REVOKE_URL"
  "SKEIN_AUTH_VERIFY_FORMAT" "SKEIN_AUTH_CLIENT_ID" "SKEIN_AUTH_CLIENT_SECRET"
  "SKEIN_AUTH_TIMEOUT" "SKEIN_AUTH_CACHE_TTL" "SKEIN_AUTH_DEFAULT_ROLE"
  "SKEIN_AUTH_ROLE_FIELD" "SKEIN_AUTH_GROUPS_FIELD" "SKEIN_AUTH_OWNER_GROUPS"
  "SKEIN_AUTH_ADMIN_GROUPS" "SKEIN_AUTH_REQUIRE_INTERNAL" "SKEIN_AUTH_PROXY_SECRET"
  "SKEIN_AUTH_HEADER_USER" "SKEIN_AUTH_HEADER_EMAIL" "SKEIN_AUTH_HEADER_NAME"
  "SKEIN_AUTH_HEADER_GROUPS" "SKEIN_AUTH_HEADER_ROLE" "SKEIN_AUTH_SETTINGS"
  "SKEIN_NODE_TOKENS"
  "SKEIN_CONNECTORS" "SKEIN_PUBLIC_URL" "SKEIN_API_RATE_LIMIT" "SKEIN_API_TRACE"
  "SKEIN_API_DOCS" "SKEIN_API_BODY_LIMIT" "SKEIN_UPLOAD_BODY_LIMIT"
  "SKEIN_LOG_FORMAT" "SKEIN_MIGRATION_BACKUP" "SKEIN_CONSOLE_DIR" "SKEIN_FORGE"
  "SKEIN_GITHUB_TOKEN" "SKEIN_GITHUB_REPOS" "SKEIN_GITHUB_BASE" "SKEIN_GITHUB_API"
  "SKEIN_GITHUB_PR_DRAFT" "SKEIN_GITHUB_WEBHOOK_SECRET" "SKEIN_GITHUB_BOT_LOGIN"
  "SKEIN_GITHUB_TRUSTED_ASSOCIATIONS" "SKEIN_GITHUB_WEBHOOK_RATE_LIMIT"
  "SKEIN_GITHUB_REPLY" "SKEIN_LLM_BASE"
  "SKEIN_LLM_KEY" "SKEIN_LLM_MAX_TOKENS" "SKEIN_LLM_EXTRA_BODY"
  "SKEIN_ROUTER" "SKEIN_ROUTER_MODEL"
  "SKEIN_ROUTER_MAX_PER_SOURCE_PER_DAY" "SKEIN_ROUTER_MAX_ACTIVE"
  "SKEIN_ROUTER_MAX_BATCH" "SKEIN_ROUTER_MIN_CONFIDENCE"
  "SKEIN_ROUTER_DECISION_STALE" "SKEIN_ROUTER_RULES_CHAT" "SKEIN_ROUTER_INTAKE"
  "SKEIN_WORKER_RETAIN" "SKEIN_RESUME_CONTEXT_ITEMS" "SKEIN_CONSOLE_INBOX_LIMIT"
  "SKEIN_RECOVERY" "SKEIN_RECOVERY_ADAPTER" "SKEIN_RECOVERY_COMMAND"
  "SKEIN_RECOVERY_TARGETS" "SKEIN_RECOVERY_TIMEOUT" "SKEIN_INCIDENTS"
  "SKEIN_PILOT_METRICS"
  "SKEIN_PR_REVIEW" "SKEIN_PR_REVIEW_COMMENT" "SKEIN_REVIEW_REQUIRE_VERIFICATION"
  "SKEIN_REVIEW_REQUIRE_DELIVERY"
  "SKEIN_VERIFIER" "SKEIN_VERIFIER_COMMAND" "SKEIN_VERIFIER_REPOS"
  "SKEIN_VERIFIER_TIMEOUT" "SKEIN_VERIFIER_FETCH"
  "SKEIN_REVIEW_REQUIRE_CONTROL_VERIFICATION"
  "SKEIN_WATCHDOG" "SKEIN_WATCHDOG_INTERVAL" "SKEIN_WATCHDOG_TICKETS"
  "SKEIN_WATCHDOG_AGENT" "SKEIN_WATCHDOG_MODEL"
)
# JSON 类变量：值里有引号/空格，必须整体加单引号
JSON_VARS=" SKEIN_GITHUB_REPOS SKEIN_CONNECTORS SKEIN_AUTH_SETTINGS SKEIN_NODE_TOKENS SKEIN_VERIFIER_REPOS SKEIN_RECOVERY_TARGETS SKEIN_LLM_EXTRA_BODY "
# 含空格/引号的普通变量：整体加双引号，转义反斜杠和双引号
QUOTED_VARS=" SKEIN_VERIFIER_COMMAND SKEIN_RECOVERY_COMMAND "

quote_value() {
  local value="$1"
  value=${value//\\/\\\\}
  value=${value//\"/\\\"}
  printf '"%s"' "$value"
}

emit_optional() {
  local name="$1"
  [ -n "${!name:-}" ] || return 0
  if [[ "$JSON_VARS" == *" $name "* ]]; then
    printf "%s='%s'\n" "$name" "${!name}"
  elif [[ "$QUOTED_VARS" == *" $name "* ]]; then
    printf '%s=%s\n' "$name" "$(quote_value "${!name}")"
  else
    printf "%s=%s\n" "$name" "${!name}"
  fi
}

echo "== 1/5 初始化数据目录 =="
REQUIRE_AUTH=${SKEIN_REQUIRE_AUTH:-1}
case "$REQUIRE_AUTH" in
  0|1) ;;
  *) echo "SKEIN_REQUIRE_AUTH must be 0 or 1" >&2; exit 1 ;;
esac
if [ "$REQUIRE_AUTH" = "1" ] && [ -z "${SKEIN_AUTH_PROVIDER:-}" ]; then
  echo "SKEIN_AUTH_PROVIDER is required when SKEIN_REQUIRE_AUTH=1" >&2
  echo "Set SKEIN_REQUIRE_AUTH=0 only for a closed development install." >&2
  exit 1
fi
install -d -m 700 "$SKEIN_DATA"

echo "== 2/5 写 $SKEIN_ENV =="
install -d -m 700 "$(dirname "$SKEIN_ENV")"
if [ -f "$SKEIN_ENV" ]; then cp "$SKEIN_ENV" "$SKEIN_ENV.bak-$TS"; fi
{
  echo "SKEIN_DB=$SKEIN_DB"
  echo "SKEIN_BLOB_ROOT=$SKEIN_DATA/blobs"
  echo "SKEIN_HOST=${LISTEN%:*}"
  echo "SKEIN_PORT=${LISTEN##*:}"
  echo "SKEIN_CONTROL_URL=http://$LISTEN"
  echo "SKEIN_REQUIRE_AUTH=$REQUIRE_AUTH"
  # 没给令牌就生成一个；只在这里出现一次，请立刻保存
  echo "SKEIN_TOKEN=${SKEIN_TOKEN:-$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')}"
  if [ -z "${SKEIN_NODE_TOKENS:-}" ]; then
    node_token=$(python3 -c 'import secrets; print("snt_" + secrets.token_urlsafe(32))')
    echo "SKEIN_NODE_TOKENS='{\"node-1\":\"$node_token\"}'"
  fi
  for name in "${OPTIONAL[@]}"; do emit_optional "$name"; done
} > "$SKEIN_ENV"
chmod 600 "$SKEIN_ENV"

echo "== 3/5 装 systemd unit 与命令行 =="
for unit in skein-control skein-watchdog; do
  target="$UNIT_DIR/$unit.service"
  [ -f "$target" ] && cp "$target" "$target.bak-$TS"
  sed -e "s|@SKEIN_REPO@|$SKEIN_REPO|g" -e "s|@SKEIN_ENV@|$SKEIN_ENV|g" \
    "$SKEIN_REPO/deploy/systemd/$unit.service" > "$target"
done
systemctl daemon-reload
systemctl enable --now skein-control

# 管理命令行：/usr/local/bin/skein（读同一个环境文件，走控制面的 HTTP 管理接口）
if [ -x "$SKEIN_REPO/deploy/scripts/skein-cli" ] || chmod +x "$SKEIN_REPO/deploy/scripts/skein-cli" 2>/dev/null; then
  cat > /usr/local/bin/skein <<CLI
#!/usr/bin/env bash
set -euo pipefail
export SKEIN_HOME="$SKEIN_REPO" SKEIN_ENV_FILE="$SKEIN_ENV"
exec "$SKEIN_REPO/deploy/scripts/skein-cli" "\$@"
CLI
  chmod 755 /usr/local/bin/skein
fi
# watchdog（外部自维护回路）按需启用：systemctl enable --now skein-watchdog

echo "== 3b/5 定时备份 =="
if [ -x "$SKEIN_REPO/deploy/scripts/backup-skein.sh" ] || chmod +x "$SKEIN_REPO/deploy/scripts/backup-skein.sh" 2>/dev/null; then
  (crontab -l 2>/dev/null | grep -v 'backup-skein.sh';
   echo "17 3 * * * SKEIN_DB=$SKEIN_DB SKEIN_BLOB_ROOT=$SKEIN_DATA/blobs SKEIN_BACKUP_DIR=$SKEIN_DATA/backups $SKEIN_REPO/deploy/scripts/backup-skein.sh") | crontab -
fi

echo "== 4/5 自检 =="
sleep 2
curl -fsS "http://$LISTEN/health/live"
echo
provider=$(curl -s "http://$LISTEN/api/session" | sed -n 's/.*"provider":"\([^"]*\)".*/\1/p')
case "${provider:-}" in
  "")  echo "auth: no human login configured — set SKEIN_AUTH_* and restart" ;;
  *)   echo "auth: external provider '$provider' configured" ;;
esac

echo "== 5/5 完成 =="
echo "机器令牌在 $SKEIN_ENV；人类登录由外部鉴权系统负责。"
