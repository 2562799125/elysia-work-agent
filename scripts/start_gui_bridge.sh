#!/bin/zsh
set -euo pipefail

SCRIPT_DIR="${0:A:h}"
ROOT_DIR="${SCRIPT_DIR:h}"
PACKAGE_DIR="${ROOT_DIR}/mac_gui_bridge"
RUNTIME_DIR="${PACKAGE_DIR}/.runtime"
PID_FILE="${RUNTIME_DIR}/agent_gui_bridge.pid"
LOG_FILE="${RUNTIME_DIR}/agent_gui_bridge.log"
CONFIG_FILE="${GUI_BRIDGE_CONFIG:-${PACKAGE_DIR}/config.json}"

mkdir -p "${RUNTIME_DIR}"
if [[ -f "${PID_FILE}" ]]; then
  pid=$(<"${PID_FILE}")
  if [[ "${pid}" == <-> ]] && kill -0 "${pid}" 2>/dev/null; then
    print "AgentGuiBridge 已运行，PID ${pid}"
    exit 0
  fi
  rm -f "${PID_FILE}"
fi

if [[ ! -f "${CONFIG_FILE}" ]]; then
  print -u2 "找不到配置文件 ${CONFIG_FILE}。请从 config.example.json 复制 config.json。"
  exit 1
fi

EXECUTABLE="${PACKAGE_DIR}/.build/release/AgentGuiBridge"
if [[ ! -x "${EXECUTABLE}" ]]; then
  swift build -c release --package-path "${PACKAGE_DIR}"
fi
nohup "${EXECUTABLE}" --config "${CONFIG_FILE}" >>"${LOG_FILE}" 2>&1 &
pid=$!
print -r -- "${pid}" >"${PID_FILE}"
print "AgentGuiBridge 已启动，PID ${pid}"
