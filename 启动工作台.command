#!/bin/zsh
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR"

PYTHON_BIN="$DIR/.venv/bin/python"
if [ ! -x "$PYTHON_BIN" ]; then
  PYTHON_BIN="$(command -v python3)"
fi

# 先清理旧进程，避免端口冲突
pkill -f "$DIR/start_local.py" 2>/dev/null || pkill -f "start_local.py" 2>/dev/null || true
sleep 1

mkdir -p "$DIR/master/data"
nohup "$PYTHON_BIN" -B -u "$DIR/start_local.py" > "$DIR/master/data/workbench.log" 2>&1 &

echo "正在启动工作台，请稍候..."
for i in {1..15}; do
  if curl -s -o /dev/null "http://127.0.0.1:8000/"; then
    break
  fi
  sleep 0.5
done

open "http://127.0.0.1:8000"
echo "工作台已启动并打开浏览器！日志位置: $DIR/master/data/workbench.log"
