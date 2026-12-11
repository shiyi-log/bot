#!/usr/bin/env bash

# 项目自有事件保持单行，Django 与 Vite 的原生输出继续直通终端。
runtime_log() {
  local level="$1" event="$2" message="$3" fields=''
  shift 3
  if [[ "${BOT_RUNTIME_LOG_FORMAT:-}" == structured ]]; then
    if (($#)); then
      printf -v fields ' %s' "$@"
    fi
    printf '%s %s launcher %s%s %s\n' "$(date '+%Y-%m-%dT%H:%M:%S%z')" \
      "${level}" "${event}" "${fields}" "${message}"
    return
  fi

  case "${level}" in
    DEBUG) level='调试' ;;
    INFO) level='信息' ;;
    WARNING) level='警告' ;;
    ERROR) level='错误' ;;
  esac

  local field label
  for field in "$@"; do
    label="${field%%=*}"
    case "${label}" in
      preferred_port) label='首选端口' ;;
      min_port) label='最低端口' ;;
      max_port) label='最高端口' ;;
      port) label='端口' ;;
      version) label='版本' ;;
      exit_code) label='退出码' ;;
      url) label='访问地址' ;;
      service) label='服务' ;;
      pid) label='进程编号' ;;
      api_proxy) label='API 代理地址' ;;
    esac
    fields+=" ${label}=${field#*=}"
  done
  printf '%s %s [启动器] %s%s\n' "$(date '+%Y-%m-%dT%H:%M:%S%z')" \
    "${level}" "${message}" "${fields}"
}
