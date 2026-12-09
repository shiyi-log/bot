#!/usr/bin/env bash

# 项目自有事件保持单行，Django 与 Vite 的原生输出继续直通终端。
runtime_log() {
  local level="$1" event="$2" message="$3" fields=''
  shift 3
  if (($#)); then
    printf -v fields ' %s' "$@"
  fi
  printf '%s %s launcher %s%s %s\n' "$(date '+%Y-%m-%dT%H:%M:%S%z')" \
    "${level}" "${event}" "${fields}" "${message}"
}
