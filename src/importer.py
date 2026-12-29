"""Historical Antigravity transcript.jsonl importer (idempotent & hook-deduped)."""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from classifier import (
    COMMAND_TOOLS,
    FILE_DELETE_TOOLS,
    FILE_EDIT_TOOLS,
    FILE_WRITE_TOOLS,
    build_diff_preview,
    classify_tool_call,
    clean_user_prompt,
    parse_exit_code,
    sanitize_args,
    sanitize_result,
)
from db import get_connection, upsert_event, upsert_session
from paths import get_brain_roots, is_artifact_path, is_config_path, is_self_audit_path, normalize_path

RESULT_HEADER_RE = re.compile(
    r"^Created At:\s*(?P<created>[^\r\n]+)\r?\nCompleted At:\s*(?P<completed>[^\r\n]+)\r?\n?",
)
ISO_CLEAN_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")


def _to_utc_iso(ts_str: str) -> str:
    if not ts_str:
        return ""
    s = ts_str.strip()
    try:
        if s.endswith("Z"):
            dt = datetime.fromisoformat(s[:-1] + "+00:00")
        else:
            dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    except Exception:
        return s


def _duration_between(start_iso: str, end_iso: str) -> int | None:
    if not start_iso or not end_iso:
        return None
    try:
        s = datetime.fromisoformat(start_iso.replace("Z", "+00:00"))
        e = datetime.fromisoformat(end_iso.replace("Z", "+00:00"))
        ms = int((e - s).total_seconds() * 1000)
        return ms if ms >= 0 else None
    except Exception:
        return None


def _decode_transcript_args(raw_args: Any) -> dict[str, Any]:
    """Decode Antigravity transcript.jsonl tool_call args (where values are JSON strings)."""
    if not isinstance(raw_args, dict):
        return {}
    decoded: dict[str, Any] = {}
    for k, v in raw_args.items():
        if isinstance(v, str):
            stripped = v.strip()
            if stripped:
                try:
                    decoded[k] = json.loads(stripped)
                    continue
                except Exception:
                    pass
            decoded[k] = v
        else:
            decoded[k] = v
    return decoded


def _strip_result_header(content: str) -> tuple[str, str, str]:
    """Return (body, created_utc, completed_utc)."""
    if not content:
        return "", "", ""
    m = RESULT_HEADER_RE.match(content)
    if not m:
        return content, "", ""
    created = _to_utc_iso(m.group("created"))
    completed = _to_utc_iso(m.group("completed"))
    body = content[m.end() :]
    return body, created, completed


def _load_jsonl_steps(transcript_file: Path) -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = []
    full_file = transcript_file.with_name("transcript_full.jsonl")
    full_lines: list[str] | None = None

    with open(transcript_file, "r", encoding="utf-8", errors="replace") as fh:
        for idx, line in enumerate(fh):
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except Exception:
                continue
            # If tool_calls were truncated in compact transcript, fetch that exact line from transcript_full.jsonl
            trunc = obj.get("truncated_fields") or []
            if "tool_calls" in trunc and full_file.is_file():
                if full_lines is None:
                    try:
                        with open(full_file, "r", encoding="utf-8", errors="replace") as ffh:
                            full_lines = ffh.readlines()
                    except Exception:
                        full_lines = []
                if idx < len(full_lines):
                    try:
                        obj = json.loads(full_lines[idx])
                    except Exception:
                        pass
            steps.append(obj)
    return steps


def _infer_historical_effects(
    tool_name: str, args: dict[str, Any], target_path: str, recorded_at: str
) -> list[dict[str, Any]]:
    if not target_path or is_self_audit_path(target_path):
        return []
    if tool_name not in (FILE_WRITE_TOOLS | FILE_EDIT_TOOLS | FILE_DELETE_TOOLS):
        return []

    scope = "config" if is_config_path(target_path) else ("file" if is_artifact_path(target_path) else "file")
    if tool_name in FILE_DELETE_TOOLS:
        et = "config_deleted" if scope == "config" else "file_deleted"
        detail = "历史对话中删除文件"
    elif tool_name in FILE_EDIT_TOOLS:
        et = "config_modified" if scope == "config" else "file_modified"
        detail = "历史对话中编辑文件"
    else:
        if args.get("Append"):
            et = "config_modified" if scope == "config" else "file_appended"
            detail = "历史对话中追加写入文件"
        else:
            et = "config_modified" if scope == "config" else "file_created"
            content = args.get("Content") or args.get("CodeContent") or ""
            detail = f"历史对话中写入文件 ({len(str(content))} 字符)"
    return [
        {
            "effect_type": et,
            "scope": scope,
            "target": target_path,
            "detail": detail,
            "before_meta": {},
            "after_meta": {},
            "recorded_at": recorded_at,
        }
    ]


def import_all_transcripts(db_path: Path | None = None) -> dict[str, Any]:
    """Scan all Antigravity brain directories and import historical transcripts idempotently."""
    conn = get_connection(db_path)
    stats = {
        "files_scanned": 0,
        "conversations_processed": 0,
        "events_imported": 0,
        "events_updated": 0,
        "events_skipped_hook_exists": 0,
        "mutations_imported": 0,
        "errors": [],
    }

    try:
        # Build quick lookup of existing live hook records so we don't duplicate them
        hook_existing: set[tuple[str, int, str]] = set()
        for r in conn.execute(
            "SELECT conversation_id, step_idx, tool_name FROM events WHERE source = 'hook' AND step_idx IS NOT NULL"
        ).fetchall():
            hook_existing.add((str(r["conversation_id"]), int(r["step_idx"]), str(r["tool_name"])))

        existing_transcript_keys: set[str] = {
            str(r["dedupe_key"])
            for r in conn.execute(
                "SELECT dedupe_key FROM events WHERE source = 'transcript' AND dedupe_key IS NOT NULL"
            ).fetchall()
        }

        for surface, root in get_brain_roots():
            for conv_dir in sorted(root.iterdir()):
                if not conv_dir.is_dir():
                    continue
                transcript_file = conv_dir / ".system_generated" / "logs" / "transcript.jsonl"
                if not transcript_file.is_file():
                    continue
                stats["files_scanned"] += 1
                conv_id = conv_dir.name
                try:
                    steps = _load_jsonl_steps(transcript_file)
                except Exception as exc:
                    stats["errors"].append(f"{conv_id}: {exc}")
                    continue

                if not steps:
                    continue

                stats["conversations_processed"] += 1
                last_user_prompt = ""
                first_user_prompt = ""
                first_ts = ""
                last_ts = ""
                model_name = ""

                with conn:
                    i = 0
                    n = len(steps)
                    while i < n:
                        step = steps[i]
                        stype = str(step.get("type") or "")
                        ts = _to_utc_iso(str(step.get("created_at") or ""))
                        if ts:
                            if not first_ts or ts < first_ts:
                                first_ts = ts
                            if not last_ts or ts > last_ts:
                                last_ts = ts

                        if stype == "USER_INPUT":
                            cleaned = clean_user_prompt(str(step.get("content") or ""))
                            if cleaned:
                                last_user_prompt = cleaned
                                if not first_user_prompt:
                                    first_user_prompt = cleaned
                        elif stype == "PLANNER_RESPONSE":
                            if step.get("model"):
                                model_name = str(step["model"])
                            tool_calls = step.get("tool_calls") or []
                            step_index = step.get("step_index")
                            if tool_calls:
                                # Pair subsequent GENERIC steps sequentially with tool_calls
                                paired_results: list[dict[str, Any] | None] = []
                                j = i + 1
                                while j < n and len(paired_results) < len(tool_calls):
                                    nxt = steps[j]
                                    if nxt.get("type") == "GENERIC":
                                        paired_results.append(nxt)
                                        j += 1
                                    elif nxt.get("type") in ("PLANNER_RESPONSE", "USER_INPUT"):
                                        break
                                    else:
                                        j += 1

                                for ordinal, tc in enumerate(tool_calls):
                                    tool_name = str(tc.get("name") or "unknown")
                                    raw_args = tc.get("args") or {}
                                    args = _decode_transcript_args(raw_args)

                                    res_step = (
                                        paired_results[ordinal]
                                        if ordinal < len(paired_results)
                                        else None
                                    )
                                    res_step_idx = (
                                        res_step.get("step_index")
                                        if isinstance(res_step, dict)
                                        else step_index
                                    )

                                    # Skip if a live hook already captured this exact step!
                                    if res_step_idx is not None and (
                                        (conv_id, int(res_step_idx), tool_name) in hook_existing
                                        or (
                                            step_index is not None
                                            and (conv_id, int(step_index), tool_name) in hook_existing
                                        )
                                    ):
                                        stats["events_skipped_hook_exists"] += 1
                                        continue

                                    res_content = (
                                        str(res_step.get("content") or "")
                                        if isinstance(res_step, dict)
                                        else ""
                                    )
                                    body, created_u, completed_u = _strip_result_header(res_content)
                                    started_at = created_u or ts
                                    completed_at = completed_u or (
                                        _to_utc_iso(str(res_step.get("created_at") or ""))
                                        if isinstance(res_step, dict)
                                        else ts
                                    )
                                    duration_ms = _duration_between(started_at, completed_at)

                                    exit_code = (
                                        parse_exit_code(body) if tool_name in COMMAND_TOOLS else None
                                    )
                                    err_text = ""
                                    if isinstance(res_step, dict) and str(res_step.get("status", "")).upper() == "ERROR":
                                        err_text = body[:1000]

                                    info = classify_tool_call(
                                        tool_name,
                                        args,
                                        error=err_text,
                                        exit_code=exit_code,
                                    )
                                    effects = _infer_historical_effects(
                                        tool_name, args, info["target_path"], completed_at or started_at
                                    )
                                    if effects:
                                        info = classify_tool_call(
                                            tool_name,
                                            args,
                                            error=err_text,
                                            exit_code=exit_code,
                                            side_effects=effects,
                                        )

                                    dedupe_key = f"transcript:{conv_id}:{step_index}:{ordinal}"
                                    was_existing = dedupe_key in existing_transcript_keys
                                    status = (
                                        "error"
                                        if (err_text or (exit_code is not None and exit_code != 0))
                                        else "completed"
                                    )

                                    upsert_event(
                                        conn,
                                        {
                                            "source": "transcript",
                                            "dedupe_key": dedupe_key,
                                            "conversation_id": conv_id,
                                            "root_conversation_id": conv_id,
                                            "step_idx": res_step_idx if res_step_idx is not None else step_index,
                                            "tool_call_id": "",
                                            "tool_name": tool_name,
                                            "category": info["category"],
                                            "subcategory": info["subcategory"],
                                            "is_mutation": info["is_mutation"],
                                            "risk_level": info["risk_level"],
                                            "tags": info["tags"],
                                            "summary": info["summary"],
                                            "target_path": info["target_path"],
                                            "command_line": info["command_line"],
                                            "cwd": "",
                                            "workspace_paths": [],
                                            "model_name": model_name,
                                            "user_prompt": last_user_prompt,
                                            "args": sanitize_args(tool_name, args),
                                            "diff_preview": build_diff_preview(
                                                tool_name, args, info["target_path"]
                                            ),
                                            "result_preview": sanitize_result(tool_name, body),
                                            "exit_code": exit_code,
                                            "error": err_text,
                                            "status": status,
                                            "started_at": started_at,
                                            "completed_at": completed_at,
                                            "duration_ms": duration_ms,
                                            "side_effect_count": len(effects),
                                        },
                                        side_effects=effects,
                                    )
                                    if was_existing:
                                        stats["events_updated"] += 1
                                    else:
                                        existing_transcript_keys.add(dedupe_key)
                                        stats["events_imported"] += 1
                                        if info["is_mutation"]:
                                            stats["mutations_imported"] += 1
                        i += 1

                    upsert_session(
                        conn,
                        conversation_id=conv_id,
                        root_conversation_id=conv_id,
                        surface=surface,
                        started_at=first_ts,
                        last_seen_at=last_ts,
                        model_name=model_name,
                        transcript_path=str(transcript_file),
                        source="transcript",
                        first_user_prompt=first_user_prompt,
                    )
    finally:
        conn.close()

    return stats
