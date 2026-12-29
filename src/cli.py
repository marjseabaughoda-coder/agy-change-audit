"""Command-line interface for agy-change-audit."""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path

SRC_DIR = str(Path(__file__).resolve().parent)
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from db import (
    get_connection,
    get_event_detail,
    get_summary_stats,
    query_conversations,
    query_events,
    query_side_effects,
    query_touched_files,
)
from exporter import CATEGORY_LABELS, export_csv, export_json, export_markdown
from importer import import_all_transcripts
from paths import get_data_dir, get_db_path, get_error_log_path


def _fmt_local(iso_ts: str | None) -> str:
    if not iso_ts:
        return "-"
    try:
        dt = datetime.fromisoformat(iso_ts.replace("Z", "+00:00")).astimezone()
        return dt.strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return iso_ts


def cmd_summary(args: argparse.Namespace) -> int:
    conn = get_connection()
    try:
        st = get_summary_stats(conn, days=args.days)
    finally:
        conn.close()
    if args.json:
        print(json.dumps(st, ensure_ascii=False, indent=2))
        return 0
    scope_txt = f"最近 {args.days} 天" if args.days else "全部历史"
    print(f"=== Antigravity 改动审计汇总 ({scope_txt}) ===")
    print(f"数据库路径       : {get_db_path()}")
    print(f"改动与命令总数   : {st['total_mutations']} (全部记录含读取: {st['total_events']})")
    print(f"  - 文件增删改   : {st['file_ops']} (涉及去重文件: {st['touched_files']})")
    print(f"  - 终端命令     : {st['commands']} (其中变更型: {st['mutating_commands']})")
    print(f"  - 系统/配置/包 : {st['system_changes']}")
    print(f"  - 工作区外操作 : {st['outside_workspace']}")
    print(f"  - 高风险操作   : {st['high_risk']}")
    print(f"  - 失败/异常    : {st['errors']}")
    print(f"会话总数         : {st['conversations']} (实时Hook: {st['hook_events']} / 历史导入: {st['transcript_events']})")
    hm = st["hook_metrics"]
    if hm["samples"]:
        print(f"Hook 性能        : 平均 {hm['avg_ms']} ms / 峰值 {hm['max_ms']} ms ({hm['samples']} 次采样)")
    if st["by_category"]:
        print("\n按分类分布:")
        for c in st["by_category"]:
            label = CATEGORY_LABELS.get(c["category"], c["category"])
            print(f"  {label:<10} ({c['category']:<14}) : {c['cnt']}")
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    conn = get_connection()
    try:
        events, total = query_events(
            conn,
            mutations_only=not args.all,
            hide_readonly_commands=args.hide_readonly_cmd,
            category=args.category,
            tag=args.tag,
            risk=args.risk,
            source=args.source,
            conversation_id=args.conversation,
            search=args.search,
            days=args.days,
            limit=args.limit,
            offset=args.offset,
            include_effects=True,
        )
    finally:
        conn.close()
    if args.json:
        print(json.dumps({"total": total, "events": events}, ensure_ascii=False, indent=2))
        return 0
    print(f"匹配 {total} 条记录，显示 {len(events)} 条:\n")
    for ev in events:
        ts = _fmt_local(ev.get("started_at"))
        src = "H" if ev["source"] == "hook" else "T"
        cat = CATEGORY_LABELS.get(ev["category"], ev["category"])
        tags = ",".join(ev.get("tags") or [])
        se = f" [副作用:{ev['side_effect_count']}]" if ev.get("side_effect_count") else ""
        tag_str = f" [{tags}]" if tags else ""
        print(f"#{ev['id']:<5} {ts} [{src}] [{cat:<4}] [{ev['risk_level']:<6}] {ev['summary']}{se}{tag_str}")
        if ev.get("target_path"):
            print(f"       路径: {ev['target_path']}")
        elif ev.get("command_line"):
            first = ev["command_line"].splitlines()[0]
            print(f"       命令: {first[:120]}")
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    conn = get_connection()
    try:
        ev = get_event_detail(conn, args.event_id)
    finally:
        conn.close()
    if not ev:
        print(f"未找到事件 #{args.event_id}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(ev, ensure_ascii=False, indent=2))
        return 0
    print(f"=== 事件 #{ev['id']}: {ev['summary']} ===")
    print(f"时间     : {_fmt_local(ev.get('started_at'))} -> {_fmt_local(ev.get('completed_at'))} ({ev.get('duration_ms')} ms)")
    print(f"来源/工具: {ev['source']} / {ev['tool_name']} ({ev['category']}/{ev['subcategory']})")
    print(f"风险/标签: {ev['risk_level']} / {', '.join(ev.get('tags') or []) or '-'}")
    print(f"会话 ID  : {ev['conversation_id']} (根会话: {ev.get('root_conversation_id')})")
    if ev.get("user_prompt"):
        print(f"触发指令 : {ev['user_prompt']}")
    if ev.get("cwd"):
        print(f"工作目录 : {ev['cwd']}")
    if ev.get("target_path"):
        print(f"目标路径 : {ev['target_path']}")
    if ev.get("command_line"):
        print(f"\n--- 执行命令 ---\n{ev['command_line']}")
    if ev.get("side_effects"):
        print(f"\n--- 捕获副作用 ({len(ev['side_effects'])}) ---")
        for se in ev["side_effects"]:
            print(f"  [{se['scope']}/{se['effect_type']}] {se['target']} :: {se['detail']}")
    if ev.get("diff_preview"):
        print(f"\n--- 改动预览 ---\n{ev['diff_preview']}")
    if ev.get("result_preview"):
        print(f"\n--- 输出预览 (exit={ev.get('exit_code')}) ---\n{ev['result_preview'][:1500]}")
    if ev.get("error"):
        print(f"\n--- 错误信息 ---\n{ev['error']}")
    return 0


def cmd_files(args: argparse.Namespace) -> int:
    conn = get_connection()
    try:
        files = query_touched_files(
            conn,
            outside_only=args.outside_only,
            search=args.search,
            days=args.days,
            limit=args.limit,
        )
    finally:
        conn.close()
    if args.json:
        print(json.dumps(files, ensure_ascii=False, indent=2))
        return 0
    print(f"共找到 {len(files)} 个受影响文件:\n")
    for f in files:
        flags = []
        if f["is_config"]:
            flags.append("配置")
        if f["is_outside"]:
            flags.append("工作区外")
        flag_str = f" [{'/'.join(flags)}]" if flags else ""
        print(
            f"{_fmt_local(f['last_seen'])} | {f['touch_count']:>3}次 | {', '.join(f['actions']):<22} | {f['path']}{flag_str}"
        )
    return 0


def cmd_effects(args: argparse.Namespace) -> int:
    conn = get_connection()
    try:
        effects = query_side_effects(
            conn,
            scope=args.scope,
            effect_type=args.type,
            search=args.search,
            days=args.days,
            limit=args.limit,
        )
    finally:
        conn.close()
    if args.json:
        print(json.dumps(effects, ensure_ascii=False, indent=2))
        return 0
    print(f"共找到 {len(effects)} 条副作用记录:\n")
    for se in effects:
        print(
            f"#{se['event_id']:<5} {_fmt_local(se['started_at'])} [{se['scope']}/{se['effect_type']}] {se['target']} -- {se['detail']}"
        )
    return 0


def cmd_import(args: argparse.Namespace) -> int:
    res = import_all_transcripts()
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    print("=== 历史会话导入完成 ===")
    print(f"扫描 transcript 文件 : {res['files_scanned']}")
    print(f"处理会话数           : {res['conversations_processed']}")
    print(f"新增记录数           : {res['events_imported']} (其中改动与命令: {res['mutations_imported']})")
    print(f"更新记录数           : {res['events_updated']}")
    print(f"跳过(已有实时Hook)   : {res['events_skipped_hook_exists']}")
    if res["errors"]:
        print(f"错误 ({len(res['errors'])})          : {res['errors'][:5]}")
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    conn = get_connection()
    filters = {
        "mutations_only": not args.all,
        "hide_readonly_commands": args.hide_readonly_cmd,
        "category": args.category,
        "tag": args.tag,
        "risk": args.risk,
        "source": args.source,
        "conversation_id": args.conversation,
        "search": args.search,
        "days": args.days,
        "limit": args.limit,
    }
    try:
        if args.format == "md":
            content = export_markdown(conn, filters)
        elif args.format == "json":
            content = export_json(conn, filters)
        else:
            content = export_csv(conn, filters)
    finally:
        conn.close()

    if args.output:
        out_path = Path(args.output).expanduser()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(content, encoding="utf-8")
        print(f"已导出报告至: {out_path} ({len(content.encode('utf-8'))} bytes)")
    else:
        print(content)
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    db_path = get_db_path()
    err_path = get_error_log_path()
    conn = get_connection()
    try:
        st = get_summary_stats(conn)
        convs = query_conversations(conn, limit=5)
    finally:
        conn.close()
    info = {
        "data_dir": str(get_data_dir()),
        "db_path": str(db_path),
        "db_size_bytes": db_path.stat().st_size if db_path.is_file() else 0,
        "error_log_exists": err_path.is_file(),
        "error_log_bytes": err_path.stat().st_size if err_path.is_file() else 0,
        "summary": st,
        "recent_conversations": convs,
    }
    print(json.dumps(info, ensure_ascii=False, indent=2))
    return 0


def cmd_web(args: argparse.Namespace) -> int:
    from server import run_server

    run_server(host=args.host, port=args.port, open_browser=args.open)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="agy-audit",
        description="Antigravity 电脑改动审计工具 CLI",
    )
    sub = p.add_subparsers(dest="command", required=True)

    sp = sub.add_parser("summary", help="查看改动汇总统计")
    sp.add_argument("--days", type=int, default=None, help="仅统计最近 N 天")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_summary)

    sp = sub.add_parser("list", help="列出改动时间线")
    sp.add_argument("--all", action="store_true", help="包含只读操作")
    sp.add_argument("--hide-readonly-cmd", action="store_true", help="隐藏纯只读终端查询命令")
    sp.add_argument("--category", default=None)
    sp.add_argument("--tag", default=None)
    sp.add_argument("--risk", default=None)
    sp.add_argument("--source", choices=["hook", "transcript"], default=None)
    sp.add_argument("--conversation", default=None)
    sp.add_argument("--search", default=None)
    sp.add_argument("--days", type=int, default=None)
    sp.add_argument("--limit", type=int, default=40)
    sp.add_argument("--offset", type=int, default=0)
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_list)

    sp = sub.add_parser("show", help="查看单条事件完整详情")
    sp.add_argument("event_id", type=int)
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_show)

    sp = sub.add_parser("files", help="列出所有受影响文件")
    sp.add_argument("--outside-only", action="store_true", help="仅显示工作区外/配置目录文件")
    sp.add_argument("--search", default=None)
    sp.add_argument("--days", type=int, default=None)
    sp.add_argument("--limit", type=int, default=100)
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_files)

    sp = sub.add_parser("effects", help="列出捕获的系统与文件副作用")
    sp.add_argument("--scope", default=None, help="file/workspace/outside_workspace/config/env/startup/package/git/system")
    sp.add_argument("--type", default=None)
    sp.add_argument("--search", default=None)
    sp.add_argument("--days", type=int, default=None)
    sp.add_argument("--limit", type=int, default=100)
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_effects)

    sp = sub.add_parser("import", help="导入历史 transcript.jsonl 会话记录")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_import)

    sp = sub.add_parser("export", help="导出审计报告 (md/json/csv)")
    sp.add_argument("--format", choices=["md", "json", "csv"], default="md")
    sp.add_argument("--output", "-o", default=None)
    sp.add_argument("--all", action="store_true")
    sp.add_argument("--hide-readonly-cmd", action="store_true")
    sp.add_argument("--category", default=None)
    sp.add_argument("--tag", default=None)
    sp.add_argument("--risk", default=None)
    sp.add_argument("--source", default=None)
    sp.add_argument("--conversation", default=None)
    sp.add_argument("--search", default=None)
    sp.add_argument("--days", type=int, default=None)
    sp.add_argument("--limit", type=int, default=1000)
    sp.set_defaults(func=cmd_export)

    sp = sub.add_parser("web", help="启动本地 Web 可视化审计面板")
    sp.add_argument("--host", default="127.0.0.1")
    sp.add_argument("--port", type=int, default=18765)
    sp.add_argument("--open", action="store_true", help="启动后自动打开默认浏览器")
    sp.set_defaults(func=cmd_web)

    sp = sub.add_parser("status", help="查看数据库与 Hook 运行健康状态")
    sp.set_defaults(func=cmd_status)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
