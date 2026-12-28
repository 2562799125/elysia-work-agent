# Worker 控制安装包

把一个包含 `agent_plugin.json` 的目录安装到这个目录，Worker 在下一次启动或重连 Master 时会自动发现它。安装包只注册新的 Agent 后端，不会覆盖 `worker.py`、`agent_runner.py` 或其他插件。

最小清单示例

```json
{
  "schema_version": 1,
  "id": "my-control",
  "name": "我的控制器",
  "version": "1.0.0",
  "backends": [
    {
      "id": "cli:my-control",
      "label": "我的控制器",
      "executable": "my-control",
      "args": ["--prompt", "{prompt}", "--test", "{test_command}"]
    }
  ]
}
```

允许的参数占位符只有 `{prompt}` 和 `{test_command}`。控制器由 Worker 账号启动为独立子进程。缺少可执行文件只会让该任务失败，不会停止 Worker 或其他槽位。

也可以使用命令安装一个目录或 ZIP 包

```bash
python -m worker.plugin_loader install /path/to/my-control.zip
```

也可以直接把 ZIP 放入这个插件目录。Worker 启动或重连时会先校验并原子展开 ZIP，再加载其中的清单。

远程 Worker 需要在自己的机器上安装这个包。Master 会读取 Worker 注册时上报的能力，所以 Master 机器不需要安装同一个控制包。当前默认加载的是声明式包。需要加载 Python entry point 时，必须显式设置 `AGENT_ENABLE_PYTHON_PLUGINS=1`。
