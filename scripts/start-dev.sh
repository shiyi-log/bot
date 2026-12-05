#!/usr/bin/env bash
set -Eeuo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKEND_HOST="${BACKEND_HOST:-127.0.0.1}"
PREFERRED_BACKEND_PORT="${BACKEND_PORT:-2001}"
FRONTEND_HOST="${FRONTEND_HOST:-127.0.0.1}"
PREFERRED_FRONTEND_PORT="${FRONTEND_PORT:-2000}"
MIN_PORT=2000
MAX_PORT=2020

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
  echo "BACKEND_PORT and FRONTEND_PORT must be between ${MIN_PORT} and ${MAX_PORT}." >&2
  exit 1
fi

# 为前端保留首选端口，并保证两个服务使用不同的端口。
if ! BACKEND_PORT=$(select_port "${PREFERRED_BACKEND_PORT}" "${PREFERRED_FRONTEND_PORT}") ||
   ! FRONTEND_PORT=$(select_port "${PREFERRED_FRONTEND_PORT}" "${BACKEND_PORT}"); then
  echo "Two free TCP ports are required in ${MIN_PORT}-${MAX_PORT}." >&2
  exit 1
fi

cd "${ROOT_DIR}"
"${PYTHON[@]}" manage.py migrate --noinput

backend_pid=""
frontend_pid=""
cleanup() {
  trap - EXIT INT TERM
  [[ -n "${frontend_pid}" ]] && kill "${frontend_pid}" 2>/dev/null || true
  [[ -n "${backend_pid}" ]] && kill "${backend_pid}" 2>/dev/null || true
  wait 2>/dev/null || true
}
trap cleanup EXIT INT TERM

"${PYTHON[@]}" manage.py runserver "${BACKEND_HOST}:${BACKEND_PORT}" &
backend_pid=$!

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
frontend_pid=$!

echo "Backend: http://${BACKEND_HOST}:${BACKEND_PORT}/"
echo "Frontend: http://${FRONTEND_HOST}:${FRONTEND_PORT}/"
echo "Press Ctrl-C to stop both services."

# macOS ships Bash 3.2, which does not provide `wait -n`. Poll both child
# processes so the first service exit still tears down the other one.
while kill -0 "${backend_pid}" 2>/dev/null && kill -0 "${frontend_pid}" 2>/dev/null; do
  sleep 1
done

if ! kill -0 "${backend_pid}" 2>/dev/null; then
  wait "${backend_pid}" || exit $?
fi
if ! kill -0 "${frontend_pid}" 2>/dev/null; then
  wait "${frontend_pid}" || exit $?
fi
