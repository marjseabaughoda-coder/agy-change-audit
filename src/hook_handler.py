"""Antigravity lifecycle hook handler (SessionStart / PreToolUse / PostToolUse / Stop).

Always outputs strictly valid protojson to stdout and fails safely without blocking tool calls.
"""

from __future__ import annotations

import json
import os
import sys
import time
import traceback
from pathlib import Path
from typing import Any

# Ensure sibling modules under src/ are importable regardless of cwd or Python flags
SRC_DIR = str(Path(__file__).resolve().parent)
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from classifier import (
    COMMAND_TOOLS,
    FILE_DELETE_TOOLS,
    FILE_EDIT_TOOLS,
    FILE_WRITE_TOOLS,
    build_diff_preview,
    classify_tool_call,
    clean_user_prompt,
    extract_target_path,
    parse_exit_code,
    sanitize_args,
    sanitize_result,
)
from db import get_connection, record_metric, upsert_event, upsert_session, utc_now_iso
from paths import get_error_log_path, is_self_audit_path, normalize_path
from tracker import (
    capture_command_snapshot,
    capture_explicit_paths,
    capture_file_meta,
    diff_command_snapshots,
    diff_file_tool,
    pop_pending_state,
    prune_stale_pending,
    save_pending_state,
)


def _log_error(msg: str) -> None:
    try:
        log_path = get_error_log_path()
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(f"[{utc_now_iso()}] {msg}\n")
    except Exception:
        pass


def _infer_surface(transcript_path: str) -> str:
    low = (transcript_path or "").lower().replace("\\", "/")
    if "/antigravity-cli/" in low:
        return "antigravity-cli"
    if "/antigravity-ide/" in low:
        return "antigravity-ide"
    return "antigravity"


def _make_call_key(payload: dict[str, Any]) -> str:
    conv = str(payload.get("conversationId") or "unknown")
    tc = payload.get("toolCall") or {}
    tc_id = str(tc.get("id") or "")
    if tc_id:
        return f"{conv}__{tc_id}"
    step_idx = payload.get("stepIdx", "x")
    name = str(tc.get("name") or "tool")
    return f"{conv}__step{step_idx}__{name}"


def _handle_session_start(payload: dict[str, Any]) -> dict[str, Any]:
    conn = get_connection()
    try:
        with conn:
            upsert_session(
                conn,
                conversation_id=str(payload.get("conversationId") or ""),
                root_conversation_id=str(
                    payload.get("rootConversationId") or payload.get("conversationId") or ""
                ),
                surface=_infer_surface(str(payload.get("transcriptPath") or "")),
                started_at=utc_now_iso(),
                model_name=str(payload.get("modelName") or ""),
                cwd=normalize_path(str(payload.get("cwd") or "")),
                workspace_paths=[
                    normalize_path(str(p)) for p in (payload.get("workspacePaths") or []) if p
                ],
                transcript_path=str(payload.get("transcriptPath") or ""),
                source="hook",
                first_user_prompt=clean_user_prompt(str(payload.get("lastUserInput") or "")),
            )
    finally:
        conn.close()
    return {}


def _handle_pre_tool_use(payload: dict[str, Any]) -> dict[str, Any]:
    tc = payload.get("toolCall") or {}
    tool_name = str(tc.get("name") or "unknown")
    args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
    conv_id = str(payload.get("conversationId") or "")
    root_conv_id = str(payload.get("rootConversationId") or conv_id)
    cwd = normalize_path(str(payload.get("cwd") or ""))
    ws_paths = [normalize_path(str(p)) for p in (payload.get("workspacePaths") or []) if p]
    call_key = _make_call_key(payload)
    started_at = utc_now_iso()
    start_ts = time.time()

    pending: dict[str, Any] = {
        "started_at": started_at,
        "start_ts": start_ts,
        "tool_name": tool_name,
        "kind": "none",
    }

    if tool_name in (FILE_WRITE_TOOLS | FILE_EDIT_TOOLS | FILE_DELETE_TOOLS):
        target = extract_target_path(tool_name, args)
        if target and not is_self_audit_path(target):
            pending["kind"] = "file"
            pending["file_before"] = capture_file_meta(target)
    elif tool_name in COMMAND_TOOLS:
        cmd = str(args.get("CommandLine") or args.get("command") or "")
        pending["kind"] = "command"
        pending["cmd_before"] = capture_command_snapshot(cmd, cwd, ws_paths)

    save_pending_state(call_key, pending)

    # Record running event immediately so even interrupted/killed commands leave an audit trail
    info = classify_tool_call(tool_name, args, cwd=cwd, workspace_paths=ws_paths)
    user_prompt = clean_user_prompt(str(payload.get("lastUserInput") or ""))
    dedupe_key = f"hook:{call_key}"

    conn = get_connection()
    try:
        with conn:
            upsert_session(
                conn,
                conversation_id=conv_id,
                root_conversation_id=root_conv_id,
                surface=_infer_surface(str(payload.get("transcriptPath") or "")),
                model_name=str(payload.get("modelName") or ""),
                cwd=cwd,
                workspace_paths=ws_paths,
                transcript_path=str(payload.get("transcriptPath") or ""),
                source="hook",
                first_user_prompt=user_prompt,
            )
            upsert_event(
                conn,
                {
                    "source": "hook",
                    "dedupe_key": dedupe_key,
                    "conversation_id": conv_id,
                    "root_conversation_id": root_conv_id,
                    "step_idx": payload.get("stepIdx"),
                    "tool_call_id": str(tc.get("id") or ""),
                    "tool_name": tool_name,
                    "category": info["category"],
                    "subcategory": info["subcategory"],
                    "is_mutation": info["is_mutation"],
                    "risk_level": info["risk_level"],
                    "tags": info["tags"],
                    "summary": info["summary"],
                    "target_path": info["target_path"],
                    "command_line": info["command_line"],
                    "cwd": cwd,
                    "workspace_paths": ws_paths,
                    "model_name": str(payload.get("modelName") or ""),
                    "user_prompt": user_prompt,
                    "args": sanitize_args(tool_name, args),
                    "diff_preview": build_diff_preview(tool_name, args, info["target_path"]),
                    "result_preview": "",
                    "exit_code": None,
                    "error": "",
                    "status": "running",
                    "started_at": started_at,
                    "completed_at": None,
                    "duration_ms": None,
                    "side_effect_count": 0,
                },
                side_effects=None,
            )
    finally:
        conn.close()

    # Pass-through: never auto-approves, never blocks; defers to user's normal Antigravity permissions.
    return {"decision": "allow"}


def _handle_post_tool_use(payload: dict[str, Any]) -> dict[str, Any]:
    tc = payload.get("toolCall") or {}
    tool_name = str(tc.get("name") or "unknown")
    args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
    conv_id = str(payload.get("conversationId") or "")
    root_conv_id = str(payload.get("rootConversationId") or conv_id)
    cwd = normalize_path(str(payload.get("cwd") or ""))
    ws_paths = [normalize_path(str(p)) for p in (payload.get("workspacePaths") or []) if p]
    call_key = _make_call_key(payload)
    completed_at = utc_now_iso()
    end_ts = time.time()

    pending = pop_pending_state(call_key) or {}
    started_at = str(pending.get("started_at") or completed_at)
    start_ts = pending.get("start_ts")
    duration_ms = int((end_ts - start_ts) * 1000) if isinstance(start_ts, (int, float)) else None

    result_raw = str(payload.get("result") or "")
    error_raw = str(payload.get("error") or "")
    exit_code = parse_exit_code(result_raw) if tool_name in COMMAND_TOOLS else None

    side_effects: list[dict[str, Any]] = []
    kind = pending.get("kind")
    if kind == "file":
        target = extract_target_path(tool_name, args)
        if target and not is_self_audit_path(target):
            after_meta = capture_file_meta(target)
            side_effects = diff_file_tool(
                pending.get("file_before") or {},
                after_meta,
                ws_paths or ([cwd] if cwd else []),
                is_append=bool(args.get("Append")),
            )
    elif kind == "command":
        cmd = str(args.get("CommandLine") or args.get("command") or "")
        before_snap = pending.get("cmd_before") or {}
        after_snap = capture_command_snapshot(cmd, cwd, ws_paths)
        # Also re-stat the exact explicit paths captured before (including paths that didn't exist before)
        prev_explicit = before_snap.get("explicit_paths") or []
        if prev_explicit:
            after_snap["explicit_files"].update(capture_explicit_paths(prev_explicit))
        side_effects = diff_command_snapshots(
            before_snap,
            after_snap,
            ws_paths or ([cwd] if cwd else []),
        )

    info = classify_tool_call(
        tool_name,
        args,
        cwd=cwd,
        workspace_paths=ws_paths,
        error=error_raw,
        exit_code=exit_code,
        side_effects=side_effects,
    )

    # Enrich summary with detected file action or side-effect count
    summary = info["summary"]
    if kind == "file" and side_effects:
        eff = side_effects[0]
        if eff["effect_type"] in ("file_created", "config_created"):
            summary = f"新建文件: {os.path.basename(info['target_path'])}"
        elif eff["effect_type"] in ("file_deleted", "config_deleted"):
            summary = f"删除文件: {os.path.basename(info['target_path'])}"
    elif kind == "command" and side_effects:
        summary = f"{summary} ({len(side_effects)} 项变更)"

    status = "error" if (error_raw or (exit_code is not None and exit_code != 0)) else "completed"
    user_prompt = clean_user_prompt(str(payload.get("lastUserInput") or ""))
    dedupe_key = f"hook:{call_key}"

    conn = get_connection()
    try:
        with conn:
            upsert_session(
                conn,
                conversation_id=conv_id,
                root_conversation_id=root_conv_id,
                surface=_infer_surface(str(payload.get("transcriptPath") or "")),
                model_name=str(payload.get("modelName") or ""),
                cwd=cwd,
                workspace_paths=ws_paths,
                transcript_path=str(payload.get("transcriptPath") or ""),
                source="hook",
                first_user_prompt=user_prompt,
            )
            upsert_event(
                conn,
                {
                    "source": "hook",
                    "dedupe_key": dedupe_key,
                    "conversation_id": conv_id,
                    "root_conversation_id": root_conv_id,
                    "step_idx": payload.get("stepIdx"),
                    "tool_call_id": str(tc.get("id") or ""),
                    "tool_name": tool_name,
                    "category": info["category"],
                    "subcategory": info["subcategory"],
                    "is_mutation": info["is_mutation"],
                    "risk_level": info["risk_level"],
                    "tags": info["tags"],
                    "summary": summary,
                    "target_path": info["target_path"],
                    "command_line": info["command_line"],
                    "cwd": cwd,
                    "workspace_paths": ws_paths,
                    "model_name": str(payload.get("modelName") or ""),
                    "user_prompt": user_prompt,
                    "args": sanitize_args(tool_name, args),
                    "diff_preview": build_diff_preview(tool_name, args, info["target_path"]),
                    "result_preview": sanitize_result(tool_name, result_raw),
                    "exit_code": exit_code,
                    "error": error_raw[:2000],
                    "status": status,
                    "started_at": started_at,
                    "completed_at": completed_at,
                    "duration_ms": duration_ms,
                    "side_effect_count": len(side_effects),
                },
                side_effects=side_effects,
            )
    finally:
        conn.close()
    return {}


def _handle_stop(payload: dict[str, Any]) -> dict[str, Any]:
    prune_stale_pending()
    conn = get_connection()
    try:
        with conn:
            upsert_session(
                conn,
                conversation_id=str(payload.get("conversationId") or ""),
                root_conversation_id=str(
                    payload.get("rootConversationId") or payload.get("conversationId") or ""
                ),
                surface=_infer_surface(str(payload.get("transcriptPath") or "")),
                ended_at=utc_now_iso(),
                model_name=str(payload.get("modelName") or ""),
                cwd=normalize_path(str(payload.get("cwd") or "")),
                workspace_paths=[
                    normalize_path(str(p)) for p in (payload.get("workspacePaths") or []) if p
                ],
                transcript_path=str(payload.get("transcriptPath") or ""),
                source="hook",
                termination_reason=str(payload.get("terminationReason") or ""),
            )
    finally:
        conn.close()
    return {"decision": "allow"}


def main() -> int:
    t0 = time.perf_counter()
    event_name = ""
    response: dict[str, Any] = {}
    try:
        raw = sys.stdin.read()
        if not raw.strip():
            sys.stdout.write("{}\n")
            return 0
        payload = json.loads(raw)
        event_name = str(payload.get("hookEventName") or "")

        if event_name == "SessionStart":
            response = _handle_session_start(payload)
        elif event_name == "PreToolUse":
            response = _handle_pre_tool_use(payload)
        elif event_name == "PostToolUse":
            response = _handle_post_tool_use(payload)
        elif event_name == "Stop":
            response = _handle_stop(payload)
        else:
            response = {}

        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        try:
            conn = get_connection()
            with conn:
                record_metric(conn, event_name or "unknown", elapsed_ms)
            conn.close()
        except Exception:
            pass
    except Exception:
        _log_error(f"event={event_name}\n{traceback.format_exc()}")
        if event_name in ("PreToolUse", "Stop"):
            response = {"decision": "allow"}
        else:
            response = {}

    sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
