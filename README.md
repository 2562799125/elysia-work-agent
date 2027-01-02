# 多 Agent 自动化研发与测试工作台（elysia work agent）

> **定位说明**：Experimental / Early Access —— 面向个人开发者的本地 / 私有网络（如 Tailscale）多 Agent 协同工作台。**请勿在未配置 TLS 与强密钥的情况下直接暴露到公网。** 详见 [SECURITY.md](SECURITY.md)、[LICENSE](LICENSE) 与 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

这是一个支持“单机多角色协同”和“多电脑分布式扩展”的本地 Agent 工作台。Master 负责鉴权、任务编排、CLI 账号隔离与同号互斥防封、任务持久化和 Web 大屏；Worker 是通用执行槽位，Planner、Coder、Reviewer 和 General 都使用同一套 WebSocket 协议。同时提供原生 macOS 客户端（`native/`）、iOS 配套客户端（`ios/`）与本机只读 `codex-mac` MCP 服务（`mac_mcp/`）。

## 目录

```text
master/
  main.py              FastAPI 主控、管理接口、WebSocket 服务、CLI 账号与同号互斥锁
  pool.py              多供应商调度、模型探测、故障切换和 SSE 代理
  orchestrator.py      Planner → Coder → Reviewer 编排引擎
  db.py                SQLite 供应商、CLI 账号、流水线、子任务、日志和审查意见
  static/index.html    原生 HTML + xterm.js 大屏
worker/
  worker.py            通用槽位客户端（子进程环境脱敏隔离）
  agent_runner.py      内置 Coding/Review Agent 和外部 CLI 适配器
mac_mcp/
  codex_mac_server.py  本机 loopback 只读 codex-mac MCP 服务端（HMAC 会话防重启断链）
mac_gui_bridge/
  Sources/             Swift macOS GUI Bridge（AgentGuiBridgeCore + 可见审批窗口 App）
  Tests/               FakeAccessibilityProvider 单元测试（10/10）
docs/
  GUI_BRIDGE_V3_DESIGN.md  v3.00 架构、协议、安全边界与分阶段计划
  MACOS_ACCEPTANCE_V3.md   v3.00 自动化已验证项与 12 步实机验收清单
scripts/
  start_gui_bridge.sh / stop_gui_bridge.sh  GUI Bridge 启停脚本（PID 管理）
native/
  ElysiaWorkAgent/     macOS 14+ 原生 SwiftUI 客户端（elysia work agent）
ios/
  ElysiaWorkAgentMobile/ iOS 原生 SwiftUI 配套操控端（elysia mobile）
start_local.py         单机模式启动 Master、可选 codex-mac MCP 和 3 个本机 Worker
requirements.txt       Python 依赖
.env.example           配置示例（默认仅监听 127.0.0.1）
```

## 安装与启动

需要 Python 3.10 或更高版本。

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp -n .env.example .env
# 生成强随机 HUB_TOKEN 写入 .env（例如：openssl rand -hex 24）
python start_local.py
```

单机脚本会启动以下 **3 个本机槽位**（如未安装对应 CLI，可在面板或 `.env` 中切换为 `api` 纯接口模式）：

- `mac-codex`，角色 `coder`，默认后端 `cli:codex`（需本机安装并登录 `codex` CLI）
- `mac-antigravity`，角色 `planner`，默认后端 `cli:agy`（需本机安装并登录 `agy` CLI）
- `mac-gemini`，角色 `reviewer`，仅在本机真实检测到 Gemini CLI（使用 `cli:gemini`）或 `~/Applications/Gemini.app` / `/Applications/Gemini.app`（使用 `api`）时启动；未检测到时会跳过该节点

如同时在 `.env` 中配置了 `CODEX_MAC_TOKEN`，`start_local.py` 还会启动仅监听 `127.0.0.1:24782` 的只读 `codex-mac` MCP 服务（保留用户 `~/.codex/config.toml` 的模型与 provider 配置，同时通过 `-c mcp_servers={}`、禁用 shell/subagents/web-search 保持只读安全边界）。

浏览器打开 `http://127.0.0.1:8000/`，在顶部输入 `HUB_TOKEN`。

也可以只启动 Master：

```bash
uvicorn master.main:app --host 127.0.0.1 --port 8000
```

> **远程接入提示**：如需连接跨机器 Worker 或 iPhone 配套端，请显式将 `HOST` 设为 `0.0.0.0` 或你的 Tailscale IP，并确保 `HUB_TOKEN` 为高强度随机值（`start_local.py` 会拒绝在非本机地址上使用 `change-me` 等弱占位密钥）。

## 配置

单机启动脚本和 Master 都会读取项目根目录的 `.env` 和 `master/.env`。同名配置按以下优先级取值，进程环境变量最高，其次是根目录 `.env`，最后是 `master/.env`。只保留其中一个配置文件也可以。

```dotenv
HUB_TOKEN=
API_KEYS=
API_BASE_URL=https://api.openai.com
AGENT_MODEL=
HOST=127.0.0.1
PORT=8000
DB_PATH=master/data/master.db
WORKSPACE_ROOT=.
AGENT_MODE=internal
AGENT_CLI=aider
```

`API_KEYS` 和 `AGENT_MODEL` 均可留空。只需配置随机 `HUB_TOKEN` 就能进入面板或 macOS 客户端「设置 → 账号配置」管理本地 CLI 账号与 API。

## v3.00 更新原因：受控本机 GUI Bridge（接入 ChatGPT.app / Codex.app / Antigravity.app）

### 为什么要做这次更新？
- 此前平台中的 `mcp:codex-mac`（及 `multi-agent-workbench` 派发）底层调用的都是 `codex exec` **CLI**，既不能把指令直接发进桌面端聊天窗口，也不方便在桌面端实时查看会话记录；之前将 `mcp:codex-mac` 显示为 `mac-codex-gui` 也容易引起误解。
- 从 **v3.00** 开始：
  1. **如实正名 CLI 通道**：`mcp:codex-mac` 修正为 `mac-codex-cli`（徽标 `CLI·MCP`），并移除 `codex_mac_server.py` 的 `--ephemeral`，让会话落盘保存以便追溯和 `codex resume`。
  2. **新增受控本机 GUI Bridge（`mac_gui_bridge/`）**：采用 `Antigravity → Master MCP → 仅 loopback WebSocket (/ws/gui-bridge) → Swift GUI Bridge → macOS Accessibility API → 桌面端窗口 → 回写 Master` 的安全链路，严禁上游 Agent 直接运行 `osascript` / `cliclick` / `pyautogui` 或坐标点击主控。

### 核心安全约束
- **仅限 loopback**：`/ws/gui-bridge` 拒绝任何非 `127.0.0.1` / `localhost` / `::1` 连接（`4403`），并以 `HUB_TOKEN` 鉴权（`4401`）。
- **默认 `review` 审批模式**：发送前必须在可见 SwiftUI 窗口点击「批准发送」/「拒绝」/「取消任务」；严禁开放 `turbo`。
- **可验证控件与防伪造成功**：输入框/发送按钮不唯一时返回 `ambiguous_input_control` / `ambiguous_send_control`；填入后必须回读校验（失败返回 `prompt_verification_failed`）；空回复或无法可靠读取时必须返回 `reply_not_detected` / `manual_copy_required` / `unsupported`，绝不伪造成功。
- **统一账号组互斥**：`cli_accounts` 新增 `account_group_id`，与 GUI Bridge 共享租约锁（CLI 运行中拒绝 GUI 返回 `409 account_busy`，反之亦然），重启与断线自动收敛并释放锁。
- **Master MCP 新增 4 个工具**：`list_gui_bridges`、`submit_gui_message`、`get_gui_job_status`、`cancel_gui_job`。
- **审计脱敏**：仅保存哈希、长度、状态和错误码，不记录 Token、Cookie、API Key 或完整 prompt/回复。

### 快速启动 GUI Bridge 与实机验收
```bash
cp -n mac_gui_bridge/config.example.json mac_gui_bridge/config.json
# 编辑 config.json（切勿提交真实 Token）
swift build -c release --package-path mac_gui_bridge
./scripts/start_gui_bridge.sh
# 停止
./scripts/stop_gui_bridge.sh
```
详见 [docs/GUI_BRIDGE_V3_DESIGN.md](docs/GUI_BRIDGE_V3_DESIGN.md)、[mac_gui_bridge/README.md](mac_gui_bridge/README.md) 与 [docs/MACOS_ACCEPTANCE_V3.md](docs/MACOS_ACCEPTANCE_V3.md)（真实桌面端验收需在「系统设置 → 隐私与安全性 → 辅助功能」授权后按 12 步清单完成）。

## 本地 CLI 多账号与同号互斥防封（v1.04）

在 macOS 原生端左下角 **「设置（`⌘,`）→ 账号配置」** 中：
1. **本地 CLI 订阅账号**：支持为 `agy` / `codex` / `claude` / `gemini` / `codebuddy` 添加多套独立隔离配置目录（`~/.elysia-profiles/<platform>/...`）的账号卡片，卡片展示登录状态、累计调用/失败次数与互斥锁状态，支持一键终端登录、切换启用与删除。
2. **同号 GUI/CLI 互斥保护**：开启「同号 GUI 互斥保护」后，若检测到本机对应桌面端（如 `Antigravity`、`Codex`）正在运行，平台会阻止启动该账号 CLI 并提供一键关闭桌面端；反之 CLI 运行期间也会阻止从平台打开同号桌面端（返回 `409`）。使用独立隔离目录的备用账号不受限制。
3. **API 添加**：同一页签内提供简洁 API 添加、测活与启停列表，无需单独维护号卡池大盘。

## 隐私与安全边界

- Worker 在执行 shell/agent 任务时，会对 `WORKSPACE_ROOT` 做路径校验，但**不提供操作系统级容器/VM 沙箱**；仅建议在受控目录和可信任务下使用。
- 模型调用会将任务涉及的代码片段/提示词发送至你配置的上游模型服务商或本地 CLI 登录账号。
- `.env`、`master/data/`、SQLite 数据库及日志已加入 `.gitignore`，严禁提交至公开仓库。

## 多供应商管理

1. 在工作台顶部输入 `HUB_TOKEN`，点「保存并连接」→「供应商管理」→「新增供应商」。
2. 填写名称、Base URL、API Key、角色范围及优先级。URL 可以是 `https://api.openai.com`、`https://api.openai.com/v1` 或包含网关前缀的地址，请勿填写完整的聊天接口地址。
3. 点「测活并拉取模型」查看 `GET /v1/models` 的耗时与模型列表。首选对话或编码模型，也可从下拉框选择其他模型。上游不提供模型列表时，可直接填写准确的默认模型 ID。测速只验证模型列表接口，实际对话权限以请求结果为准。
4. 点「保存供应商」。可随时编辑、停用、启用或删除，后续请求立即生效。编辑时留空 API Key 会保留原值。更换地址需重新输入密钥，避免将已存密钥发往不同地址。

旧版用户可保留 `API_KEYS=key1,key2` 和 `API_BASE_URL`。首次迁移且供应商表为空时，每个 Key 导入为独立供应商，优先级均为 100。后续以 SQLite 为准，重启不会覆盖面板配置或恢复已删除的供应商。旧流水线记录会保留。

供应商密钥以明文保存在本机 SQLite 文件内。面板和管理接口只显示脱敏尾号，短密钥完全遮盖。请保护 `.env`、`master/data/` 和数据库备份，限制对主控的访问。建议给每个远程 Worker 单独签发设备 Token，无需分发管理密钥或上游密钥。

管理 API 包括：

- `GET /api/providers`
- `GET /api/providers/{id}`
- `POST /api/providers`
- `PUT/PATCH /api/providers/{id}`
- `DELETE /api/providers/{id}`
- `POST /api/providers/{id}/toggle`
- `POST /api/providers/probe`，请求 `{base_url, api_key}` 或 `{provider_id}`，返回延迟和模型列表

创建与编辑支持 `name`、`base_url`、`api_key`、`default_model`、`models`（字符串数组）、`role_scope`、`priority` 和 `enabled`。使用 `provider_id` 测试已保存的配置时会更新模型缓存。使用新地址或新密钥测速仅返回预览，保存时再提交 `models`。启停接口可传 `{"enabled": false}`，传空对象会翻转当前状态。

## 单机与多机切换

单机模式通过 `start_local.py` 启动多个独立 Worker 进程。每个 Worker 拥有独立 `slot_id`、角色和连接，任务分配方式与远程 Worker 相同。

在 Master 上使用管理凭据预先绑定设备和槽位。以下请求返回的 `token` 只显示一次，Master 仅保存 SHA-256 摘要。已有设备可省略请求体来轮换密钥。

```bash
curl -X POST http://127.0.0.1:8000/api/devices/office-coder-1/token \
  -H "Authorization: Bearer $HUB_TOKEN" -H 'Content-Type: application/json' \
  -d '{"slot_id":"office-coder-1"}'
```

在远程电脑上安装依赖，通过安全渠道设置环境变量 `DEVICE_TOKEN` 后运行以下命令。设备 ID 默认等于槽位 ID，也可用 `DEVICE_ID` 或 `--device-id` 指定。

```bash
export WORKSPACE_ROOT='/Users/me/project'
python worker/worker.py \
  --master ws://master-tailnet-host:8000/ws/worker \
  --slot-id office-coder-1 \
  --role coder \
  --workspace "$WORKSPACE_ROOT" \
  --host-name office-mac
```

通过 Tailscale 时，将 `master-tailnet-host` 替换为 Master 的 Tailscale DNS 名称或内网 IP。多个槽位可以在同一台机器上启动，只要 `slot_id` 唯一。

## Worker WebSocket 协议

连接地址为 `/ws/worker`，推荐使用 `Authorization: Bearer <DEVICE_TOKEN>`。旧版仍可使用全局 `HUB_TOKEN`。连接后第一条消息必须是 `register`。

Worker 注册：

```json
{
  "type": "register",
  "slot_id": "office-coder-1",
  "host_name": "office-mac",
  "role": "coder",
  "workspace": "/Users/me/project",
  "status": "idle"
}
```

Master 返回：

```json
{"type":"registered","slot_id":"office-coder-1"}
```

心跳：

```json
{"type":"heartbeat","slot_id":"office-coder-1","status":"idle"}
```

Worker 日志：

```json
{
  "type": "log",
  "slot_id": "office-coder-1",
  "task_id": "task-id",
  "stream": "stdout",
  "line": "pytest: 12 passed"
}
```

任务结束：

```json
{
  "type": "task_done",
  "slot_id": "office-coder-1",
  "task_id": "task-id",
  "exit_code": 0,
  "status": "succeeded"
}
```

Master 下发任务：

```json
{
  "type": "run_task",
  "task_id": "task-id",
  "subdir": "backend",
  "command": "pytest -q",
  "phase": "coding"
}
```

Master 终止任务：

```json
{"type":"kill_task","task_id":"task-id"}
```

编排器下发给 Planner、Coder 或 Reviewer 时，`run_task` 还会包含 `mode: "agent"`、`role` 和结构化 `payload`。Worker 应调用 `agent_runner.py`，并在 `task_done.result` 中回传 Planner 的 `subtasks`、Coder 的 `diff`/`test_output` 或 Reviewer 的 `decision`/`feedback`。

示例：

```json
{
  "type": "run_task",
  "task_id": "pipeline-sub-1-coder-ab12",
  "mode": "agent",
  "role": "coder",
  "subdir": "/Users/me/project",
  "payload": {
    "kind": "coder",
    "pipeline_id": "pipeline-id",
    "model": "",
    "test_command": "pytest -q",
    "subtask": {"title": "补充订单测试", "files": ["tests/test_order.py"]}
  }
}
```

Worker 断线后 Master 会把槽位标记为 `offline`。Worker 客户端会自动重连，并重新发送注册信息。

## 协同流水线

大屏通过 `POST /api/pipelines` 创建流水线：

```json
{
  "description": "为订单模块增加批量导入并补充测试",
  "repo_path": "/Users/me/project",
  "test_command": "pytest -q",
  "max_rounds": 3,
  "model": ""
}
```

编排流程如下：

1. Planner 从空闲 `planner` 槽位中选择一个，生成结构化子任务。
2. Coder 子任务按照冲突关系分配给空闲 `coder` 槽位，并使用隔离目录或 worktree。
3. Coder 返回改动和真实测试输出。
4. Reviewer 收到原始需求、差异和测试输出。
5. Reviewer 输出 `PASS` 时子任务完成。
6. Reviewer 输出 `REJECT` 时，意见会写入 SQLite，并发送给原 Coder 继续修改。
7. 超过 `max_rounds` 后，该子任务标记为失败，流水线保留全部日志和审查记录。

主要管理接口包括：

- `GET /api/state`，槽位、号卡池和流水线快照
- `GET /api/pool`，Key 状态
- `GET /api/pipelines`，流水线历史
- `GET /api/pipelines/{pipeline_id}`，流水线详情、子任务、日志和审查意见
- `POST /api/pipelines`，创建协同流水线
- `POST /api/tasks`，向单个槽位下发命令
- `POST /api/slots/{slot_id}/kill`，终止槽位任务

## API 号卡池

Master 提供：

- `POST /v1/chat/completions`
- `GET /v1/models`

两个接口都接受活跃设备的独立 Token 或 `HUB_TOKEN`。供应商需要兼容 OpenAI Chat Completions 协议。仅支持 Responses API 的网关需要自行提供协议转换。

- **角色与优先级**　`role_scope` 可选 `all`、`planner`、`coder`、`reviewer`。先筛选启用、未冷却且符合角色与模型的供应商，数字越小越优先。同优先级先使用绑定对应角色的供应商，然后使用通用供应商。同条件下轮询。请求顶层的 `role` 用于本地调度，不会传给上游，`messages` 内的角色保持原样。
- **自动匹配**　内置 Agent 优先使用流水线指定的 `model`，其次使用 Worker 的 `AGENT_MODEL`。两者都留空时，Worker 通过 `GET /v1/models?role=coder` 等请求获取当前角色的可用模型。Master 会探测尚无缓存和默认模型的供应商，并按调度顺序列出默认模型和缓存模型。自动模式可在切换供应商时改用备选供应商的模型。
- **固定模型**　指定的模型会传给 Planner、Coder 和 Reviewer，切换供应商时仍保留该模型。请确保三个角色都能访问它。若各角色使用不同模型，请留空自动匹配。
- **故障切换**　收到 429、5xx 或超时后，当前供应商冷却 60 秒并尝试下一家。调用计数与冷却状态保存在 Master 进程内。SSE 只预读第一个数据块，随后逐块转发。首块到达前可以安全切换，开始输出后发生中断则结束该流并冷却对应供应商，避免重复输出。

## 安全边界

Worker 对 `workspace`、`subdir` 和文件操作执行路径规范化检查，拒绝跳出 `WORKSPACE_ROOT` 的路径。命令由 Worker 在本地执行，请只连接可信 Master，并优先通过 Tailscale ACL、反向代理和防火墙限制访问范围。

管理 API 和 Dashboard WebSocket 要求全局 `HUB_TOKEN`。持有它的旧版 Worker 可自动注册新身份，因此迁移后请轮换全局密钥，并从远程机器移除旧密钥。

- `GET /api/devices` 和 `GET /api/devices/{device_id}` 查询设备。向设备路径追加 `/disable`、`/revoke`、`/approve` 或 `/restart-worker` 并发送 POST，即可禁用、吊销、重新启用或请求空闲 Worker 重启。禁用和吊销都会断开连接、取消待审批命令。吊销还会清除凭据，重新启用后需重新签发。
- 高风险手动命令返回 HTTP 202。通过 `GET /api/approvals` 查看待办，向 `POST /api/approvals/{approval_id}` 提交 `{"decision":"approve"}` 批准或 `{"decision":"reject"}` 拒绝。待办仅保存在内存中，Master 重启后需重新提交。规则按命令文本识别风险，无法覆盖所有脚本和动态构造的命令。
- `GET /api/audit` 可组合使用 `device_id`、`slot_id`、`task_id` 和 `limit`（1 至 1000）。记录按最新优先返回。命令和审批意见会写入数据库，请勿在其中填写密钥。

## 验证建议

```bash
python -m py_compile master/*.py worker/*.py start_local.py
python -m unittest discover -s tests -v
python -c "import master.main; import worker.worker; import worker.agent_runner; print('imports ok')"
```

首次接入远程 Worker 时，先确认：

1. Master 的端口可以通过 Tailscale 访问。
2. Worker 的 `WORKSPACE_ROOT` 指向正确仓库。
3. `slot_id` 不重复。
4. Worker 注册后在大屏显示为 `idle`。
5. 先下发只读测试命令，再启用编码 Agent。

## Agent 平台适配器

每个 Worker 槽位可以独立选择 Agent 后端。注册信息中的 `agent_backend` 会显示在大屏，也可以通过槽位卡片下拉框即时切换。流水线表单中的全局后端选择会作为 Planner、Coder 和 Reviewer 的默认值，留空时沿用每个槽位自己的设置。

内置后端及其调用方式如下。

| 后端 ID | 本地命令 | 说明 |
| --- | --- | --- |
| `api` | Master `/v1/chat/completions` | 内置读、写、运行测试工具循环 |
| `cli:codebuddy` | `codebuddy -p "<prompt>" --permission-mode acceptEdits` | WorkBuddy / CodeBuddy |
| `cli:codex` | `codex exec -s workspace-write "<prompt>"` | Codex CLI 非交互执行 |
| `cli:claude` | `claude -p "<prompt>" --dangerously-skip-permissions` | Claude Code |
| `cli:gemini` | `gemini -p "<prompt>"` | Gemini CLI 非交互模式 |
| `cli:aider` | `aider --yes --message "<prompt>"` | Aider |

使用 CLI 后端前，请在对应 Worker 的操作系统中安装并登录相应 CLI，并确保可执行文件在 `PATH` 中。Worker 会以 UTF-8 读取输出，遇到无法解码的字节时回退到 GBK。Windows 命令参数使用 `subprocess.list2cmdline` 组装，Unix 使用 shell 安全转义。CLI 结束后，Worker 会自动执行流水线的 `test_command`，并将 Agent 输出、测试输出和 `git diff` 回传 Master。

Worker 也可以通过环境变量设置默认后端。

```dotenv
AGENT_BACKEND=cli:codex
# 兼容旧配置。AGENT_BACKEND 优先。
AGENT_MODE=cli
AGENT_CLI=codex
```

## 控制安装包与自动加载

后续新增控制器建议使用 Worker 插件包。插件安装在目标 Worker 机器上，Master 不需要安装同一份包。Worker 在启动和每次重新连接 Master 时扫描插件目录，加载成功后把后端能力随注册消息上报。Master 会把能力加入面板选项，并只把选中的插件后端路由到声明过该能力的 Worker。

默认目录是 `worker/plugins/`。也可以通过 `AGENT_PLUGIN_DIR` 指定一个目录，或通过 `AGENT_PLUGIN_DIRS` 使用操作系统路径分隔符配置多个目录。插件包只需要包含 `agent_plugin.json`，示例格式如下。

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

支持的参数占位符为 `{prompt}` 和 `{test_command}`。安装目录或 ZIP 包可以使用下面的命令。安装过程采用临时目录和原子替换，只改插件目录，不覆盖核心 Worker 文件。

```bash
python -m worker.plugin_loader install /path/to/my-control.zip
```

也可以把 ZIP 直接放入插件目录。Worker 启动或重连时会先校验并原子展开 ZIP，再加载其中的 `agent_plugin.json`。

一个插件的清单错误或重复后端会记录在该 Worker 的插件状态中。可执行文件缺失会让对应任务失败，并保留其他控制器、其他 Worker 和 Master 进程的运行。插件控制器以 Worker 账号启动为独立子进程，并沿用该 Worker 的工作区安全边界。

默认使用声明式插件清单。需要编写 Python entry point 的扩展必须显式设置 `AGENT_ENABLE_PYTHON_PLUGINS=1`，并建议同时配置 `AGENT_PLUGIN_ALLOWLIST`。Python entry point 拥有进程内代码执行能力，适合受信任的内部包。

这套机制解决了控制器的发现、能力上报、选择和路由。当前仍需要补充包签名校验、版本回滚、资源配额和安装审批，生产环境中应把这些列入上线门禁。

## 与成熟 Agent 控制平台的差距

当前项目更接近本地多 Worker 的控制面和研发工作台。它已经具备多角色编排、远程槽位、供应商池、人工审批、工作目录隔离、MCP Bridge 和基础运行日志。和 Dify、Coze、LangGraph Platform、n8n 以及 Microsoft/Azure AI Foundry 体系相比，主要差距集中在下面几层。

| 能力层 | 当前平台 | 成熟平台通常提供的能力 | 优先级 |
| --- | --- | --- | --- |
| 控制器扩展 | 固定后端注册，现已增加声明式 Worker 插件包 | 插件市场、依赖管理、版本兼容、签名、灰度和回滚 | P0 |
| 执行可靠性 | 流水线和槽位状态部分驻留内存，SQLite 保存历史 | 持久队列、断点恢复、幂等、重试策略、超时和租约 | P0 |
| 权限治理 | 单个 `HUB_TOKEN`，审批由同一控制入口处理 | 用户、角色、项目空间、细粒度权限、审计日志和密钥托管 | P0 |
| 执行安全 | Worker 可执行 shell 命令，路径有检查 | 容器或沙箱、网络和文件权限、CPU/内存/时间配额、策略引擎 | P0 |
| 观测能力 | 实时日志、流水线详情和基础供应商状态 | 指标、Trace、成本、Token、失败分类、告警和历史查询 | P1 |
| 工作流能力 | Planner → Coder → Reviewer 的固定流程 | 可视化 DAG、条件分支、循环、检查点、人工节点和工作流版本 | P1 |
| 模型治理 | 多供应商轮询、冷却和角色范围 | 模型路由策略、预算、配额、缓存、评测和质量门禁 | P1 |
| 数据与知识 | 主要围绕代码仓库和任务目录 | 知识库、检索、数据连接器、数据权限和索引生命周期 | P1 |
| 发布运维 | 单 Master、单机或 Tailscale Worker、SQLite | 多副本、队列服务、滚动升级、备份恢复和健康探针 | P1 |
| Agent 质量 | 有基础 Planner、Coder、Reviewer 结果约定 | 评测集、回归测试、提示词版本、轨迹分析和质量对比 | P1 |
| 控制台体验 | 原生网页、槽位卡片、审批收件箱和原始日志 | 多项目导航、搜索筛选、运行重放、配置版本和运维告警 | P2 |

建议的建设顺序是先做持久任务队列和重启恢复，再做身份权限与审计，随后把 shell 执行迁移到沙箱并增加资源限制。插件包签名、兼容性检查和回滚应与这几项并行推进。完成这些后，平台才适合从个人研发工作台进入团队共享或生产控制面。

## 人工审批与 Needs You

在流水线表单勾选“执行前需人工确认”，Planner 生成的每个子任务会先停在 `waiting_approval`。编排器还会拦截 `git push`、`git reset --hard`、`rm -rf`、`sudo`、数据库删除、格式化、关机和重启等敏感操作。Reviewer 连续打回接近 `max_rounds` 时也会把下一次重修置顶等待确认。

大屏顶部的 Needs You 收件箱会显示审批原因、截断后的 `git diff` 摘要和测试输出。批准后恢复调度，打回重修会把附加意见传给 Coder，终止会将子任务和流水线标记为失败。浏览器允许通知时，收到新的 `approval_required` 事件会弹出桌面通知。

审批 HTTP 接口如下。

```text
GET  /api/approvals
POST /api/approvals/{subtask_id}
     {"decision":"approve|rework|terminate", "feedback":"可选意见"}
```

审批也支持 Dashboard WebSocket 消息。

```json
{"type":"resolve_approval","subtask_id":"...","decision":"rework","feedback":"请补充回归测试"}
```

## 结构化 Transcript

槽位卡片和流水线详情都提供“结构化视图”和“原始终端”切换。结构化视图按 `[规划]`、`[读/写文件]`、`[运行测试]`、`[AI 审查结论]` 等阶段整理日志，原始终端仍保留逐行输出，便于排查 CLI 或测试进程的完整上下文。

## Gemini OpenAI 兼容端点

Google Gemini 官方 OpenAI 兼容地址可以直接作为供应商 Base URL 保存。

```text
https://generativelanguage.googleapis.com/v1beta/openai
```

号卡池会将其请求拼接为 `/chat/completions` 和 `/models`，不会重复追加 `/v1`。普通供应商仍可填写 `https://api.openai.com` 或 `https://api.openai.com/v1`。建议把 Gemini 供应商的 `role_scope` 绑定为 `planner` 或 `reviewer`，并通过“测活并拉取模型”确认模型列表。

## Antigravity / MCP 外部总控

`master/mcp_server.py` 是一个无额外 SDK 依赖的 stdio MCP Bridge。它支持标准 `Content-Length` 帧，也支持换行 JSON 调试输入。Bridge 通过 `MASTER_HTTP_URL` 和 `HUB_TOKEN` 调用 Master，暴露以下工具。

- `list_slots()` 查看所有槽位、最近日志和待审批项
- `run_slot_command(slot_id, command, subdir)` 下发单条命令
- `start_pipeline(requirement, repo_path, test_command, target_slots, model, agent_backend, require_approval)` 发起流水线
- `get_pipeline_status(pipeline_id)` 查看子任务、测试、审查和日志
- `resolve_approval(subtask_id, decision, feedback)` 处理人工审批

在 Antigravity 或其他 MCP 客户端的配置中加入本地脚本路径。下面的例子适用于 macOS 和 Linux，Windows 请将 `python` 和脚本路径替换为对应路径。

```json
{
  "mcpServers": {
    "multi-agent-workbench": {
      "command": "python",
      "args": [
        "/Users/你的用户名/Desktop/多agent用户平台/master/mcp_server.py"
      ],
      "env": {
        "MASTER_HTTP_URL": "http://127.0.0.1:8000",
        "HUB_TOKEN": "与 .env 相同的密钥"
      }
    }
  }
}
```

启动 Master 后再启动 MCP 客户端。若需要调试协议，可以直接运行 `python master/mcp_server.py`，向标准输入写入带 `Content-Length` 的 JSON-RPC 请求。MCP 进程不会把上游 API Key 返回给客户端。

## 控制层协议 Skill 与双端交流自动同步（multi-agent-planner-protocol）

`multi-agent-planner-protocol` 规定控制层负责 Planner、Reviewer 和 Verifier，编码修改优先委派给 mac-codex 或在线 Coder，并要求遵守 CLI 与 GUI 同账号互斥、测试验收和安全审查。启用双端交流（Duo）后，可在双端交流界面点击“同步协议 Skill”，或点击“打开桌面软件”触发控制层 Skill 自动同步。主控 API 为 `GET /api/duo/protocol-skill` 和 `POST /api/duo/install-protocol-skill`，分别用于查看状态和安装到 Antigravity、Codex 控制层桌面端。
