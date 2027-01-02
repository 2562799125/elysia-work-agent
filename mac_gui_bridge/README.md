# Agent GUI Bridge v3.00

这是运行在 macOS 本机的可见 SwiftUI GUI Bridge。它通过 macOS Accessibility API 识别已运行的目标应用、窗口、输入框、发送按钮和回复区域，再通过仅允许 loopback 的 Master WebSocket 回传状态。Bridge 不使用 `osascript`、`cliclick`、`pyautogui`、鼠标坐标或危险的全局快捷键。

## 启动前准备

1. 由 Master 先在本机 loopback 地址提供 GUI Bridge WebSocket。配置中的 `master_url` 只能使用 `127.0.0.1`、`localhost` 或 `::1`。局域网、公网、带用户信息的 URL 会被拒绝。
2. 复制 `config.example.json` 为 `config.json`，按本机应用的真实 bundle identifier 调整档案。示例文件没有真实 Token。建议使用 `HUB_TOKEN` 环境变量注入凭据，避免把凭据写进文件。
3. 首次启动后，在「系统设置」→「隐私与安全性」→「辅助功能」中打开 AgentGuiBridge 的权限。需要重新启动 Bridge 时，先关闭旧的可见窗口。
4. 启动脚本会在 `mac_gui_bridge/.runtime/agent_gui_bridge.pid` 保存 PID，并把启动输出写到同一目录。停止脚本只结束它记录的进程，不会广泛杀掉其他应用。

## 权限与可见审批

窗口始终可见，并显示 Master 连接状态、loopback 地址、辅助功能权限、当前 job、目标应用、账号组脱敏标识、错误码和 prompt 预览。默认 `permission_mode` 是 `review`，收到任务时会停在「待审批」状态，用户必须按「批准发送」后才会填入和发送。拒绝和取消分别返回 `user_rejected` 与 `user_cancelled`。

`auto` 只在配置明确设置 `allow_auto_mode=true`、目标档案已绑定并且 Master URL 仍是 loopback 时允许。它仍然执行输入框唯一性、prompt 回读、发送按钮唯一性、回复稳定性和超时校验。`turbo` 没有任何兼容路径，配置和任务都会拒绝。

## 回复读取与人工复制

回复读取会保留发送前快照，轮询流式文本，并等待文本稳定及 stop 按钮消失。Accessibility 不能可靠读取回复时返回 `manual_copy_required`，窗口会显示人工复制输入框。空回复返回 `reply_not_detected`，绝不会标记为成功。绝对超时返回 `reply_timeout`。用户可将复制的内容粘贴到窗口后按「提交人工复制回复」，Bridge 才会发送最终成功结果。

## 隐私与审计

JSONL 审计仅保存事件、状态、错误码、长度、SHA-256 摘要和脱敏标识。Token、Cookie、API Key、密码、完整 prompt 和完整回复不会写入审计文件。`redactSensitive` 会处理 Bearer、`sk-` 和常见 key=value 形式。GUI 预览只在当前可见窗口显示，超长 prompt 明确标为截断。

## 常见错误码

| 错误码 | 含义 |
| --- | --- |
| `bridge_busy` | Bridge 已有不可并发的 GUI job |
| `target_app_not_running` | 目标应用没有运行 |
| `target_window_not_found` | 目标窗口不存在或没有匹配标题 |
| `accessibility_denied` | 尚未授予辅助功能权限 |
| `ambiguous_input_control` | 输入控件不唯一 |
| `ambiguous_send_control` | 发送控件不唯一 |
| `prompt_verification_failed` | 写入后回读的 prompt 不一致 |
| `reply_not_detected` | 回复稳定结束但文本为空 |
| `reply_timeout` | 到达绝对超时仍没有稳定回复 |
| `user_rejected` / `user_cancelled` | review 被拒绝或任务被取消 |
| `duplicate_job` | 幂等键已经处理过 |
| `bridge_shutdown` | Bridge 主动退出或连接关闭 |
| `unsupported` | 目标、控件或动作不在能力范围 |
| `manual_copy_required` | 需要用户人工复制回复 |

## 本地构建

```sh
swift build -c release --package-path mac_gui_bridge
swift test --package-path mac_gui_bridge
```

如果宿主机的 Swift ModuleCache 受到沙箱权限限制，请在宿主机按验收文档执行，不要删除或修改系统缓存目录。
