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
vite_pid=""
network_pid=""
cleanup() {
  trap - EXIT
  trap '' INT TERM
  runtime_log INFO launcher.stopping '正在停止本次启动的服务。'
  # Vite 关闭时可能仍在向 Sass 写入。先让它自行关闭编译器，避免管道提前断开。
  local descendants pid
  if ((${#services[@]})); then
    descendants=$(ps -axo pid=,ppid= 2>/dev/null | awk -v roots="${pids[*]}" -v vite="${vite_pid}" '
      { parent[$1] = $2 }
      END {
        count = split(roots, ids, " ")
        for (i = 1; i <= count; i++) service[ids[i]] = 1
        for (pid in parent) {
          for (p = pid; p in parent && !service[p] && parent[p] != p; p = parent[p]) {}
          if (service[p] && p != vite && !service[pid]) print pid
        }
      }
    ') || descendants=""
    # 即使 ps 无权读取进程表或没有返回记录，也要停止并等待本次直接启动的服务。
    for pid in "${pids[@]}"; do
      kill "${pid}" 2>/dev/null || true
    done
    while read -r pid; do
      if [[ -n "${pid}" ]]; then
        kill "${pid}" 2>/dev/null || true
      fi
    done <<< "${descendants}"
  fi
  wait 2>/dev/null || true
  # Vite 已退出，只处理本次前端进程组内可能残留的辅助进程。
  if [[ -n "${vite_pid}" ]]; then
    kill -TERM -- "-${vite_pid}" 2>/dev/null || true
  fi
  # 兜底清理仍留在监督器原进程组内的进程，包括已脱离父子关系的启动辅助进程。
  if [[ -n "${network_pid}" ]]; then
    kill -KILL -- "-${network_pid}" 2>/dev/null || true
  fi
}
# 在派生进程到登记 PID 的窗口内收到退出信号时，先确保 cleanup 能找到它。
pending_exit=0
defer_exit() {
  trap 'pending_exit=130' INT
  trap 'pending_exit=143' TERM
}

register_service() {
  services+=("$1")
  pids+=("$2")
  trap 'exit 130' INT
  trap 'exit 143' TERM
  if ((pending_exit)); then exit "${pending_exit}"; fi
}

trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

LOOPBACK_WEB=0
loopback_hosts=""
web_settings="${DJANGO_SETTINGS_MODULE:-config.settings}"
if is_loopback_host "${BACKEND_HOST}" && is_loopback_host "${FRONTEND_HOST}"; then
  LOOPBACK_WEB=1
  # Vite 代理保留前端 Host，Django 还需要接受直接访问的后端地址。
  loopback_hosts="${BACKEND_HOST},${frontend_url_host}"
  if [[ "${web_settings}" == "config.settings" ]]; then
    web_settings="scripts.dev_settings"
  fi
fi
# 已保存的连接由下次整组启动读取，避免 Django 单独重载后与后台任务使用不同的连接。
defer_exit
DJANGO_SETTINGS_MODULE="${web_settings}" BOT_LOCAL_SUPPORT_SETTINGS="${LOOPBACK_WEB}" BOT_DEV_LOOPBACK_HOSTS="${loopback_hosts}" \
  "${PYTHON[@]}" -u manage.py runserver "${BACKEND_HOST}:${BACKEND_PORT}" --noreload &
register_service Django "$!"
runtime_log INFO launcher.backend_starting 'Django 后端地址。' "port=${BACKEND_PORT}" \
  "$(printf 'url=%q' "http://${BACKEND_HOST}:${BACKEND_PORT}/")"
debug_log launcher.child_started 'Django 进程已创建。' 'service=Django' "pid=${pids[0]}"

# 本机代理通过回环地址访问绑定到所有接口的后端。
proxy_host="${BACKEND_HOST}"
case "${proxy_host}" in
  0.0.0.0) proxy_host=127.0.0.1 ;;
  '[::]') proxy_host='[::1]' ;;
esac
# 为前端建立独立进程组。保留后台服务的空输入，避免终端读取使整个组挂起。
defer_exit
set -m
(
  # 直接接管监听进程，确保 cleanup 的 wait 覆盖 Vite 退出。pnpm 包装进程可能先于 Vite 结束。
  cd "${ROOT_DIR}/frontend/apps/web-antd"
  vite_args=(--mode development --host "${FRONTEND_HOST}" --port "${FRONTEND_PORT}")
  # Vben 通过 npm_lifecycle_script 选择 .env.development，保留工作区开发脚本的运行环境。
  export INIT_CWD="${ROOT_DIR}/frontend" npm_lifecycle_event=dev npm_lifecycle_script="pnpm vite ${vite_args[*]}"
  export PATH="${PWD}/node_modules/.bin:${INIT_CWD}/node_modules/.bin:${PATH}"
  BOT_DEV_BACKEND_URL="http://${proxy_host}:${BACKEND_PORT}" \
    exec "${INIT_CWD}/node_modules/.bin/vite" "${vite_args[@]}"
) </dev/null &
vite_pid=$!
set +m
register_service Vite "${vite_pid}"
runtime_log INFO launcher.frontend_starting 'Vite 前端地址。' "port=${FRONTEND_PORT}" \
  "$(printf 'url=%q' "http://${frontend_url_host}:${FRONTEND_PORT}/")"
debug_log launcher.child_started 'Vite 进程已创建。' 'service=Vite' "pid=${pids[1]}" \
  "$(printf 'api_proxy=%q' "http://${proxy_host}:${BACKEND_PORT}")"

verbosity=1
if ((DEBUG_LOGS)); then verbosity=2; fi
worker_options=(--local-launcher --verbosity "${verbosity}")
if ((LOOPBACK_WEB)); then worker_options+=(--loopback-web); fi
if ((WITH_BOT)); then worker_options+=(--with-bot); fi
if ((WITH_TRON_NOTIFICATIONS)); then worker_options+=(--with-tron-notifications); fi
runtime_log INFO launcher.supervisor_starting '正在启动网络任务监督进程，任务跟随业务模块状态。'
# 监督器独占启动组。各业务命令由监督器另建进程组，监督器意外退出时由组长负责清理。
defer_exit
set -m
"${PYTHON[@]}" -u manage.py supervise_network_workers "${worker_options[@]}" &
network_pid=$!
set +m
register_service NetworkSupervisor "${network_pid}"
debug_log launcher.child_started '网络任务监督进程已创建。' 'service=NetworkSupervisor' "pid=${network_pid}"

runtime_log INFO launcher.waiting '按 Ctrl+C 停止本次启动的服务。'

# macOS 的 Bash 3.2 没有 wait -n，轮询子进程以发现退出。
while true; do
  for i in "${!pids[@]}"; do
    pid="${pids[i]}"
    if ! kill -0 "${pid}" 2>/dev/null; then
      status=0
      wait "${pid}" || status=$?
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
