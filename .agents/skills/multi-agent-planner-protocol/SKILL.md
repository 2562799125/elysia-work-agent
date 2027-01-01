---
name: multi-agent-planner-protocol
description: >-
  规定控制层 AI Agent 遵守多 Agent 协作分工协议（规划审查验证在控制层，
  编码修改优先通过 multi-agent-workbench MCP 委派给 mac-codex），
  并在启用双端交流（Duo）时自动同步到控制层 AI Agent 桌面端。
---

# 多 Agent 控制层协作协议（multi-agent-planner-protocol）

本 Skill 约束作为控制层的 AI Agent 桌面端（如 Antigravity、Codex 桌面端）在多 Agent 平台中协作时必须遵守的角色分工、账号互斥、双端交流自动同步与安全验收闭环。

## 1. 角色分工（核心准则）

- **控制层 AI Agent 桌面端（Planner / Reviewer / Verifier）**负责：
  - 需求拆解与架构设计；
  - 代码审查、安全审计与敏感信息检查；
  - 运行测试、构建打包与 Git 状态核对。
- **执行层 Coder（如 `mac-codex` 或指定在线 Coder 槽位）**负责：
  - 所有源代码编写、重构、配置与文档修改任务。
- **委派方式**：控制层必须优先通过 `multi-agent-workbench` MCP 工具（`run_slot_command`、`start_pipeline`、`post_pipeline_message`）将编码任务委派给 `mac-codex` 或指定的在线 Coder 槽位。
- **例外规则**：除非用户明确要求由控制层直接修改，或所有在线 Coder 槽位均不可用，或遇到执行层沙箱权限限制（例如无法创建 `.agents/` 等受限目录），禁止控制层绕过平台直接修改业务代码；发生例外时必须向用户显式说明原因。

## 2. 同账号防封互斥

- 严格遵守平台 `cli_accounts` 的 `shares_gui_account` 互斥保护规则：
  - 当某 CLI 账号与本机 GUI 桌面端共用同一账号时，不得同时并发运行 CLI 与 GUI。
  - 需要并行工作时，优先使用独立隔离目录（`profile_dir`）的备用账号，或通过 `multi-agent-workbench` MCP / `codex-mac` MCP 协调执行。

## 3. 双端交流（Duo）自动同步协议

- 只要启用或使用平台的 **「双端交流（Duo）」** 功能，必须将该 Skill 一并安装/同步到作为控制层的 AI Agent 桌面端：
  - Antigravity：`~/.gemini/config/skills/multi-agent-planner-protocol/SKILL.md`
  - Codex：`~/.codex/skills/multi-agent-planner-protocol/SKILL.md`
- 同步方式：
  - 在「双端交流」界面点击 **「打开桌面软件」**（会携带 `from_duo: true` 自动触发同步），或点击 **「同步协议 Skill」** 按钮；
  - 或直接调用主控接口 `POST /api/duo/install-protocol-skill`（支持 `{"targets": ["antigravity" | "codex" | "all"]}`），并通过 `GET /api/duo/protocol-skill` 查看安装状态。

## 4. 验收与安全闭环

- Coder 完成任务后，控制层必须依次完成：
  1. 检查 `git diff` 与 `git status`，确保仅修改任务相关文件；
  2. 运行 `pytest -q`（涉及原生客户端时执行 `swift build` 或 `native/build_app.sh`）；
  3. 确认未引入硬编码 API Key、Token、本地数据库、日志或隐私路径；
  4. 涉及**公开仓库（Private → Public）**、强制推送或删除数据等不可逆操作前，必须先获得用户的明确确认。
