#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/desktop"
if [ ! -d "node_modules/electron" ]; then
  echo "首次运行，正在安装 Electron 依赖..."
  npm install
fi
exec npm start
