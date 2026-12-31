# elysia work agent 桌面端

安装依赖：

```bash
cd desktop && npm install
```

启动方式：双击项目根目录的 `启动桌面端.command`，或在 `desktop` 目录执行 `npm start`。桌面端会复用已经运行的 `start_local.py`，未运行时自动启动它；也支持原生 Finder 文件夹选择器、`Cmd+C`/`Cmd+V` 等编辑快捷键和系统托盘。它与现有 Windows Workers 及 RustDesk 保持完整兼容。
