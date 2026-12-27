# 多 Agent 自动化研发与测试工作台

这是一个支持“单机多角色协同”和“多电脑分布式扩展”的本地 Agent 工作台。Master 负责鉴权、号卡池、任务编排、任务持久化和 Web 大屏。Worker 是通用执行槽位，Planner、Coder、Reviewer 和 General 都使用同一套 WebSocket 协议。

## 目录

```text
master/
  main.py              FastAPI 主控、管理接口、WebSocket 服务
  pool.py              多供应商调度、模型探测、故障切换和 SSE 代理
  orchestrator.py      Planner → Coder → Reviewer 编排引擎
  db.py                SQLite 供应商、模型缓存、流水线、子任务、日志和审查意见
  static/index.html    原生 HTML、Tailwind CDN 和原生 JavaScript 大屏
worker/
  worker.py            通用槽位客户端
  agent_runner.py      内置 Coding/Review Agent 和外部 CLI 适配器
start_local.py         单机模式启动 Master、1 Planner、2 Coder、1 Reviewer
requirements.txt       Python 依赖
.env.example           配置示例
```

## 安装与启动

需要 Python 3.10 或更高版本。

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp -n .env.example .env
# 编辑 .env，至少修改 HUB_TOKEN
python start_local.py
```

单机脚本会启动以下槽位：

- `local-planner-1`，角色 `planner`
- `local-coder-1`，角色 `coder`
- `local-coder-2`，角色 `coder`
- `local-reviewer-1`，角色 `reviewer`

浏览器打开 `http://127.0.0.1:8000/`，在顶部输入 `HUB_TOKEN`。

也可以只启动 Master：

```bash
uvicorn master.main:app --host 0.0.0.0 --port 8000
```

## 配置

单机启动脚本和 Master 都会读取项目根目录的 `.env` 和 `master/.env`。同名配置按以下优先级取值，进程环境变量最高，其次是根目录 `.env`，最后是 `master/.env`。只保留其中一个配置文件也可以。

```dotenv
HUB_TOKEN=change-me
API_KEYS=
API_BASE_URL=https://api.openai.com
AGENT_MODEL=
HOST=0.0.0.0
PORT=8000
DB_PATH=master/data/master.db
WORKSPACE_ROOT=.
AGENT_MODE=internal
AGENT_CLI=aider
```

`API_KEYS` 和 `AGENT_MODEL` 均可留空。只需在 Master 配置 `HUB_TOKEN` 就能进入面板配置供应商。仅本机使用时建议把 `HOST` 设为 `127.0.0.1`。

## 多供应商管理

1. 在工作台顶部输入 `HUB_TOKEN`，点「保存并连接」→「供应商管理」→「新增供应商」。
2. 填写名称、Base URL、API Key、角色范围及优先级。URL 可以是 `https://api.openai.com`、`https://api.openai.com/v1` 或包含网关前缀的地址，请勿填写完整的聊天接口地址。
3. 点「测活并拉取模型」查看 `GET /v1/models` 的耗时与模型列表。首选对话或编码模型，也可从下拉框选择其他模型。上游不提供模型列表时，可直接填写准确的默认模型 ID。测速只验证模型列表接口，实际对话权限以请求结果为准。
4. 点「保存供应商」。可随时编辑、停用、启用或删除，后续请求立即生效。编辑时留空 API Key 会保留原值。更换地址需重新输入密钥，避免将已存密钥发往不同地址。

旧版用户可保留 `API_KEYS=key1,key2` 和 `API_BASE_URL`。首次迁移且供应商表为空时，每个 Key 导入为独立供应商，优先级均为 100。后续以 SQLite 为准，重启不会覆盖面板配置或恢复已删除的供应商。旧流水线记录会保留。

供应商密钥以明文保存在本机 SQLite 文件内。面板和管理接口只显示脱敏尾号，短密钥完全遮盖。请保护 `.env`、`master/data/` 和数据库备份，限制对主控的访问。向远程 Worker 提供 `HUB_TOKEN` 即可，无需分发上游密钥。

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

远程电脑只需要安装依赖并运行：

```bash
export HUB_TOKEN='与 Master 相同的密钥'
export WORKSPACE_ROOT='/Users/me/project'
python worker/worker.py \
  --master ws://master-tailnet-host:8000/ws/worker \
  --token "$HUB_TOKEN" \
  --slot-id office-coder-1 \
  --role coder \
  --workspace "$WORKSPACE_ROOT" \
  --host-name office-mac
```

通过 Tailscale 时，将 `master-tailnet-host` 替换为 Master 的 Tailscale DNS 名称或内网 IP。多个槽位可以在同一台机器上启动，只要 `slot_id` 唯一。

## Worker WebSocket 协议

连接地址为 `/ws/worker?token=<HUB_TOKEN>`，也可以使用 `Authorization: Bearer <HUB_TOKEN>`。连接后第一条消息必须是 `register`。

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

两个接口都受 `HUB_TOKEN` 保护，推荐使用 `Authorization: Bearer <HUB_TOKEN>`。供应商需要兼容 OpenAI Chat Completions 协议。仅支持 Responses API 的网关需要自行提供协议转换。

- **角色与优先级**　`role_scope` 可选 `all`、`planner`、`coder`、`reviewer`。先筛选启用、未冷却且符合角色与模型的供应商，数字越小越优先。同优先级先使用绑定对应角色的供应商，然后使用通用供应商。同条件下轮询。请求顶层的 `role` 用于本地调度，不会传给上游，`messages` 内的角色保持原样。
- **自动匹配**　内置 Agent 优先使用流水线指定的 `model`，其次使用 Worker 的 `AGENT_MODEL`。两者都留空时，Worker 通过 `GET /v1/models?role=coder` 等请求获取当前角色的可用模型。Master 会探测尚无缓存和默认模型的供应商，并按调度顺序列出默认模型和缓存模型。自动模式可在切换供应商时改用备选供应商的模型。
- **固定模型**　指定的模型会传给 Planner、Coder 和 Reviewer，切换供应商时仍保留该模型。请确保三个角色都能访问它。若各角色使用不同模型，请留空自动匹配。
- **故障切换**　收到 429、5xx 或超时后，当前供应商冷却 60 秒并尝试下一家。调用计数与冷却状态保存在 Master 进程内。SSE 只预读第一个数据块，随后逐块转发。首块到达前可以安全切换，开始输出后发生中断则结束该流并冷却对应供应商，避免重复输出。

## 安全边界

Worker 对 `workspace`、`subdir` 和文件操作执行路径规范化检查，拒绝跳出 `WORKSPACE_ROOT` 的路径。命令由 Worker 在本地执行，请只连接可信 Master，并优先通过 Tailscale ACL、反向代理和防火墙限制访问范围。

所有 HTTP 接口和两个 WebSocket 接口都校验 `HUB_TOKEN`。大屏 HTML 本身先加载，浏览器随后使用 Token 连接管理 API 和 Dashboard WebSocket。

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
| `cli:codex` | `codex exec --full-auto "<prompt>"` | Codex CLI 非交互执行 |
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
