# 多 Agent 自动化研发与测试工作台

这是一个支持“单机多角色协同”和“多电脑分布式扩展”的本地 Agent 工作台。Master 负责鉴权、号卡池、任务编排、任务持久化和 Web 大屏。Worker 是通用执行槽位，Planner、Coder、Reviewer 和 General 都使用同一套 WebSocket 协议。

## 目录

```text
master/
  main.py              FastAPI 主控、管理接口、WebSocket 服务
  pool.py              OpenAI/Codex 兼容 API Key 轮询和 SSE 代理
  orchestrator.py      Planner → Coder → Reviewer 编排引擎
  db.py                SQLite 流水线、子任务、日志和审查意见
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
API_KEYS=sk-key-1,sk-key-2
API_BASE_URL=https://api.openai.com
HOST=0.0.0.0
PORT=8000
DB_PATH=master/data/master.db
WORKSPACE_ROOT=.
AGENT_MODE=internal
AGENT_CLI=aider
```

`API_BASE_URL` 需要是 OpenAI 兼容 API 根地址。请求会发送到 `${API_BASE_URL}/v1/chat/completions` 和 `${API_BASE_URL}/v1/models`。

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
  "max_rounds": 3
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

两个接口都受 `HUB_TOKEN` 保护。Key 采用并发安全的轮询选择。某个 Key 返回 `429` 或 `5xx` 时会冷却 60 秒并切换其他 Key。`stream: true` 会使用 SSE 原始字节流透传，不等待完整响应。

## 安全边界

Worker 对 `workspace`、`subdir` 和文件操作执行路径规范化检查，拒绝跳出 `WORKSPACE_ROOT` 的路径。命令由 Worker 在本地执行，请只连接可信 Master，并优先通过 Tailscale ACL、反向代理和防火墙限制访问范围。

所有 HTTP 接口和两个 WebSocket 接口都校验 `HUB_TOKEN`。大屏 HTML 本身先加载，浏览器随后使用 Token 连接管理 API 和 Dashboard WebSocket。

## 验证建议

```bash
python -m py_compile master/*.py worker/*.py start_local.py
python -c "import master.main; import worker.worker; import worker.agent_runner; print('imports ok')"
```

首次接入远程 Worker 时，先确认：

1. Master 的端口可以通过 Tailscale 访问。
2. Worker 的 `WORKSPACE_ROOT` 指向正确仓库。
3. `slot_id` 不重复。
4. Worker 注册后在大屏显示为 `idle`。
5. 先下发只读测试命令，再启用编码 Agent。
