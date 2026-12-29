#!/usr/bin/env bash
# Skein control plane installer: data dir → env file → systemd unit → start → checks.
# Idempotent: re-running overwrites the env file and unit (each keeps a .bak-<ts> copy).
#
# No built-in login: with no SKEIN_AUTH_* variables the console stays closed (the generated
# master token still authenticates machines). A normal deployment sets
# SKEIN_REQUIRE_AUTH=1 (the default here) and must provide an external authenticator;
# a closed development install may pass SKEIN_REQUIRE_AUTH=0. Put any of the variables in
# the calling environment; they are written to the env file verbatim. The full list with
# explanations lives in .env.example at the repository root:
#   auth:       SKEIN_AUTH_PROVIDER, SKEIN_AUTH_LOGIN_URL / _LOGOUT_URL,
#               SKEIN_AUTH_SESSION_COOKIE, SKEIN_AUTH_VERIFY_URL / _REVOKE_URL,
#               SKEIN_AUTH_VERIFY_FORMAT, SKEIN_AUTH_CLIENT_ID / _CLIENT_SECRET,
#               SKEIN_AUTH_DEFAULT_ROLE, SKEIN_AUTH_OWNER_GROUPS / _ADMIN_GROUPS,
#               SKEIN_AUTH_REQUIRE_INTERNAL, SKEIN_AUTH_PROXY_SECRET, SKEIN_AUTH_SETTINGS
#   model access: SKEIN_MODEL_PROTOCOL, SKEIN_LLM_BASE, SKEIN_LLM_KEY,
#               SKEIN_AGENT_MODEL, SKEIN_LLM_MAX_TOKENS, SKEIN_MODEL_CONTEXT_TOKENS, SKEIN_LLM_EXTRA_BODY
#   workers:    SKEIN_AGENT_WORKER, SKEIN_AGENT_REPO, SKEIN_AGENT_COMMAND, SKEIN_AGENT_ENV,
#               SKEIN_AGENT_VERIFY, SKEIN_AGENT_WORKTREES, SKEIN_AGENT_TIMEOUT,
#               SKEIN_PROJECT_HUB, SKEIN_AGENT_VERIFY_RULES, SKEIN_AGENT_STALL_TIMEOUT, SKEIN_AGENT_ACCEPTANCE, SKEIN_AGENT_DELIVERY, SKEIN_AGENT_REVIEWER_MODEL,
#               SKEIN_AGENT_VERIFY_TIMEOUT, SKEIN_AGENT_MAX_CONCURRENT,
#               container: SKEIN_AGENT_CONTAINER_IMAGE / _RUNTIME / _NETWORK / _WORKDIR / _OPTIONS,
#               daemon: SKEIN_AGENT_DAEMON_URL / _TOKEN / _TIMEOUT
#   conversations: SKEIN_CHAT_WAIT, SKEIN_THREAD_MESSAGES, SKEIN_THREAD_SUMMARY_AFTER,
#               SKEIN_MEMORY_INLINE, SKEIN_PULSE_INTERVAL, SKEIN_FEEDBACK_COOLDOWN, SKEIN_FEEDBACK_TOKEN,
#               SKEIN_WAITING_REMIND_AFTER, SKEIN_INTAKE_RULES, SKEIN_INTAKE_RATE_LIMIT,
#               SKEIN_WATCHDOG, SKEIN_WATCHDOG_INTERVAL, SKEIN_WATCHDOG_MODEL
#   ops:        SKEIN_LOG_FORMAT, SKEIN_CONSOLE_DIR, SKEIN_DOCS, SKEIN_DEPLOY_ENTRYPOINT
# Credentials only ever land in the env file (600) and are never echoed.
set -euo pipefail

SKEIN_REPO=${SKEIN_REPO:-/opt/skein}
SKEIN_ENV=${SKEIN_ENV:-/etc/skein/env}
SKEIN_DATA=${SKEIN_DATA:-/var/lib/skein}
SKEIN_DB="$SKEIN_DATA/skein.db"
UNIT_DIR=${UNIT_DIR:-/etc/systemd/system}
LISTEN=${SKEIN_LISTEN:-127.0.0.1:7800}
TS=$(date +%Y%m%d%H%M%S)

# 可选变量：调用环境里有才写入
OPTIONAL=(
  "SKEIN_AUTH_PROVIDER" "SKEIN_AUTH_LOGIN_URL" "SKEIN_AUTH_LOGOUT_URL"
  "SKEIN_AUTH_SESSION_COOKIE" "SKEIN_AUTH_VERIFY_URL" "SKEIN_AUTH_REVOKE_URL"
  "SKEIN_AUTH_VERIFY_FORMAT" "SKEIN_AUTH_CLIENT_ID" "SKEIN_AUTH_CLIENT_SECRET"
  "SKEIN_AUTH_TIMEOUT" "SKEIN_AUTH_CACHE_TTL" "SKEIN_AUTH_DEFAULT_ROLE"
  "SKEIN_AUTH_ROLE_FIELD" "SKEIN_AUTH_GROUPS_FIELD" "SKEIN_AUTH_OWNER_GROUPS"
  "SKEIN_AUTH_ADMIN_GROUPS" "SKEIN_AUTH_REQUIRE_INTERNAL" "SKEIN_AUTH_PROXY_SECRET"
  "SKEIN_AUTH_HEADER_USER" "SKEIN_AUTH_HEADER_EMAIL" "SKEIN_AUTH_HEADER_NAME"
  "SKEIN_AUTH_HEADER_GROUPS" "SKEIN_AUTH_HEADER_ROLE" "SKEIN_AUTH_SETTINGS"
  "SKEIN_MODEL_PROTOCOL" "SKEIN_LLM_BASE" "SKEIN_LLM_KEY" "SKEIN_AGENT_MODEL"
  "SKEIN_LLM_MAX_TOKENS" "SKEIN_MODEL_CONTEXT_TOKENS" "SKEIN_LLM_EXTRA_BODY"
  "SKEIN_AGENT_WORKER" "SKEIN_AGENT_REPO" "SKEIN_AGENT_COMMAND" "SKEIN_AGENT_ENV"
  "SKEIN_AGENT_VERIFY" "SKEIN_AGENT_WORKTREES" "SKEIN_AGENT_TIMEOUT"
  "SKEIN_PROJECT_HUB" "SKEIN_AGENT_VERIFY_RULES" "SKEIN_AGENT_STALL_TIMEOUT" "SKEIN_AGENT_ACCEPTANCE" "SKEIN_AGENT_DELIVERY" "SKEIN_AGENT_REVIEWER_MODEL" "SKEIN_AGENT_CASE_RUNNERS"
  "SKEIN_AGENT_VERIFY_TIMEOUT" "SKEIN_AGENT_MAX_CONCURRENT"
  "SKEIN_MYSQL_HOST" "SKEIN_MYSQL_PORT" "SKEIN_MYSQL_DATABASE" "SKEIN_MYSQL_USER" "SKEIN_MYSQL_PASSWORD"
  "SKEIN_AGENT_CONTAINER_IMAGE" "SKEIN_AGENT_CONTAINER_RUNTIME"
  "SKEIN_AGENT_CONTAINER_NETWORK" "SKEIN_AGENT_CONTAINER_WORKDIR"
  "SKEIN_AGENT_CONTAINER_OPTIONS"
  "SKEIN_AGENT_DAEMON_URL" "SKEIN_AGENT_DAEMON_TOKEN" "SKEIN_AGENT_DAEMON_TIMEOUT"
  "SKEIN_CHAT_WAIT" "SKEIN_THREAD_MESSAGES" "SKEIN_THREAD_SUMMARY_AFTER"
  "SKEIN_MEMORY_INLINE" "SKEIN_PULSE_INTERVAL" "SKEIN_FEEDBACK_COOLDOWN" "SKEIN_FEEDBACK_TOKEN"
  "SKEIN_WAITING_REMIND_AFTER" "SKEIN_INTAKE_RULES" "SKEIN_INTAKE_RATE_LIMIT"
  "SKEIN_WATCHDOG" "SKEIN_WATCHDOG_INTERVAL" "SKEIN_WATCHDOG_MODEL"
  "SKEIN_LOG_FORMAT" "SKEIN_CONSOLE_DIR" "SKEIN_DOCS" "SKEIN_DEPLOY_ENTRYPOINT"
)
# JSON 类变量：值里有引号/空格，必须整体加单引号
JSON_VARS=" SKEIN_AUTH_SETTINGS SKEIN_LLM_EXTRA_BODY SKEIN_AGENT_COMMAND SKEIN_AGENT_DELIVERY SKEIN_AGENT_CASE_RUNNERS SKEIN_AGENT_CONTAINER_OPTIONS SKEIN_INTAKE_RULES "
# 含空格/引号的普通变量：整体加双引号，转义反斜杠和双引号
QUOTED_VARS=" SKEIN_PROJECT_HUB SKEIN_AGENT_VERIFY_RULES SKEIN_AGENT_REPO SKEIN_AGENT_WORKTREES SKEIN_AGENT_VERIFY "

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

echo "== 1/4 初始化数据目录 =="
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

echo "== 2/4 写 $SKEIN_ENV =="
install -d -m 700 "$(dirname "$SKEIN_ENV")"
if [ -f "$SKEIN_ENV" ]; then cp "$SKEIN_ENV" "$SKEIN_ENV.bak-$TS"; fi
{
  echo "SKEIN_DB=$SKEIN_DB"
  echo "SKEIN_HOST=${LISTEN%:*}"
  echo "SKEIN_PORT=${LISTEN##*:}"
  echo "SKEIN_REQUIRE_AUTH=$REQUIRE_AUTH"
  # 没给令牌就生成一个；只在这里出现一次，请立刻保存
  echo "SKEIN_TOKEN=${SKEIN_TOKEN:-$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')}"
  for name in "${OPTIONAL[@]}"; do emit_optional "$name"; done
} > "$SKEIN_ENV"
chmod 600 "$SKEIN_ENV"

echo "== 3/4 装 systemd unit =="
target="$UNIT_DIR/skein-control.service"
[ -f "$target" ] && cp "$target" "$target.bak-$TS"
sed -e "s|@SKEIN_REPO@|$SKEIN_REPO|g" -e "s|@SKEIN_ENV@|$SKEIN_ENV|g" \
  "$SKEIN_REPO/deploy/systemd/skein-control.service" > "$target"
systemctl daemon-reload
systemctl enable --now skein-control

echo "== 3b/4 定时备份 =="
if [ -x "$SKEIN_REPO/deploy/scripts/backup-skein.sh" ] || chmod +x "$SKEIN_REPO/deploy/scripts/backup-skein.sh" 2>/dev/null; then
  # Assemble the entire table before replacing it. An empty table is valid
  # on first install and when our backup is the only existing entry.
  cron_dir="$(mktemp -d)"
  trap 'rm -f -- "$cron_dir"/{old,error,new}; rmdir -- "$cron_dir"' EXIT
  if ! LC_ALL=C crontab -l > "$cron_dir/old" 2> "$cron_dir/error"; then
    if ! grep -q '^no crontab for ' "$cron_dir/error"; then
      echo "Cannot read crontab. Leaving scheduled tasks unchanged." >&2
      exit 1
    fi
    : > "$cron_dir/old"
  fi
  # Replace only entries in the format generated by this installer.
  sed '\|^17 3 \* \* \* SKEIN_DB=.* SKEIN_BACKUP_DIR=.* /.*deploy/scripts/backup-skein\.sh$|d' \
    "$cron_dir/old" > "$cron_dir/new"
  echo "17 3 * * * SKEIN_DB=$SKEIN_DB SKEIN_BACKUP_DIR=$SKEIN_DATA/backups $SKEIN_REPO/deploy/scripts/backup-skein.sh" >> "$cron_dir/new"
  crontab - < "$cron_dir/new"
fi

echo "== 4/4 自检 =="
sleep 2
curl -fsS "http://$LISTEN/health/live"
echo
provider=$(curl -s "http://$LISTEN/api/session" | sed -n 's/.*"provider":"\([^"]*\)".*/\1/p')
case "${provider:-}" in
  "")  echo "auth: no human login configured — set SKEIN_AUTH_* and restart" ;;
  *)   echo "auth: external provider '$provider' configured" ;;
esac

echo "完成：机器令牌在 $SKEIN_ENV；人类登录由外部鉴权系统负责。"
