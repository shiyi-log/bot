#!/usr/bin/env bash
set -Eeuo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKEND_HOST="${BACKEND_HOST:-127.0.0.1}"
PREFERRED_BACKEND_PORT="${BACKEND_PORT:-2001}"
FRONTEND_HOST="${FRONTEND_HOST:-127.0.0.1}"
PREFERRED_FRONTEND_PORT="${FRONTEND_PORT:-2000}"
MIN_PORT=2000
MAX_PORT=2020
WITH_BOT=0
WITH_TRON_NOTIFICATIONS=0
DEBUG_LOGS=0

# shellcheck source=../botcore/runtime_logging/launcher.sh
source "${ROOT_DIR}/botcore/runtime_logging/launcher.sh"

for option in "$@"; do
  case "${option}" in
    --with-bot) WITH_BOT=1 ;;
    --with-tron-notifications) WITH_TRON_NOTIFICATIONS=1 ;;
    --debug) DEBUG_LOGS=1 ;;
    *) runtime_log ERROR launcher.invalid_argument '不支持的启动参数。' >&2; exit 2 ;;
  esac
done

debug_log() {
  if ((DEBUG_LOGS)); then
    runtime_log DEBUG "$@" >&2
  fi
}

if [[ -x "${ROOT_DIR}/.venv/bin/python" ]]; then
  PYTHON=("${ROOT_DIR}/.venv/bin/python")
else
  PYTHON=(uv run python)
fi

port_in_use() {
  lsof -nP -iTCP:"$1" -sTCP:LISTEN >/dev/null 2>&1
}

select_port() {
  local preferred="$1" reserved="$2" port
  if [[ "${preferred}" != "${reserved}" ]] && ! port_in_use "${preferred}"; then
    echo "${preferred}"
    return
  fi
  debug_log launcher.port_fallback '首选端口不可用，正在查找空闲端口。' "preferred_port=${preferred}"
  for ((port = MIN_PORT; port <= MAX_PORT; port++)); do
    if [[ "${port}" != "${reserved}" ]] && ! port_in_use "${port}"; then
      echo "${port}"
      return
    fi
  done
  return 1
}

valid_port() {
  [[ "$1" =~ ^[0-9]{4}$ ]] && ((10#$1 >= MIN_PORT && 10#$1 <= MAX_PORT))
}

is_loopback_host() {
  local host="$1" _ second third fourth
  if [[ "${host}" == "::1" || "${host}" == "[::1]" ]]; then
    return 0
  fi
  [[ "${host}" =~ ^127(\.(0|[1-9][0-9]{0,2})){3}$ ]] || return 1
  IFS=. read -r _ second third fourth <<< "${host}"
  ((second <= 255 && third <= 255 && fourth <= 255))
}

# Django 和 HTTP 地址中的 IPv6 需要方括号，Vite 监听参数使用裸地址。
if [[ "${BACKEND_HOST}" == "::1" ]]; then BACKEND_HOST='[::1]'; fi
if [[ "${FRONTEND_HOST}" == '[::1]' ]]; then FRONTEND_HOST='::1'; fi
frontend_url_host="${FRONTEND_HOST}"
if [[ "${frontend_url_host}" == "::1" ]]; then frontend_url_host='[::1]'; fi

if ! valid_port "${PREFERRED_BACKEND_PORT}" || ! valid_port "${PREFERRED_FRONTEND_PORT}"; then
  runtime_log ERROR launcher.invalid_port 'BACKEND_PORT 和 FRONTEND_PORT 必须在允许的范围内。' \
    "min_port=${MIN_PORT}" "max_port=${MAX_PORT}" >&2
  exit 1
fi

# 为前端保留首选端口，并保证两个服务使用不同的端口。
if ! BACKEND_PORT=$(select_port "${PREFERRED_BACKEND_PORT}" "${PREFERRED_FRONTEND_PORT}") ||
   ! FRONTEND_PORT=$(select_port "${PREFERRED_FRONTEND_PORT}" "${BACKEND_PORT}"); then
  runtime_log ERROR launcher.ports_unavailable '允许范围内至少需要两个空闲端口。' \
    "min_port=${MIN_PORT}" "max_port=${MAX_PORT}" >&2
  exit 1
fi

cd "${ROOT_DIR}"
APP_VERSION=$(sed -nE 's/^version = "([^"]+)"$/\1/p' pyproject.toml | head -n 1)
runtime_log INFO launcher.version '启动 Telegram TRON Bot。' "version=${APP_VERSION}"
runtime_log INFO launcher.migration_started '正在检查并应用数据库迁移。' "version=${APP_VERSION}"
if "${PYTHON[@]}" -u manage.py migrate --noinput; then
  runtime_log INFO launcher.migration_finished '数据库迁移检查完成。'
else
  status=$?
  runtime_log ERROR launcher.migration_failed '数据库迁移失败。' "exit_code=${status}" >&2
  exit "${status}"
fi

"${PYTHON[@]}" -u manage.py warm_tron_address_cache || {
  status=$?
  runtime_log WARNING launcher.tron_cache_warmup_failed 'TRON 监控地址预热失败。' "exit_code=${status}" >&2
}

pids=()
services=()
cleanup() {
  trap - EXIT
  trap '' INT TERM
  runtime_log INFO launcher.stopping '正在停止本次启动的服务。'
  # 先记录服务进程树，退出时一并清理派生进程。
  local descendants pid
  if ((${#services[@]})); then
    descendants=$(ps -axo pid=,ppid= | awk -v roots="${pids[*]}" '
      { parent[$1] = $2 }
      END {
        count = split(roots, ids, " ")
        for (i = 1; i <= count; i++) service[ids[i]] = 1
        for (pid in parent) {
          for (p = pid; p in parent && !service[p] && parent[p] != p; p = parent[p]) {}
          if (service[p]) print pid
        }
      }
    ')
    while read -r pid; do
      if [[ -n "${pid}" ]]; then
        kill "${pid}" 2>/dev/null || true
      fi
    done <<< "${descendants}"
  fi
  wait 2>/dev/null || true
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

LOOPBACK_WEB=0
loopback_hosts=""
if is_loopback_host "${BACKEND_HOST}" && is_loopback_host "${FRONTEND_HOST}"; then
  LOOPBACK_WEB=1
  # Vite 代理保留前端 Host，Django 还需要接受直接访问的后端地址。
  loopback_hosts="${BACKEND_HOST},${frontend_url_host}"
fi
# 已保存的连接由下次整组启动读取，避免 Django 单独重载后与后台任务使用不同的连接。
BOT_LOCAL_SUPPORT_SETTINGS="${LOOPBACK_WEB}" BOT_DEV_LOOPBACK_HOSTS="${loopback_hosts}" \
  "${PYTHON[@]}" -u manage.py runserver "${BACKEND_HOST}:${BACKEND_PORT}" --noreload &
pids+=("$!")
services+=(Django)
runtime_log INFO launcher.backend_starting 'Django 后端地址。' "port=${BACKEND_PORT}" \
  "$(printf 'url=%q' "http://${BACKEND_HOST}:${BACKEND_PORT}/")"
debug_log launcher.child_started 'Django 进程已创建。' 'service=Django' "pid=${pids[0]}"

# 本机代理通过回环地址访问绑定到所有接口的后端。
proxy_host="${BACKEND_HOST}"
case "${proxy_host}" in
  0.0.0.0) proxy_host=127.0.0.1 ;;
  '[::]') proxy_host='[::1]' ;;
esac
(
  cd "${ROOT_DIR}/frontend"
  BOT_DEV_BACKEND_URL="http://${proxy_host}:${BACKEND_PORT}" \
    exec pnpm --filter @vben/web-antd dev --host "${FRONTEND_HOST}" --port "${FRONTEND_PORT}"
) &
pids+=("$!")
services+=(Vite)
runtime_log INFO launcher.frontend_starting 'Vite 前端地址。' "port=${FRONTEND_PORT}" \
  "$(printf 'url=%q' "http://${frontend_url_host}:${FRONTEND_PORT}/")"
debug_log launcher.child_started 'Vite 进程已创建。' 'service=Vite' "pid=${pids[1]}" \
  "$(printf 'api_proxy=%q' "http://${proxy_host}:${BACKEND_PORT}")"

verbosity=1
if ((DEBUG_LOGS)); then verbosity=2; fi
if ((WITH_BOT || LOOPBACK_WEB)); then
  runtime_log INFO launcher.bot_starting '正在启动 Telegram 轮询，日志将显示在本终端。'
  ENABLE_TELEGRAM_NETWORK=1 "${PYTHON[@]}" -u manage.py run_bot --local-launcher --verbosity "${verbosity}" &
  pids+=("$!")
  services+=(Telegram)
  debug_log launcher.child_started 'Telegram 轮询进程已创建。' 'service=Telegram' "pid=${pids[2]}"
else
  runtime_log INFO launcher.bot_disabled '自动轮询要求两个 Web 服务均使用回环 IP。运行 python3 run.py --with-bot 可明确启动。'
fi

if ((WITH_BOT)); then
  runtime_log INFO launcher.support_starting '正在启动 Telegram 私聊任务，将处理客服消息、实时查链、充值到账通知、+888 到价提醒和后台群发。'
  ENABLE_TELEGRAM_NETWORK=1 "${PYTHON[@]}" -u manage.py process_private_messages --verbosity "${verbosity}" &
  pids+=("$!")
  services+=(Telegram私聊)
  debug_log launcher.child_started 'Telegram 私聊任务进程已创建。' 'service=Telegram私聊' "pid=$!"
fi

# 进程环境优先，本地配置文件交给 Django 读取。未启用时命令直接退出。
if [[ "${ENABLE_PRIVATE_NOTICE_NETWORK:-}" == 1 ]] ||
   [[ -z "${ENABLE_PRIVATE_NOTICE_NETWORK+x}" && "${PYTHON_DOTENV_DISABLED:-}" != 1 && -f .env ]]; then
  "${PYTHON[@]}" -u manage.py deliver_private_notices --local-launcher --verbosity "${verbosity}" &
  pids+=("$!")
  services+=(私聊通知)
  debug_log launcher.child_started '第三方私聊通知进程已创建。' 'service=私聊通知' "pid=$!"
fi

"${PYTHON[@]}" -u manage.py scan_tron_blocks --local-launcher --verbosity "${verbosity}" &
pids+=("$!")
services+=(TRON)
debug_log launcher.child_started 'TRON 扫块进程已创建。' 'service=TRON' "pid=$!"

"${PYTHON[@]}" -u manage.py monitor_tron --local-launcher --verbosity "${verbosity}" &
pids+=("$!")
services+=(TRON采样)
debug_log launcher.child_started 'TRON 资源采样进程已创建。' 'service=TRON采样' "pid=$!"

"${PYTHON[@]}" -u manage.py monitor_freeze_sources --local-launcher --verbosity "${verbosity}" &
pids+=("$!")
services+=(TRON冻结来源)
debug_log launcher.child_started '冻结预警来源进程已创建。' 'service=TRON冻结来源' "pid=$!"

if ((WITH_TRON_NOTIFICATIONS)); then
  runtime_log INFO launcher.tron_delivery_starting '正在启动 TRON 通知投递，将处理已到期提醒。'
  ENABLE_TELEGRAM_NETWORK=1 "${PYTHON[@]}" -u manage.py deliver_tron_notifications --verbosity "${verbosity}" &
  pids+=("$!")
  services+=(TRON通知)
  debug_log launcher.child_started 'TRON 通知投递进程已创建。' 'service=TRON通知' "pid=$!"
fi

# 由 Django 加载本地环境文件并判断 Bark 开关，未启用时命令正常退出。
"${PYTHON[@]}" -u manage.py deliver_bark_notifications --local-launcher --verbosity "${verbosity}" &
pids+=("$!")
services+=(Bark)
debug_log launcher.child_started 'Bark 通知进程已创建。' 'service=Bark' "pid=$!"

runtime_log INFO launcher.waiting '按 Ctrl+C 停止本次启动的服务。'

# macOS 的 Bash 3.2 没有 wait -n，轮询子进程以发现退出。
while true; do
  for i in "${!pids[@]}"; do
    pid="${pids[i]}"
    if ! kill -0 "${pid}" 2>/dev/null; then
      status=0
      wait "${pid}" || status=$?
      if [[ "${services[i]}" == 私聊通知 ]]; then
        if ((status)); then
          runtime_log WARNING launcher.private_notice_exited '第三方私聊通知进程异常退出。' "exit_code=${status}" >&2
        fi
        unset 'pids[i]'
        continue
      fi
      if [[ "${services[i]}" == TRON ]]; then
        if ((status)); then
          runtime_log WARNING launcher.tron_scan_exited 'TRON 扫块进程异常退出。' "exit_code=${status}" >&2
        fi
        unset 'pids[i]'
        continue
      fi
      if [[ "${services[i]}" == TRON采样 ]]; then
        if ((status)); then
          runtime_log WARNING launcher.tron_monitor_exited 'TRON 资源采样进程异常退出。' "exit_code=${status}" >&2
        fi
        unset 'pids[i]'
        continue
      fi
      if [[ "${services[i]}" == TRON冻结来源 ]]; then
        if ((status)); then
          runtime_log WARNING launcher.freeze_sources_exited '冻结预警来源进程异常退出。' "exit_code=${status}" >&2
        fi
        unset 'pids[i]'
        continue
      fi
      if [[ "${services[i]}" == Telegram私聊 ]]; then
        runtime_log WARNING launcher.support_exited 'Telegram 私聊任务进程已退出。' "exit_code=${status}" >&2
        unset 'pids[i]'
        continue
      fi
      if [[ "${services[i]}" == TRON通知 ]]; then
        runtime_log WARNING launcher.tron_delivery_exited 'TRON 通知投递进程已退出。' "exit_code=${status}" >&2
        unset 'pids[i]'
        continue
      fi
      if [[ "${services[i]}" == Bark ]]; then
        if ((status)); then
          runtime_log WARNING launcher.bark_exited 'Bark 通知进程异常退出。' "exit_code=${status}" >&2
        fi
        unset 'pids[i]'
        continue
      fi
      if ((status)); then
        runtime_log ERROR launcher.child_failed '服务进程异常退出。' \
          "service=${services[i]}" "exit_code=${status}" >&2
      else
        runtime_log INFO launcher.child_exited '服务进程已退出。' \
          "service=${services[i]}" "exit_code=${status}"
      fi
      exit "${status}"
    fi
  done
  sleep 1
done
