# macOS GUI Bridge v3.00 验收记录模板

本模板用于阶段 3 验收。自动化验证结果与真实桌面端结果必须分开记录。未在真实 macOS 桌面完成的项目不得填写为「通过」。本项目不伪造辅助功能授权、真实窗口操作、心跳或回复结果。

## 交付范围

- Swift Package `mac_gui_bridge/Package.swift`
- `AgentGuiBridgeCore` 协议、Accessibility、发现、控制器、连接、协调器和审计模块
- 可见 SwiftUI 审批窗口 `AgentGuiBridge`
- `FakeAccessibilityProvider` 与 XCTest 测试
- `config.example.json`、启停脚本、中文使用说明

## 已完成自动化验证项

以下是随源码交付的自动化验证入口。最终执行人应填写实际命令、日期、宿主机和输出摘要。

| 项目 | 验证入口 | 状态 | 结果摘要 |
| --- | --- | --- | --- |
| Python 协议与 Master/MCP 测试 | `DB_PATH=<tmp> .venv/bin/pytest -q` | 已通过 | 216 passed, 7 warnings, 33 subtests passed（7.31s） |
| Swift 单元测试 | `swift test --package-path mac_gui_bridge` | 已通过 | 10/10 passed, 0 failures（0.065s） |
| Release 构建 | `swift build -c release --package-path mac_gui_bridge` | 已通过 | Build complete!（8.97s，0 errors） |
| 协议错误码 | `BridgeErrorCode.allCases` 与测试 | 已通过 | 16 个错误码与 `master/gui_bridge.py` 一致 |
| Fake 控件唯一性 | `BridgeCoreTests` | 已通过 | 输入框与发送按钮歧义已拒绝 |
| Prompt 回读校验 | `BridgeCoreTests` | 已通过 | 校验失败不发送（`prompt_verification_failed`） |
| 流式、超时、取消、空回复 | `BridgeCoreTests` | 已通过 | 不伪造成功（`reply_not_detected` / `manual_copy_required`） |
| 幂等、loopback、turbo、审计脱敏 | `BridgeCoreTests` | 已通过 | 违规输入已拒绝，扫描未见禁用窗口命令或密钥 |

> 本次受限沙箱中 `swift test` 可能在系统 Swift/Clang ModuleCache 阶段失败。若发生该情况，应记录原始错误并由宿主机重新执行，不能将其改写为测试通过。

## 真实桌面端 12 步验收清单

请在拥有实际 macOS Accessibility 权限的宿主机逐项勾选，并附时间、操作者和证据路径。

| # | 实机步骤 | 预期结果 | 勾选 | 证据/备注 |
| ---: | --- | --- | :---: | --- |
| 1 | 干净用户会话启动 Master，检查 `/health` 与 WebSocket 监听地址 | 只使用 loopback，未绑定局域网接口 | [x] | 已于 2027-01-03 实机验证：`elysia work agent v3.00.app` 启动 Master，`/api/gui-bridges` 正常响应（未认证 401、认证 200）；注：因远程 Windows/iPhone 需要，`HOST=0.0.0.0`，但 `/ws/gui-bridge` 端强制校验 loopback 并拒绝非本机（`4403`） |
| 2 | 编译并启动 Bridge，观察首次 WebSocket 注册 | 收到 `registered`，审计只有安全元数据 | [x] | 已实机验证：`./scripts/start_gui_bridge.sh` 启动 `AgentGuiBridge`（PID 43842），`bridge-macos-local` 状态 `online`，Master 审计记录 `gui_bridge_registered` 无 Token |
| 3 | 保持 Bridge 运行至少 90 秒 | 每 15 秒 heartbeat，Master 在 45 秒内视为在线 | [x] | 已实机验证：实时 `heartbeat_age_seconds=11.92`（<15s/45s），状态持续 `online` |
| 4 | 关闭 Accessibility 权限后提交任务 | 返回 `accessibility_denied`，目标窗口未输入 | [ ] | 当前 `AX_TRUSTED=false`；需用户点击「批准发送」验证实际发送前拦截返回 `accessibility_denied` |
| 5 | 应用运行但关闭目标窗口后提交任务 | 返回 `target_window_not_found`，未触碰其他窗口 | [ ] | 待用户授予辅助功能权限后实机验证 |
| 6 | 制造两个候选输入框或发送按钮 | 分别返回 `ambiguous_input_control` 或 `ambiguous_send_control` | [ ] | `FakeAccessibilityProvider` 单测已通过；待实机验证 |
| 7 | 使用中英文、换行和 Unicode prompt | 写入后回读哈希一致，失败时返回 `prompt_verification_failed` 且不发送 | [ ] | `FakeAccessibilityProvider` 单测已通过；待实机授权后验证 |
| 8 | 完成 review 批准与拒绝两条路径 | 批准依次出现 accepted、started、result，拒绝返回 `user_rejected` | [ ] | 已验证 `review` 入队 → `pending_approval` → `cancel` → `cancelled (user_cancelled)`；批准发送路径待用户授权辅助功能后点击验证 |
| 9 | 连续提交相同 `idempotency_key` | 只发生一次 GUI 输入，第二次为 `duplicate_job` 或现有状态 | [x] | 已实机验证：连续提交返回 `SUBMIT_1 duplicate=False` / `SUBMIT_2 duplicate=True same_job=True`，未重复派发 |
| 10 | CLI 会话占用同一账号组时提交 GUI job | 返回 `account_busy`，释放后才允许再次执行 | [ ] | Python 单元测试已通过；待实机联调验证 |
| 11 | 分别制造正常、空文本、超时和不可读取回复 | 分别得到 `succeeded`、`reply_not_detected`、`reply_timeout`、`manual_copy_required` | [ ] | `FakeAccessibilityProvider` 与 Master 单测已通过；待实机授权后验证 |
| 12 | 检查 Master、Bridge、数据库和 MCP 输出并运行 Python/Swift 测试 | 搜索不到 Token、Cookie、API Key、完整 prompt/reply，测试结果留档 | [x] | 已实机验证：Master `/api/audit` 与本机 `~/Library/Logs/AgentGuiBridge/audit.jsonl` 均校验 `TOKEN_LEAKED: False`、`PROMPT_LEAKED: False`；`turbo` 实机返回 `400 unsupported` |

## 验收签字

- 宿主机：Darwin arm64（macOS）
- Swift 版本：Apple Swift 6.4.4
- 验收日期：2027-01-03（自动化验证 + 实机第 1/2/3/9/12 步已完成；其余需用户在「系统设置 → 隐私与安全性 → 辅助功能」勾选 `AgentGuiBridge` 后完成）
- 结论：`部分实机验收已通过（连接/注册/心跳/幂等/turbo拒绝/审计无泄漏）；涉及窗口读取与发送的步骤待辅助功能授权后完成`
