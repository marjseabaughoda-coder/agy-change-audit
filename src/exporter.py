"""Report exporters (Markdown, JSON, CSV) for agy-change-audit."""

from __future__ import annotations

import csv
import io
import json
from datetime import datetime
from typing import Any

from db import (
    get_summary_stats,
    query_events,
    query_side_effects,
    query_touched_files,
)

CATEGORY_LABELS = {
    "file_write": "文件写入",
    "file_edit": "文件编辑",
    "file_delete": "文件删除",
    "command": "终端命令",
    "system_config": "系统/配置",
    "schedule": "定时任务",
    "mcp": "MCP 工具",
    "media": "媒体生成",
    "browser": "浏览器",
    "subagent": "子代理/工作流",
    "read_only": "只读查询",
}

RISK_LABELS = {
    "high": "高风险",
    "medium": "中等",
    "low": "常规",
    "info": "信息",
}


def _fmt_local(iso_ts: str | None) -> str:
    if not iso_ts:
        return "-"
    try:
        dt = datetime.fromisoformat(iso_ts.replace("Z", "+00:00")).astimezone()
        return dt.strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return iso_ts


def export_markdown(conn: Any, filters: dict[str, Any]) -> str:
    days = filters.get("days")
    summary = get_summary_stats(conn, days=days)
    events, total = query_events(
        conn,
        mutations_only=filters.get("mutations_only", True),
        hide_readonly_commands=filters.get("hide_readonly_commands", False),
        category=filters.get("category"),
        tag=filters.get("tag"),
        risk=filters.get("risk"),
        source=filters.get("source"),
        conversation_id=filters.get("conversation_id"),
        search=filters.get("search"),
        days=days,
        date_from=filters.get("date_from"),
        date_to=filters.get("date_to"),
        limit=filters.get("limit", 500),
        include_effects=True,
    )
    sys_effects = query_side_effects(conn, scope="system", days=days, limit=100)
    files = query_touched_files(conn, days=days, limit=100)

    lines: list[str] = []
    lines.append("# Antigravity 电脑改动审计报告")
    lines.append("")
    lines.append(f"- **生成时间**: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    lines.append(f"- **时间范围**: {'最近 ' + str(days) + ' 天' if days else '全部历史'}")
    lines.append(
        f"- **筛选条件**: {'仅电脑改动' if filters.get('mutations_only', True) else '全部操作（含读取）'}"
        + (f" | 分类={filters['category']}" if filters.get("category") else "")
        + (f" | 标签={filters['tag']}" if filters.get("tag") else "")
        + (f" | 搜索={filters['search']}" if filters.get("search") else "")
    )
    lines.append(f"- **匹配记录数**: {total} 条（本报告列出前 {len(events)} 条）")
    lines.append("")

    lines.append("## 1. 概览统计")
    lines.append("")
    lines.append("| 指标 | 数值 |")
    lines.append("| :--- | ---: |")
    lines.append(f"| 电脑改动与命令总数 | {summary['total_mutations']} |")
    lines.append(f"| 文件写入 / 编辑 / 删除 | {summary['file_ops']} |")
    lines.append(f"| 终端命令执行（含变更型） | {summary['commands']} ({summary['mutating_commands']}) |")
    lines.append(f"| 系统 / 环境 / 配置 / 包改动 | {summary['system_changes']} |")
    lines.append(f"| 工作区外操作 | {summary['outside_workspace']} |")
    lines.append(f"| 受影响文件去重总数 | {summary['touched_files']} |")
    lines.append(f"| 失败 / 非零退出 | {summary['errors']} |")
    lines.append(f"| 涉及会话数 | {summary['conversations']} |")
    lines.append("")

    if sys_effects:
        lines.append("## 2. 系统级副作用（环境变量 / 开机启动项 / 配置 / 包管理）")
        lines.append("")
        lines.append("| 时间 | 作用域 | 类型 | 目标 | 详情 |")
        lines.append("| :--- | :--- | :--- | :--- | :--- |")
        for se in sys_effects:
            detail = (se.get("detail") or "").replace("|", "\\|").replace("\n", " ")
            target = (se.get("target") or "").replace("|", "\\|")
            lines.append(
                f"| {_fmt_local(se.get('started_at'))} | `{se.get('scope')}` | `{se.get('effect_type')}` | `{target}` | {detail} |"
            )
        lines.append("")

    if files:
        lines.append("## 3. 受影响文件汇总（按最近修改排序）")
        lines.append("")
        lines.append("| 文件路径 | 触碰次数 | 位置标签 | 动作 | 最近时间 |")
        lines.append("| :--- | ---: | :--- | :--- | :--- |")
        for f in files[:80]:
            loc = []
            if f.get("is_config"):
                loc.append("配置")
            if f.get("is_outside"):
                loc.append("工作区外")
            loc_str = " / ".join(loc) if loc else "工作区/常规"
            path_esc = (f.get("path") or "").replace("|", "\\|")
            actions = ", ".join(f.get("actions") or [])
            lines.append(
                f"| `{path_esc}` | {f['touch_count']} | {loc_str} | `{actions}` | {_fmt_local(f.get('last_seen'))} |"
            )
        lines.append("")

    lines.append("## 4. 详细改动时间线")
    lines.append("")
    for ev in events:
        cat = CATEGORY_LABELS.get(ev["category"], ev["category"])
        risk = RISK_LABELS.get(ev["risk_level"], ev["risk_level"])
        src = "实时Hook" if ev["source"] == "hook" else "历史导入"
        tags = " ".join(f"`{t}`" for t in (ev.get("tags") or []))
        lines.append(
            f"### #{ev['id']} [{cat} · {risk}] {ev['summary']}"
        )
        lines.append(
            f"- **时间**: {_fmt_local(ev.get('started_at'))} | **来源**: {src} | **工具**: `{ev['tool_name']}`"
            + (f" | **耗时**: {ev['duration_ms']}ms" if ev.get("duration_ms") is not None else "")
            + (f" | **退出码**: `{ev['exit_code']}`" if ev.get("exit_code") is not None else "")
            + (f" | **标签**: {tags}" if tags else "")
        )
        if ev.get("user_prompt"):
            lines.append(f"- **触发指令**: {ev['user_prompt']}")
        if ev.get("target_path"):
            lines.append(f"- **目标路径**: `{ev['target_path']}`")
        if ev.get("cwd"):
            lines.append(f"- **工作目录**: `{ev['cwd']}`")
        if ev.get("command_line"):
            lines.append("- **执行命令**:")
            lines.append("```powershell")
            lines.append(ev["command_line"])
            lines.append("```")
        if ev.get("side_effects"):
            lines.append(f"- **捕获副作用 ({len(ev['side_effects'])} 项)**:")
            for se in ev["side_effects"]:
                lines.append(f"  - `[{se['scope']}/{se['effect_type']}]` `{se['target']}` — {se['detail']}")
        if ev.get("diff_preview"):
            lines.append("- **改动预览**:")
            lines.append("```diff")
            lines.append(ev["diff_preview"])
            lines.append("```")
        if ev.get("error"):
            lines.append(f"- **错误**: `{ev['error']}`")
        lines.append("")

    return "\n".join(lines)


def export_json(conn: Any, filters: dict[str, Any]) -> str:
    days = filters.get("days")
    summary = get_summary_stats(conn, days=days)
    events, total = query_events(
        conn,
        mutations_only=filters.get("mutations_only", True),
        hide_readonly_commands=filters.get("hide_readonly_commands", False),
        category=filters.get("category"),
        tag=filters.get("tag"),
        risk=filters.get("risk"),
        source=filters.get("source"),
        conversation_id=filters.get("conversation_id"),
        search=filters.get("search"),
        days=days,
        date_from=filters.get("date_from"),
        date_to=filters.get("date_to"),
        limit=filters.get("limit", 1000),
        include_effects=True,
    )
    payload = {
        "generated_at": datetime.now().isoformat(),
        "filters": filters,
        "total_matched": total,
        "summary": summary,
        "events": events,
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


def export_csv(conn: Any, filters: dict[str, Any]) -> str:
    events, _ = query_events(
        conn,
        mutations_only=filters.get("mutations_only", True),
        hide_readonly_commands=filters.get("hide_readonly_commands", False),
        category=filters.get("category"),
        tag=filters.get("tag"),
        risk=filters.get("risk"),
        source=filters.get("source"),
        conversation_id=filters.get("conversation_id"),
        search=filters.get("search"),
        days=filters.get("days"),
        date_from=filters.get("date_from"),
        date_to=filters.get("date_to"),
        limit=filters.get("limit", 5000),
        include_effects=True,
    )
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "ID",
            "时间",
            "来源",
            "分类",
            "风险",
            "工具",
            "摘要",
            "目标路径",
            "命令",
            "标签",
            "副作用数",
            "状态",
            "退出码",
            "耗时(ms)",
            "会话ID",
            "触发指令",
        ]
    )
    for ev in events:
        writer.writerow(
            [
                ev["id"],
                _fmt_local(ev.get("started_at")),
                ev["source"],
                ev["category"],
                ev["risk_level"],
                ev["tool_name"],
                ev["summary"],
                ev.get("target_path", ""),
                (ev.get("command_line") or "").replace("\r", " ").replace("\n", " ; "),
                ",".join(ev.get("tags") or []),
                ev.get("side_effect_count", 0),
                ev.get("status", ""),
                "" if ev.get("exit_code") is None else ev["exit_code"],
                "" if ev.get("duration_ms") is None else ev["duration_ms"],
                ev.get("root_conversation_id") or ev.get("conversation_id", ""),
                ev.get("user_prompt", ""),
            ]
        )
    # UTF-8 BOM so Excel on Windows opens Chinese cleanly
    return "\ufeff" + buf.getvalue()
