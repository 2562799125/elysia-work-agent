#!/bin/zsh
set -euo pipefail

SCRIPT_DIR="${0:A:h}"
ROOT_DIR="${SCRIPT_DIR:h}"
PID_FILE="${ROOT_DIR}/mac_gui_bridge/.runtime/agent_gui_bridge.pid"

if [[ ! -f "${PID_FILE}" ]]; then
  print "没有找到 AgentGuiBridge PID 文件"
  exit 0
fi
pid=$(<"${PID_FILE}")
rm -f "${PID_FILE}"
if [[ "${pid}" != <-> ]]; then
  print "PID 文件内容无效，已清理"
  exit 0
fi
if ! kill -0 "${pid}" 2>/dev/null; then
  print "AgentGuiBridge 已经停止"
  exit 0
fi
kill "${pid}" 2>/dev/null || true
for _ in {1..30}; do
  kill -0 "${pid}" 2>/dev/null || { print "AgentGuiBridge 已停止"; exit 0; }
  sleep 0.2
done
print -u2 "进程未在 6 秒内退出，发送 SIGKILL"
kill -KILL "${pid}" 2>/dev/null || true
