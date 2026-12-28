#!/bin/zsh
DIR="$(cd "$(dirname "$0")" && pwd)"

echo "正在停止工作台..."
pkill -f "start_local.py" 2>/dev/null || true
pkill -f "master.main:app" 2>/dev/null || true
pkill -f "$DIR/worker/worker.py" 2>/dev/null || true
sleep 1

if lsof -i :8000 >/dev/null 2>&1; then
  echo "仍有进程占用 8000 端口，正在强制清理..."
  lsof -ti :8000 | xargs kill -9 2>/dev/null || true
fi

echo "工作台已全部停止。你可以关闭此窗口了。"
