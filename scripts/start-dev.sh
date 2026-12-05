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
DEBUG_LOGS=0

for option in "$@"; do
  case "${option}" in
    --with-bot) WITH_BOT=1 ;;
    --debug) DEBUG_LOGS=1 ;;
    *) echo "[启动] 不支持的参数：${option}" >&2; exit 2 ;;
  esac
done

debug_log() {
  if ((DEBUG_LOGS)); then
    printf '[调试] %s\n' "$1" >&2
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
  debug_log "首选端口 ${preferred} 不可用，正在查找空闲端口。"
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

if ! valid_port "${PREFERRED_BACKEND_PORT}" || ! valid_port "${PREFERRED_FRONTEND_PORT}"; then
  echo "[启动] BACKEND_PORT 和 FRONTEND_PORT 必须在 ${MIN_PORT}–${MAX_PORT} 之间。" >&2
  exit 1
fi

# 为前端保留首选端口，并保证两个服务使用不同的端口。
if ! BACKEND_PORT=$(select_port "${PREFERRED_BACKEND_PORT}" "${PREFERRED_FRONTEND_PORT}") ||
   ! FRONTEND_PORT=$(select_port "${PREFERRED_FRONTEND_PORT}" "${BACKEND_PORT}"); then
  echo "[启动] ${MIN_PORT}–${MAX_PORT} 内至少需要两个空闲端口。" >&2
  exit 1
fi

cd "${ROOT_DIR}"
echo '[Django] 正在检查并应用数据库迁移。'
if "${PYTHON[@]}" -u manage.py migrate --noinput; then
  echo '[Django] 数据库迁移检查完成。'
else
  status=$?
  echo "[Django] 数据库迁移失败，退出码 ${status}。" >&2
  exit "${status}"
fi

pids=()
services=()
cleanup() {
  trap - EXIT
  trap '' INT TERM
  echo '[启动] 正在停止本次启动的服务。'
  # 先记录子进程，避免 Django 重载器或 pnpm 退出后留下仍在监听的进程。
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

"${PYTHON[@]}" -u manage.py runserver "${BACKEND_HOST}:${BACKEND_PORT}" &
pids+=("$!")
services+=(Django)
echo "[Django] 后端地址 http://${BACKEND_HOST}:${BACKEND_PORT}/"
debug_log "Django 进程 PID ${pids[0]}。"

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
echo "[Vite] 前端地址 http://${FRONTEND_HOST}:${FRONTEND_PORT}/"
debug_log "Vite 启动进程 PID ${pids[1]}，/api 代理到 http://${proxy_host}:${BACKEND_PORT}。"

if ((WITH_BOT)); then
  verbosity=1
  if ((DEBUG_LOGS)); then verbosity=2; fi
  echo '[机器人] 正在启动 Telegram 轮询，日志将显示在本终端。'
  ENABLE_TELEGRAM_NETWORK=1 "${PYTHON[@]}" -u manage.py run_bot --verbosity "${verbosity}" &
  pids+=("$!")
  services+=(机器人)
  debug_log "机器人轮询进程 PID ${pids[2]}。"
else
  echo '[机器人] 本次未启动轮询。运行 python3 run.py --with-bot 可同时查看机器人日志。'
fi
echo '[启动] 按 Ctrl+C 停止本次启动的服务。'

# macOS 的 Bash 3.2 没有 wait -n，轮询子进程以发现退出。
while true; do
  for i in "${!pids[@]}"; do
    pid="${pids[i]}"
    if ! kill -0 "${pid}" 2>/dev/null; then
      status=0
      wait "${pid}" || status=$?
      echo "[${services[i]}] 进程已退出，退出码 ${status}。" >&2
      exit "${status}"
    fi
  done
  sleep 1
done
