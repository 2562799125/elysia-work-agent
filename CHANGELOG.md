# 更新日志（Changelog）

本文档记录 **elysia work agent**（macOS 原生版）与 **elysia mobile**（iOS 原生版）每次版本的中文更新内容，与 GitHub Releases 保持同步。

---

## v1.03（2027-01-01）· 此对话三档权限浮层版

- **macOS**：`elysia work agent v1.03`（`1.03 / build 4`）
- **iOS**：`elysia mobile v1.03`（`1.03 / build 3`）

### 新增与改进
1. **新增「此对话」三档权限模式切换器（macOS 气泡浮层 + iOS 半屏面板）**：
   - 在聊天输入区旁新增紧凑权限按钮，点击即可像桌面端一样切换当前对话权限，**不会修改全局设置**，并按对话持久化到 SQLite：
     - **请求审查（`review`，默认）**：安全/计划模式运行（`agy --mode plan`、`codex exec -s read-only`），执行敏感命令前拦截提示；
     - **自动（`auto`）**：工作区范围内自动编辑与执行安全命令（`agy --mode auto`、`codex exec -s workspace-write`）；
     - **极速（`turbo`，高风险）**：无限制自动放行所有命令（`agy --mode auto --dangerously-skip-permissions`、`codex exec --dangerously-bypass-approvals-and-sandbox`），切换前必须通过**二次确认弹窗**，开启后对话标题栏持续显示 `⚠ 极速` 警示标记；iOS 端额外触发警告触觉反馈。
   - `gemini` CLI 本机当前未提供等效放行参数，保持默认调用。
2. **修复 `agy` 无交互对话被自动拒绝的问题**：
   - 现在可按对话需要切换为「自动」或（确认后）临时切换为「极速」，无需手动去全局配置放开所有命令。
3. **版本号与软件名同步更新为 `v1.03`**（macOS `build 4`，iOS `build 3`）。
4. **新增项目根目录 `CHANGELOG.md`**：统一汇总每个版本的中文更新日志。

### 测试与安全
- 后端新增 `tests/test_permission_modes.py`（覆盖 9 组 CLI 参数映射、旧库迁移、CRUD 及请求转发），全量测试 **175 passed（33 subtests passed）**。
- 新建对话默认始终保持最安全的 **`请求审查`** 模式；所有权限切换均写入审计日志。

---

## v1.02（2027-01-01）· 双端协同重做 + 手机扫码配对版

- **macOS**：`elysia work agent v1.02`（`1.02 / build 3`）
- **iOS**：`elysia mobile v1.02`（`1.02 / build 2`）

### 新增与改进
1. **「双端交流」三栏界面彻底重做**：
   - 修复底部按钮（`发送给源端`、`派发给执行端`）被窗口裁切的问题；
   - 修复右上角 `＋` 与下拉箭头 `⌄` 错位分离，统一改为紧凑 `＋ 添加` 胶囊按钮；
   - 右栏默认展示所有在线非源端节点卡片，支持勾选开关与「全选 / 清空」，保留 `看画面` / `进终端`；
   - 左栏补全发起端实时状态卡、当前阶段/命令预览、`打开桌面软件`（支持 `antigravity` / `agy`、`codex`、`gemini`）、`看画面`、`进终端` 及最近 10 条日志；
   - 中间增加 `同步状态 / 检查改动 / 运行测试` 3 个快捷模板与空状态说明。
2. **软件名称直接包含版本号**：
   - macOS 应用名与界面标题统一显示 **`elysia work agent v1.02`**（修正菜单栏重复显示两次版本号）；
   - iOS 桌面显示名与配对页标题统一更新为 **`elysia mobile v1.02`**。
3. **macOS 设置页（`⌘,`）新增「手机配对二维码」**：
   - 基于系统内置 `CoreImage` 本地生成二维码（零第三方依赖），默认隐藏、点击后才展示；
   - 支持 iOS `elysia mobile` 扫描 1 秒完成配对，`HUB_TOKEN` 严格保持私有不落盘、不写日志。

---

## v1.01（2027-01-01）· CLI 直控融合版 + iOS 首发

- **macOS**：`elysia work agent`（`1.01 / build 2`）
- **iOS**：`elysia mobile`（`1.01 / build 1`，源码工程随 `main` 分支发布）

### 新增与改进
1. **顶层导航精简为 3 大板块**：
   - 将原「总控对话」与「CLI 终端」合并为统一的 **`CLI 直控`**，顶部精简为 **`CLI 直控 | 双端交流 | 远程桌面`**，并去掉多余的「工作区」文字标签。
2. **`CLI 直控` 内置「对话 | 终端」无缝切换**：
   - 保留左侧对话栏（新建、右键绑定工作区、`＋ 引入`、重命名、删除）；
   - 切到 **`终端`** 自动带入当前对话绑定的文件夹（不覆盖手动输入的自定义路径），无需重复选节点与工作区。
3. **修正「双端交流」文案与统一跳转入口**：
   - 明确用于跨桌面端 Agent（MCP 桌面端 / 节点通道）协同派发，所有终端入口统一跳转 `CLI 直控` 终端子模式。
4. **新增 iOS 27.3 原生 SwiftUI 仿 Orca 操控工程（`ios/ElysiaWorkAgentMobile`）**：
   - 含 `CLI 直控`（对话 + 终端 + 触觉快捷键条）、`审查`（审批 + 红绿 Diff）、`双端`、`远程`（RustDesk / Tailscale `21118`）、`AVFoundation` 二维码扫码配对与 iOS Keychain 凭据存储。

---

## v1.00（2026-12-31）· 原生 macOS 首发测试版

- **macOS**：`elysia work agent`（内部标记 `测试 v1 · 1.0.0-test.1`）

### 新增与改进
1. **全新原生 SwiftUI macOS 应用**：基于 macOS 14+ 原生 `arm64` 构建，完整替代旧版 Electron 桌面壳（已清理旧 Electron 壳及约 388 MB 缓存）。
2. **专属金色徽标图标**：生成 `1024×1024` 圆角黑底微金边 `AppIcon.icns`，完整保留轮廓。
3. **Starry White 2.0 浅色工作台**：
   - 侧边栏区分控制层（`＋ 添加 Planner`）、执行节点（`＋ 添加 Coder`）、离线设备（含 `待接入`）与最近流水线；
   - 支持 `⌘K` 命令面板、菜单栏 `MenuBarExtra`、设置窗口（`⌘,`）、右键绑定工作区及 `NSOpenPanel` 引入本地文件夹；
   - 内置双端协同、实时 PTY 终端、RustDesk / Tailscale `21118` 状态与中继/直连延迟探测。
4. **点击与刷新性能优化**：
   - 移除侧边栏双击等待延迟（单击 0ms 响应，0.35s 内双击打开详情）；
   - 增加 `chatCache` 内存缓存与代次防竞态校验；
   - 将约 1.82 MB `/api/state` 与 WebSocket `snapshot` 的 JSON 解析移出主线程；
   - `refreshAll()` 改为 6 路并发刷新并收窄 Toast 动画作用域。
5. **隐私与安全**：软件包内仅含 4 个纯净 Bundle 文件，不含 `.env`、Token、数据库或 Python 环境。
