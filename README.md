# Antigravity Change Audit (`agy-change-audit`)

一个零外部依赖（纯 Python 3 标准库）的 **Google Antigravity 全局审计插件**，自动记录 Antigravity（包含所有主对话与派生子代理）对你电脑所做的一切改动，并提供本地 Web 可视化审计面板、历史会话补录、命令行 CLI 与多格式审计报告导出。

## 核心能力

- **全生命周期自动采集（Antigravity Hooks）**：
  - 挂接 `SessionStart`、`PreToolUse`、`PostToolUse`、`Stop` 四个生命周期事件，覆盖 Antigravity App / CLI / IDE。
  - `PreToolUse` 严格输出标准透传 `{"decision": "allow"}`，**绝不绕过**你的原有权限审批策略，异常时 fail-open，不会阻塞正常开发。
  - 自动通过 `rootConversationId` 归并主会话及其子代理操作。
- **文件与命令深度审计**：
  - **文件写入 / 编辑 / 删除**：记录目标路径、动作类型、字节变化、SHA-256 摘要、`edit_file` Unified Diff 预览，自动标注是否位于工作区外（`outside_workspace`）或配置目录（`config_change`）。
  - **终端命令 (`run_command`)**：记录完整命令、工作目录、退出码、输出预览，自动识别破坏性命令、注册表/系统配置命令、Git 写入、包管理安装、网络请求与纯只读查询。
- **终端命令前后副作用追踪**：
  - 每次 `run_command` 前后做极速轻量快照比对，自动捕获：
    - 工作区与 Git 仓库内的新建 / 修改 / 删除文件
    - 命令行中显式引用的工作区外路径变化
    - Windows 用户环境变量变化（`HKCU\Environment`，含 `TOKEN/SECRET/KEY/PASSWORD` 的键自动脱敏）
    - Windows 开机启动项变化（`HKCU\...\Run`、`RunOnce` 与用户 Startup 文件夹）
    - Antigravity 全局配置目录（`~/.gemini/config`）变化
    - Python 包安装 / 卸载 / 更新（涉及 `pip`/`conda`/`uv` 时快速比对 `*.dist-info`）
- **历史会话一键补录**：
  - 扫描 `~/.gemini/antigravity/brain/*/transcript.jsonl`（及 CLI / IDE 目录），幂等导入过往对话记录，并与实时 Hook 自动去重。
- **零依赖本地 Web 可视化审计面板**：
  - 默认仅绑定 `127.0.0.1:18765`，纯离线运行（无外部 CDN），提供深浅色主题、5 秒实时刷新、每日改动趋势图、分类分布、时间线 / 受影响文件 / 系统副作用 / 会话 4 视图、滑出详情抽屉，以及 Markdown / CSV / JSON 一键导出。
- **内置 Antigravity Skill (`audit-changes`)**：
  - 安装后可直接向 Antigravity 提问：“*查看反重力最近对我电脑做了哪些改动*”、“*打开改动审计面板*”或“*导出今天的审计报告*”。

## 环境要求

- Python 3.10+（仅使用标准库：`sqlite3`, `http.server`, `difflib`, `winreg` 等，无需 `pip install` 任何依赖）
- Google Antigravity（App / CLI / IDE）

## 快速安装

### Windows (PowerShell)

```powershell
git clone https://github.com/marjseabaughoda-coder/agy-change-audit.git
cd agy-change-audit
powershell -ExecutionPolicy Bypass -File .\install.ps1
```

### macOS / Linux

```bash
git clone https://github.com/marjseabaughoda-coder/agy-change-audit.git
cd agy-change-audit
sh ./install.sh
```

安装完成后插件会自动被 Antigravity 发现并启用，你可以在 Antigravity 客户端的 **Plugins / Customizations** 页面随时一键开关。

## 使用方法

### 1. 打开本地 Web 审计面板

- **Windows**：双击 `~/.gemini/config/plugins/agy-change-audit/open_dashboard.cmd`
- **macOS / Linux**：
  ```bash
  python3 ~/.gemini/config/plugins/agy-change-audit/src/cli.py web --port 18765 --open
  ```

浏览器访问 `http://127.0.0.1:18765` 即可查看实时改动时间线、文件汇总、系统副作用与趋势图表。

### 2. 命令行 CLI

Windows (PowerShell)：

```powershell
$cli = "$env:USERPROFILE\.gemini\config\plugins\agy-change-audit\agy-audit.cmd"

& $cli import                  # 导入过往历史会话 transcript.jsonl（幂等去重）
& $cli summary --days 7        # 查看近 7 天统计汇总
& $cli list --limit 30         # 列出最近电脑改动（加 --all 含只读操作）
& $cli files --outside-only    # 列出工作区外 / 配置目录被修改的文件
& $cli effects --scope system  # 列出环境变量 / 启动项 / 配置 / 包管理副作用
& $cli show <事件ID>           # 查看单条记录完整详情、Diff 与副作用
& $cli export --format md -o audit-report.md
```

macOS / Linux 将 `& $cli` 替换为 `python3 ~/.gemini/config/plugins/agy-change-audit/src/cli.py`。

## 数据存储与隐私

- 全部审计数据仅保存在本机 `~/.gemini/antigravity-audit/audit.db`（可通过环境变量 `AGY_AUDIT_DIR` 或 `AGY_AUDIT_DB` 自定义路径），**不会向任何远程服务器上传数据**。
- 环境变量监控对疑似密钥字段（名称包含 `TOKEN`、`SECRET`、`KEY`、`PASSWORD`、`CREDENTIAL`、`AUTH`）自动脱敏，仅记录长度与哈希前缀。

## 目录结构

```text
agy-change-audit/
├── plugin.json                # Antigravity 插件清单
├── hooks.json                 # 生命周期 Hook 配置
├── assets/logo.svg            # 插件矢量图标
├── hooks/
│   ├── run_hook.cmd           # Windows Hook 启动包装器
│   └── run_hook.sh            # macOS / Linux Hook 启动包装器
├── skills/audit-changes/
│   └── SKILL.md               # 内置自然语言审计查询技能
├── src/
│   ├── hook_handler.py        # Hook 入口处理器
│   ├── tracker.py             # 命令前后状态快照与副作用比对
│   ├── classifier.py          # 分类、风险评级、命令分析与 Diff 预览
│   ├── db.py                  # SQLite (WAL) 存储与查询层
│   ├── importer.py            # 历史 transcript.jsonl 幂等导入器
│   ├── exporter.py            # Markdown / JSON / CSV 报告导出
│   ├── cli.py                 # 命令行工具
│   ├── server.py              # 本地 Web 审计面板后端
│   └── ui/index.html          # 离线单页可视化前端
├── install.ps1                # Windows 一键安装脚本
├── install.sh                 # macOS / Linux 一键安装脚本
├── agy-audit.cmd              # Windows CLI 快捷入口
└── open_dashboard.cmd         # Windows Web 面板一键启动
```

## License

[MIT](./LICENSE)
