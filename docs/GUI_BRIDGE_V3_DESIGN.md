# v3.00 GUI Bridge 阶段 1设计与交付计划

## 1. 更新背景

当前 `mcp:codex-mac` 的职责是把 Master 的 MCP 调用转换为本机 CLI 命令。它可以启动进程、传入文本参数并收集标准输出，适合可脚本化的命令行会话。ChatGPT.app、Codex.app 和 Antigravity.app 的可用会话经常只存在于 GUI 窗口中，CLI 进程无法可靠识别当前窗口、输入框、发送按钮、流式回复区域或用户已经切换的账号。CLI 封装也无法证明文本确实进入了正确的窗口，更无法在 macOS Accessibility 权限、窗口消失、控件重叠等情况下给出可审计的失败原因。

v3.00 引入受控的本机 GUI Bridge。Swift Bridge 只在用户本机运行，负责把 Master 已批准的任务映射到 macOS Accessibility API，并在发送前后执行控件和文本校验。Antigravity 仍然只调用 Master MCP。Master 负责鉴权、审批、排队、幂等、账号互斥和审计。Bridge 通过 loopback WebSocket 与 Master 通信，GUI 自动化不暴露到局域网，也不把脚本执行权交给上游 Agent。

阶段 1只交付协议模型、校验规则、单元测试和本设计文档。它不启动 WebSocket，不修改数据库，不调用 Accessibility API，也不改变现有 CLI 路径。

## 2. 总体架构

```mermaid
flowchart LR
    AG[Antigravity] -->|MCP tools/call| M[Master MCP]
    M -->|鉴权、审批、队列、账号组互斥| MCORE[Master GUI Job Service]
    MCORE -->|仅 loopback WebSocket| WS[127.0.0.1 / localhost / ::1]
    WS --> SB[Swift GUI Bridge]
    SB -->|macOS Accessibility API| C[ChatGPT.app]
    SB -->|macOS Accessibility API| X[Codex.app]
    SB -->|macOS Accessibility API| A[Antigravity.app]
    C -->|受校验的 reply| SB
    X -->|受校验的 reply| SB
    A -->|受校验的 reply| SB
    SB -->|job_result、heartbeat、审计元数据| MCORE
    MCORE -->|状态与结果| M
    M -->|MCP 响应| AG
```

数据流的唯一入口是 Master MCP。Bridge 不能被 Antigravity 直接调用。GUI 侧只处理已经通过 Master 校验的 `gui_job`，结果通过 `job_result` 回写 Master。

## 3. 安全边界

以下边界属于协议和实现的硬约束。

1. WebSocket 只允许 `127.0.0.1`、`localhost` 或 `::1`。IPv4-mapped IPv6 的 loopback 地址可以接受。监听地址、反向代理和发现接口都不得放宽为局域网或公网。
2. 禁止 `turbo`。协议只允许 `review` 和 `auto`，缺省为 `review`。
3. Master 是唯一的任务入口、审批方、账号锁持有方和审计方。Bridge 不得绕过 Master 接受任意 prompt。
4. Antigravity 不得直接调用 `osascript`、`cliclick`、Shell 鼠标键盘脚本或其他坐标主控工具。所有 GUI 操作都在 Swift Bridge 内完成。
5. 坐标不能作为主控依据。Bridge 应优先使用 Accessibility role、title、identifier、父子关系和唯一性检查。坐标只可以作为人工诊断信息，不能作为协议成功条件。
6. 输入框和发送控件必须唯一。控件候选不唯一时返回 `ambiguous_input_control` 或 `ambiguous_send_control`，不猜测。
7. Bridge 必须验证 prompt 已写入目标输入控件，再触发发送。验证失败返回 `prompt_verification_failed`。
8. 回复必须在目标窗口的可识别文本区域中出现，空回复不能伪装成成功。识别失败返回 `reply_not_detected`，超时返回 `reply_timeout`。
9. 日志和审计只允许安全元数据、摘要、长度、状态、错误码和脱敏短消息。禁止记录 Bearer Token、`sk-` 密钥、API_KEY、TOKEN、COOKIE、PASSWORD 的明文，也禁止记录完整 prompt、完整 reply 或完整隐私内容。
10. Bridge 断线、关闭或心跳过期时，Master 必须停止向该 Bridge 派发新任务，并将运行中任务按安全失败或用户取消路径收敛。
11. Accessibility 权限只在用户明确授权的 Bridge 进程中使用。权限缺失返回 `accessibility_denied`，不降级到隐式脚本。
12. 任务拥有幂等键。重复提交返回 `duplicate_job` 或现有任务状态，不得重复发送 prompt。

## 4. 协议总则

传输使用文本 WebSocket 帧。每个消息都带有以下 envelope 字段。

| 字段 | 类型 | 规则 |
| --- | --- | --- |
| `type` | string | 下表中的消息类型 |
| `protocol_version` | string | 当前值为 `1.0` |
| `message_id` | string | 发送方生成的 UUID |
| `sent_at` | number | Unix 时间戳 |
| `payload` | object | 对应消息的字段 |

单帧大小由实现限制。prompt 最多 32,000 字符，reply 最多 64,000 字符。超出限制必须在 Master 校验阶段拒绝。所有标识符按 UTF-8 处理，控制字符和空值被拒绝。

### 4.1 `register`

Bridge 建立 loopback 连接后的第一条消息。

```json
{
  "type": "register",
  "protocol_version": "1.0",
  "message_id": "uuid",
  "sent_at": 1730000000.0,
  "payload": {
    "bridge_id": "bridge-macbook",
    "host_name": "Alice-Mac",
    "platform": "macos",
    "capabilities": ["send_prompt", "read_reply", "cancel_job"],
    "app_profiles": ["chatgpt", "codex", "antigravity"],
    "approval_modes": ["review", "auto"]
  }
}
```

`bridge_id`、`host_name`、`platform` 和至少一个受支持的 `app_profile` 是必需字段。`capabilities` 和列表字段会去重并过滤格式非法项。`turbo` 出现在 `approval_modes` 的任何位置都会拒绝整个注册。应用档案的标准值为 `chatgpt`、`codex` 和 `antigravity`，同时接受对应的 `.app` 名称并在返回值中归一化。

### 4.2 `registered`

Master 校验通过后返回。

```json
{
  "type": "registered",
  "protocol_version": "1.0",
  "message_id": "uuid",
  "sent_at": 1730000000.0,
  "payload": {
    "bridge_id": "bridge-macbook",
    "heartbeat_interval_seconds": 15.0,
    "heartbeat_timeout_seconds": 45.0,
    "approval_mode": "review"
  }
}
```

Bridge 只接受与自身注册能力相符的任务。Master 将连接写入 `gui_bridges`，审计事件为 `gui_bridge_registered`。

### 4.3 `heartbeat` 与 `heartbeat_ack`

Bridge 每 15 秒发送 `heartbeat`。Master 在 45 秒内没有收到有效心跳时将连接视为过期。`heartbeat_ack` 回传 `bridge_id`、`server_time` 和可选的 `active_job_id`。心跳不携带 prompt、reply 或凭据。

```json
{"type":"heartbeat","protocol_version":"1.0","message_id":"uuid","sent_at":1730000015.0,"payload":{"bridge_id":"bridge-macbook"}}
```

```json
{"type":"heartbeat_ack","protocol_version":"1.0","message_id":"uuid","sent_at":1730000015.1,"payload":{"bridge_id":"bridge-macbook","server_time":1730000015.1}}
```

### 4.4 `gui_job`

Master 在队列、幂等和审批判断完成后向 Bridge 发送任务。

```json
{
  "type": "gui_job",
  "protocol_version": "1.0",
  "message_id": "uuid",
  "sent_at": 1730000020.0,
  "payload": {
    "job_id": "job-uuid",
    "bridge_id": "bridge-macbook",
    "target": {"app_profile": "chatgpt"},
    "prompt": "请总结当前会话",
    "permission_mode": "review",
    "requires_user_approval": true,
    "timeout_seconds": 300,
    "idempotency_key": "idem-uuid",
    "external_session_id": "session-123",
    "account_id": "chatgpt-account-a",
    "account_group_id": "openai-account-a"
  }
}
```

`permission_mode` 只接受 `review` 和 `auto`。`review` 强制 `requires_user_approval=true`。`timeout_seconds` 的范围是 10 到 900 秒。Bridge 提前收到重复 `idempotency_key` 时返回 `job_accepted` 和现有状态，不能二次输入。

### 4.5 `job_accepted`

Bridge 已经接收任务并通过本地队列检查，但尚未操作窗口。`payload` 至少包含 `job_id`、`bridge_id` 和 `queue_position`。Bridge 忙于不可并发的 GUI 操作时返回 `bridge_busy`。

### 4.6 `job_approval_requested`

Master 的默认 review 流程使用此消息记录需要用户决定的任务。它也可以作为 Master 内部事件写入审计，而不要求 Bridge 重复弹窗。

`payload` 包含 `job_id`、`approval_id`、`prompt_hash`、`prompt_chars`、`target.app_profile` 和 `requested_by`。不得包含完整 prompt。

### 4.7 `job_approved`

Master 收到用户批准后发送。`payload` 包含 `job_id`、`approval_id`、`operator`、`approved_at`。Bridge 只接受与当前 job 绑定的审批 ID。

### 4.8 `job_rejected`

用户拒绝、审批过期或 Master 终止任务时发送。`payload` 包含 `job_id`、`approval_id`、`reason` 和 `error_code`。默认错误码为 `user_rejected`，Bridge 不得向 GUI 输入 prompt。

### 4.9 `job_started`

Bridge 已找到目标应用和唯一输入控件，准备执行。`payload` 包含 `job_id`、`target.app_profile`、`started_at` 和 `prompt_hash`。审计只保留摘要和长度。

### 4.10 `job_result`

Bridge 完成、失败、取消或判定不支持后发送。

```json
{
  "type": "job_result",
  "protocol_version": "1.0",
  "message_id": "uuid",
  "sent_at": 1730000060.0,
  "payload": {
    "job_id": "job-uuid",
    "status": "succeeded",
    "reply": "已完成摘要……",
    "error_code": null,
    "error_message": "",
    "reply_chars": 8,
    "reply_hash": "sha256-hex"
  }
}
```

`status` 只能是 `succeeded`、`failed`、`cancelled`、`unsupported` 或 `manual_copy_required`。`status=succeeded` 却没有非空 reply 时，Master 必须降级为 `failed` 和 `reply_not_detected`。`reply` 与 `error_message` 先脱敏再限长，错误码未知时回落到与状态匹配的安全错误码。

### 4.11 `cancel_job`

Master 或用户请求取消时发送。

```json
{"type":"cancel_job","protocol_version":"1.0","message_id":"uuid","sent_at":1730000040.0,"payload":{"job_id":"job-uuid","reason":"user_cancelled"}}
```

Bridge 先尝试停止输入、关闭本次等待并返回 `job_result`。任务已经完成时返回现有结果，任务不存在时返回 `unsupported` 或 HTTP 404。取消不是强制杀掉其他窗口，也不能影响别的账号组。

## 5. 错误码

协议统一使用以下 16 个错误码。

| 错误码 | 触发条件 | 处理建议 |
| --- | --- | --- |
| `bridge_busy` | Bridge 已有不可并发的 GUI job | 排队或稍后重试 |
| `target_app_not_running` | 目标应用未运行 | 提示用户启动应用 |
| `target_window_not_found` | 应用运行但目标窗口不存在 | 用户切换或打开目标窗口 |
| `accessibility_denied` | macOS Accessibility 未授权 | 引导用户到系统设置授权 |
| `ambiguous_input_control` | 找到多个候选输入控件 | 停止，不猜坐标 |
| `ambiguous_send_control` | 找到多个候选发送控件 | 停止，不触发发送 |
| `prompt_verification_failed` | 写入后文本校验不一致 | 不发送，保留失败审计 |
| `reply_not_detected` | 成功状态没有可验证回复 | 降级失败 |
| `reply_timeout` | 在 timeout_seconds 内没有回复 | 可由用户重新发起 |
| `user_rejected` | 用户拒绝 review | 终止该 job |
| `user_cancelled` | 用户主动取消 | 终止该 job |
| `account_busy` | 同一账号组已有 CLI 或 GUI 使用者 | 等待释放或选择其他组 |
| `duplicate_job` | 幂等键已存在 | 返回已有 job 状态 |
| `bridge_shutdown` | Bridge 主动退出或连接关闭 | 标记未完成任务为失败 |
| `unsupported` | 目标应用、控件或动作不在能力范围 | 不自动降级到脚本 |
| `manual_copy_required` | 需要用户人工复制回复 | 保留明确状态，不伪造自动结果 |

## 6. 数据库变更设计

阶段 1只定义模型，阶段 2再修改 `master/db.py`。所有时间使用 Unix 秒，列表使用 JSON，凭据不落到新增表。

### 6.1 `gui_bridges`

| 字段 | 类型 | 约束与用途 |
| --- | --- | --- |
| `bridge_id` | TEXT | 主键 |
| `host_name` | TEXT | 注册主机名 |
| `platform` | TEXT | 当前只接受 `macos` |
| `protocol_version` | TEXT | 当前为 `1.0` |
| `capabilities_json` | TEXT | 能力令牌数组 |
| `app_profiles_json` | TEXT | `chatgpt`、`codex`、`antigravity` 数组 |
| `approval_modes_json` | TEXT | `review`、`auto` 数组 |
| `status` | TEXT | `connected`、`offline`、`disabled` |
| `last_seen` | REAL | 最近心跳 |
| `connected_at` | REAL | 当前连接建立时间 |
| `created_at` | REAL | 首次注册时间 |
| `updated_at` | REAL | 最近更新 |
| `session_nonce` | TEXT | 当前连接随机值，断线后失效 |

表中不保存 Bearer Token、Cookie、API key、完整 prompt 或完整 reply。Bridge 的 loopback 连接还要经过 Master 的本机鉴权和会话 nonce 校验。

### 6.2 `gui_jobs`

| 字段 | 类型 | 约束与用途 |
| --- | --- | --- |
| `job_id` | TEXT | 主键 |
| `bridge_id` | TEXT | 外键，关联 `gui_bridges` |
| `idempotency_key` | TEXT | 与 `bridge_id` 组成唯一键 |
| `external_session_id` | TEXT | 外部会话标识，可为空 |
| `target_app_profile` | TEXT | 目标应用档案 |
| `permission_mode` | TEXT | `review` 或 `auto` |
| `requires_user_approval` | INTEGER | 0 或 1，review 必须为 1 |
| `timeout_seconds` | INTEGER | 10 到 900 |
| `account_id` | TEXT | 可为空，关联 CLI/GU​I 账号 |
| `account_group_id` | TEXT | 可为空，统一互斥键 |
| `prompt_hash` | TEXT | SHA-256，禁止保存完整 prompt |
| `prompt_chars` | INTEGER | prompt 长度 |
| `reply_hash` | TEXT | SHA-256，禁止保存完整 reply |
| `reply_chars` | INTEGER | reply 长度 |
| `status` | TEXT | `queued`、`awaiting_approval`、`accepted`、`running`、`succeeded`、`failed`、`cancelled`、`unsupported`、`manual_copy_required` |
| `error_code` | TEXT | 16 个错误码之一，可为空 |
| `error_message` | TEXT | 脱敏、限长的短消息 |
| `created_at` | REAL | 创建时间 |
| `approved_at` | REAL | 审批时间，可为空 |
| `started_at` | REAL | Bridge 开始操作时间，可为空 |
| `finished_at` | REAL | 完成时间，可为空 |
| `updated_at` | REAL | 最近状态变化 |

### 6.3 `cli_accounts.account_group_id`

在现有 `cli_accounts` 增加 `account_group_id TEXT NOT NULL DEFAULT ''` 和索引。多个 CLI 账号、GUI 账号或同一服务的不同入口只要共享登录态，就填写相同的 `account_group_id`。空组表示无法证明共享关系，仍然按 `account_id` 互斥，禁止把空值全部当作同一组。

## 7. REST 与 WebSocket 接口

所有 REST 接口沿用 Master 的 Bearer 鉴权和统一 JSON 错误格式。内部 Bridge WebSocket 只接受 loopback 对端，连接升级前检查 `is_loopback_host`。

| 方法 | 路径 | 作用 |
| --- | --- | --- |
| `GET` | `/api/gui-bridges` | 列出已注册 Bridge、能力、应用档案、心跳年龄和状态 |
| `GET` | `/api/gui-bridges/{bridge_id}` | 查询单个 Bridge，标识符脱敏 |
| `POST` | `/api/gui-jobs` | 走完整校验、幂等、账号锁和审批流程创建 job |
| `GET` | `/api/gui-jobs/{job_id}` | 返回 job 状态、错误码、长度和摘要，不返回审计中的完整隐私内容 |
| `POST` | `/api/gui-jobs/{job_id}/cancel` | 生成 `cancel_job` 并收敛状态 |
| `POST` | `/api/gui-jobs/{job_id}/approval` | body 为 `approve` 或 `reject`，绑定 review 审批 |
| `WS` | `/ws/gui-bridge` | Bridge 注册、心跳、job 派发和结果回写 |

REST 不允许客户端指定 Bridge 的任意远端地址。创建 job 时由 Master 根据 `app_profile`、在线状态和能力集选择 Bridge。

## 8. MCP 工具

Master MCP 增加四个工具。工具定义和调用都经过现有 MCP 鉴权，工具内部只能调用 Master REST 服务。

### `list_gui_bridges`

无必需参数。返回 Bridge 的 `bridge_id` 脱敏值、在线状态、支持的 app profile、approval modes、最近心跳年龄和当前 job 数量。

### `submit_gui_message`

必需参数为 `target.app_profile` 和 `prompt`。可选 `permission_mode`、`requires_user_approval`、`timeout_seconds`、`idempotency_key`、`external_session_id`、`account_id` 和 `account_group_id`。缺少 `permission_mode` 时使用 `review`。返回 `job_id`、初始状态、是否等待审批和幂等键。

### `get_gui_job_status`

必需参数为 `job_id`。返回标准状态、错误码、reply 是否存在、reply 长度和脱敏的短错误消息。完整 reply 只在经鉴权的业务响应路径返回，不进入审计日志。

### `cancel_gui_job`

必需参数为 `job_id`，可选 `reason`。只允许任务创建者或已鉴权操作员调用。工具发送 `cancel_job` 并返回最终或过渡状态。

## 9. 统一账号与账号组互斥

1. Master 在创建 GUI job 前解析 `account_id` 和 `account_group_id`。GUI 账号与 CLI 账号指向同一登录态时必须共享 `account_group_id`。
2. 在同一数据库事务中读取并获取组锁。已有 CLI 会话、GUI job 或登录流程占用相同账号或账号组时，返回 `account_busy`，不发送 prompt。
3. 账号锁包含 owner 类型、owner id、获取时间、过期时间和最后心跳。Bridge 断开或 job 终态时释放锁，异常退出由 TTL 清理。
4. CLI 现有 `_check_cli_account_lock`、`_acquire_cli_lock` 和 `_release_cli_lock` 在阶段 2统一到账号组锁服务。GUI 和 CLI 使用同一互斥源。
5. 只有目标 job 的 Bridge、Master 审批流程和原始 MCP 调用者可以读取状态。账号凭据永远不通过 GUI Bridge 协议传输。

## 10. 默认 review 审批流程

默认流程固定为以下状态迁移。

```text
submit_gui_message
  -> gui_job_created / queued
  -> gui_job_approval_requested / awaiting_approval
  -> 用户批准 -> job_approved / accepted -> job_started / running
  -> job_result succeeded | failed | cancelled | unsupported | manual_copy_required

awaiting_approval -> 用户拒绝 -> job_rejected / cancelled + user_rejected
任何未完成状态 -> 用户取消 -> cancel_job -> cancelled + user_cancelled
```

`auto` 只跳过人工审批，不跳过 Master 校验、账号组互斥、loopback 限制、控件唯一性、prompt 验证和 reply 验证。`turbo` 没有状态迁移，也没有兼容别名。

## 11. 分阶段文件变更计划

| 阶段 | 文件 | 计划 |
| --- | --- | --- |
| 阶段 1（本次） | `master/gui_bridge.py` | 纯 Python 常量、消息校验、结果归一化、脱敏、心跳和审计元数据模型 |
| 阶段 1（本次） | `tests/test_gui_bridge_protocol.py` | 协议函数、边界、错误回落和隐私保护的单元测试 |
| 阶段 1（本次） | `docs/GUI_BRIDGE_V3_DESIGN.md` | 架构、协议、安全边界、DB/API/MCP 和验收计划 |
| 阶段 2 | `master/db.py` | 新增 `gui_bridges`、`gui_jobs`，为 `cli_accounts` 增加 `account_group_id` 和索引 |
| 阶段 2 | `master/gui_bridge_service.py` | loopback WebSocket、连接生命周期、队列、幂等、审计和账号组锁 |
| 阶段 2 | `master/main.py`、`master/mcp_server.py` | REST 路由和四个 MCP 工具，接入统一鉴权与审批 |
| 阶段 3 | `native/ElysiaWorkAgent/...` | Swift Bridge 注册、心跳、Accessibility 控件识别、prompt/reply 校验和取消 |
| 阶段 4 | `tests/test_gui_bridge_service.py`、Swift 测试 | 事务并发、断线恢复、真实窗口和权限场景测试 |

本次不覆盖、回退或修改工作区已有的 6 个未提交文件。阶段 2以后也应保持这些文件的独立变更边界，提交策略由后续任务决定。

## 12. 真实 macOS 验收清单

1. 在干净的 macOS 用户会话启动 Master，确认 `/health` 使用 loopback 地址并且 WebSocket 端口没有绑定到局域网接口。
2. 编译并启动 Swift GUI Bridge，首次连接发送 `register`，Master 返回 `registered`，`gui_bridge_registered` 审计记录只含元数据。
3. 观察至少 90 秒心跳，确认 15 秒发送一次 `heartbeat`，Master 返回 `heartbeat_ack`，手工停止 Bridge 后 45 秒内标记离线。
4. 在系统设置关闭 Accessibility 权限，提交 ChatGPT.app 任务，确认返回 `accessibility_denied`，窗口没有被输入。
5. 打开目标应用但关闭目标窗口，提交任务，确认返回 `target_window_not_found`，没有触碰其他窗口。
6. 在目标窗口制造两个候选输入控件或发送控件，确认分别返回 `ambiguous_input_control` 或 `ambiguous_send_control`，没有坐标猜测。
7. 使用一段包含中英文、换行和 Unicode 的 prompt，确认 Bridge 写入后读取值与 `prompt_hash` 相符，校验失败时返回 `prompt_verification_failed`。
8. 通过默认 review 流程提交任务，确认依次出现 `gui_job_created`、`gui_job_approval_requested`、用户批准、`job_started` 和最终 `job_result`。拒绝路径必须返回 `user_rejected`。
9. 用相同 `idempotency_key` 连续提交两次，确认只有一次 GUI 输入，第二次返回 `duplicate_job` 或原任务状态。
10. 用一个 CLI 会话占用账号组时提交 GUI 任务，确认返回 `account_busy`。释放 CLI 锁后再次提交才允许执行。
11. 让目标应用返回正常文本、空文本、超时和需要人工复制的情况，分别确认 `succeeded`、`reply_not_detected`、`reply_timeout` 和 `manual_copy_required`，并确认空 reply 绝不标记成功。
12. 检查 Master、Bridge、数据库和 MCP 输出，搜索 Bearer、`sk-`、API_KEY、TOKEN、COOKIE、PASSWORD 及完整 prompt/reply，确认只出现脱敏值、摘要、长度和错误码；随后运行 `.venv/bin/pytest -q tests/test_gui_bridge_protocol.py` 并保存测试结果。
