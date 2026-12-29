---
name: audit-changes
description: 查询、分析、导出 Antigravity 对本机所做的全部改动记录（文件增删改、终端命令、工作区/Git/环境变量/开机启动项/配置/包副作用），导入历史会话 transcript.jsonl，或启动本地 Web 可视化审计面板。当用户询问“反重力改了我电脑什么”、“查看改动日志”、“打开审计面板”、“导出改动报告”时激活。
---

# Antigravity 改动审计工具 (`agy-change-audit`)

本插件通过 Antigravity 生命周期 Hooks（`SessionStart` / `PreToolUse` / `PostToolUse` / `Stop`）持续记录所有对话与子代理对电脑的操作与系统副作用，数据持久化在：

- SQLite 数据库：`~/.gemini/antigravity-audit/audit.db`
- 插件安装目录：`~/.gemini/config/plugins/agy-change-audit`

## 常用 CLI 命令

Windows (PowerShell)：

```powershell
$cli = "$env:USERPROFILE\.gemini\config\plugins\agy-change-audit\agy-audit.cmd"

# 1. 查看汇总统计（默认全部；可加 --days 1 或 --days 7）
& $cli summary --days 7

# 2. 列出最近对电脑的改动（默认仅显示改动与命令；加 --all 包含只读操作）
& $cli list --limit 30
& $cli list --category file_write --days 7
& $cli list --tag outside_workspace

# 3. 列出所有被触碰/修改的文件路径汇总
& $cli files --limit 50
& $cli files --outside-only

# 4. 查看捕获到的系统/文件副作用（环境变量、启动项、配置、包安装、命令引起的文件变化）
& $cli effects --limit 50

# 5. 查看单条事件完整详情（含命令输出、编辑 Diff 预览、全部副作用）
& $cli show <event_id>

# 6. 导入/同步历史会话 transcript.jsonl
& $cli import

# 7. 导出审计报告（支持 md / json / csv）
& $cli export --format md --days 7 --output "$env:USERPROFILE\.gemini\antigravity-audit\report.md"

# 8. 启动本地 Web 可视化审计面板（默认 http://127.0.0.1:18765）
& $cli web --port 18765 --open
```

macOS / Linux：将 `& $cli` 替换为 `python3 ~/.gemini/config/plugins/agy-change-audit/src/cli.py`。

## 交互指引

- 当用户询问“最近改了我电脑什么”或“今天做了哪些改动”时，优先运行 `summary` + `list --limit 25` + `effects --limit 20`，整理出清晰分类摘要（文件改动、终端命令、系统级副作用、工作区外修改）并展示给用户。
- 当用户要求打开可视化面板时，使用后台服务方式启动 `web --port 18765`（若端口已运行则直接提示 URL），然后告知用户访问 `http://127.0.0.1:18765`。
- 切勿修改或删除审计数据库中的历史记录，除非用户明确要求清理。
