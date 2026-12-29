"""SQLite storage layer for agy-change-audit."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from paths import get_db_path


SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;
PRAGMA foreign_keys = ON;
PRAGMA busy_timeout = 5000;

CREATE TABLE IF NOT EXISTS sessions (
    conversation_id TEXT PRIMARY KEY,
    root_conversation_id TEXT,
    surface TEXT DEFAULT 'antigravity',
    started_at TEXT,
    ended_at TEXT,
    last_seen_at TEXT,
    model_name TEXT,
    cwd TEXT,
    workspace_paths_json TEXT DEFAULT '[]',
    transcript_path TEXT,
    source TEXT DEFAULT 'hook',
    first_user_prompt TEXT,
    termination_reason TEXT
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL DEFAULT 'hook',
    dedupe_key TEXT UNIQUE,
    conversation_id TEXT NOT NULL,
    root_conversation_id TEXT,
    step_idx INTEGER,
    tool_call_id TEXT,
    tool_name TEXT NOT NULL,
    category TEXT NOT NULL,
    subcategory TEXT DEFAULT '',
    is_mutation INTEGER NOT NULL DEFAULT 0,
    risk_level TEXT NOT NULL DEFAULT 'low',
    tags_json TEXT NOT NULL DEFAULT '[]',
    summary TEXT NOT NULL,
    target_path TEXT DEFAULT '',
    command_line TEXT DEFAULT '',
    cwd TEXT DEFAULT '',
    workspace_paths_json TEXT DEFAULT '[]',
    model_name TEXT DEFAULT '',
    user_prompt TEXT DEFAULT '',
    args_json TEXT DEFAULT '{}',
    diff_preview TEXT DEFAULT '',
    result_preview TEXT DEFAULT '',
    exit_code INTEGER,
    error TEXT DEFAULT '',
    status TEXT NOT NULL DEFAULT 'completed',
    started_at TEXT NOT NULL,
    completed_at TEXT,
    duration_ms INTEGER,
    side_effect_count INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS side_effects (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    effect_type TEXT NOT NULL,
    scope TEXT NOT NULL,
    target TEXT NOT NULL,
    detail TEXT DEFAULT '',
    before_meta_json TEXT DEFAULT '{}',
    after_meta_json TEXT DEFAULT '{}',
    recorded_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS hook_metrics (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_name TEXT NOT NULL,
    elapsed_ms INTEGER NOT NULL,
    recorded_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_events_started_at ON events(started_at DESC);
CREATE INDEX IF NOT EXISTS idx_events_mutation_started ON events(is_mutation, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_events_category_started ON events(category, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_events_root_conv ON events(root_conversation_id, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_events_conv ON events(conversation_id, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_events_target_path ON events(target_path);
CREATE INDEX IF NOT EXISTS idx_events_tool_call_id ON events(tool_call_id);
CREATE INDEX IF NOT EXISTS idx_side_effects_event_id ON side_effects(event_id);
CREATE INDEX IF NOT EXISTS idx_side_effects_type ON side_effects(effect_type);
CREATE INDEX IF NOT EXISTS idx_side_effects_scope ON side_effects(scope);
CREATE INDEX IF NOT EXISTS idx_side_effects_target ON side_effects(target);
"""


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def get_connection(db_path: Path | None = None) -> sqlite3.Connection:
    path = db_path or get_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA_SQL)
    return conn


def upsert_session(
    conn: sqlite3.Connection,
    *,
    conversation_id: str,
    root_conversation_id: str | None = None,
    surface: str = "antigravity",
    started_at: str | None = None,
    ended_at: str | None = None,
    last_seen_at: str | None = None,
    model_name: str | None = None,
    cwd: str | None = None,
    workspace_paths: list[str] | None = None,
    transcript_path: str | None = None,
    source: str = "hook",
    first_user_prompt: str | None = None,
    termination_reason: str | None = None,
) -> None:
    if not conversation_id:
        return
    now = utc_now_iso()
    ws_json = json.dumps(workspace_paths or [], ensure_ascii=False)
    conn.execute(
        """
        INSERT INTO sessions (
            conversation_id, root_conversation_id, surface, started_at, ended_at,
            last_seen_at, model_name, cwd, workspace_paths_json, transcript_path,
            source, first_user_prompt, termination_reason
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(conversation_id) DO UPDATE SET
            root_conversation_id = COALESCE(NULLIF(excluded.root_conversation_id, ''), sessions.root_conversation_id),
            surface = COALESCE(NULLIF(excluded.surface, ''), sessions.surface),
            started_at = CASE
                WHEN sessions.started_at IS NULL OR sessions.started_at = '' THEN excluded.started_at
                WHEN excluded.started_at IS NOT NULL AND excluded.started_at != '' AND excluded.started_at < sessions.started_at THEN excluded.started_at
                ELSE sessions.started_at
            END,
            ended_at = COALESCE(NULLIF(excluded.ended_at, ''), sessions.ended_at),
            last_seen_at = CASE
                WHEN sessions.last_seen_at IS NULL OR excluded.last_seen_at > sessions.last_seen_at THEN excluded.last_seen_at
                ELSE sessions.last_seen_at
            END,
            model_name = COALESCE(NULLIF(excluded.model_name, ''), sessions.model_name),
            cwd = COALESCE(NULLIF(excluded.cwd, ''), sessions.cwd),
            workspace_paths_json = CASE
                WHEN excluded.workspace_paths_json IS NOT NULL AND excluded.workspace_paths_json != '[]' THEN excluded.workspace_paths_json
                ELSE sessions.workspace_paths_json
            END,
            transcript_path = COALESCE(NULLIF(excluded.transcript_path, ''), sessions.transcript_path),
            first_user_prompt = CASE
                WHEN sessions.first_user_prompt IS NULL OR sessions.first_user_prompt = '' THEN excluded.first_user_prompt
                ELSE sessions.first_user_prompt
            END,
            termination_reason = COALESCE(NULLIF(excluded.termination_reason, ''), sessions.termination_reason)
        """,
        (
            conversation_id,
            root_conversation_id or conversation_id,
            surface,
            started_at or now,
            ended_at,
            last_seen_at or now,
            model_name or "",
            cwd or "",
            ws_json,
            transcript_path or "",
            source,
            first_user_prompt or "",
            termination_reason or "",
        ),
    )


def upsert_event(
    conn: sqlite3.Connection,
    event: dict[str, Any],
    side_effects: list[dict[str, Any]] | None = None,
) -> int:
    """Insert or update an event by dedupe_key and optionally replace its side_effects."""
    tags_json = json.dumps(event.get("tags", []), ensure_ascii=False)
    ws_json = json.dumps(event.get("workspace_paths", []), ensure_ascii=False)
    args_json = (
        event["args_json"]
        if isinstance(event.get("args_json"), str)
        else json.dumps(event.get("args", {}), ensure_ascii=False)
    )
    effects = side_effects or []
    se_count = event.get("side_effect_count")
    if se_count is None:
        se_count = len(effects)

    dedupe_key = event.get("dedupe_key")
    existing_id: int | None = None
    if dedupe_key:
        row = conn.execute(
            "SELECT id FROM events WHERE dedupe_key = ?", (dedupe_key,)
        ).fetchone()
        if row:
            existing_id = int(row["id"])

    if existing_id is None:
        cur = conn.execute(
            """
            INSERT INTO events (
                source, dedupe_key, conversation_id, root_conversation_id,
                step_idx, tool_call_id, tool_name, category, subcategory,
                is_mutation, risk_level, tags_json, summary, target_path,
                command_line, cwd, workspace_paths_json, model_name,
                user_prompt, args_json, diff_preview, result_preview,
                exit_code, error, status, started_at, completed_at,
                duration_ms, side_effect_count
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event.get("source", "hook"),
                dedupe_key,
                event.get("conversation_id", ""),
                event.get("root_conversation_id") or event.get("conversation_id", ""),
                event.get("step_idx"),
                event.get("tool_call_id", ""),
                event.get("tool_name", "unknown"),
                event.get("category", "read_only"),
                event.get("subcategory", ""),
                1 if event.get("is_mutation") else 0,
                event.get("risk_level", "low"),
                tags_json,
                event.get("summary", ""),
                event.get("target_path", ""),
                event.get("command_line", ""),
                event.get("cwd", ""),
                ws_json,
                event.get("model_name", ""),
                event.get("user_prompt", ""),
                args_json,
                event.get("diff_preview", ""),
                event.get("result_preview", ""),
                event.get("exit_code"),
                event.get("error", ""),
                event.get("status", "completed"),
                event.get("started_at") or utc_now_iso(),
                event.get("completed_at"),
                event.get("duration_ms"),
                se_count,
            ),
        )
        event_id = int(cur.lastrowid)
    else:
        event_id = existing_id
        conn.execute(
            """
            UPDATE events SET
                category = ?,
                subcategory = ?,
                is_mutation = ?,
                risk_level = ?,
                tags_json = ?,
                summary = ?,
                target_path = COALESCE(NULLIF(?, ''), target_path),
                command_line = COALESCE(NULLIF(?, ''), command_line),
                cwd = COALESCE(NULLIF(?, ''), cwd),
                model_name = COALESCE(NULLIF(?, ''), model_name),
                user_prompt = COALESCE(NULLIF(?, ''), user_prompt),
                args_json = COALESCE(NULLIF(?, '{}'), args_json),
                diff_preview = COALESCE(NULLIF(?, ''), diff_preview),
                result_preview = ?,
                exit_code = COALESCE(?, exit_code),
                error = ?,
                status = ?,
                completed_at = COALESCE(?, completed_at),
                duration_ms = COALESCE(?, duration_ms),
                side_effect_count = ?
            WHERE id = ?
            """,
            (
                event.get("category", "read_only"),
                event.get("subcategory", ""),
                1 if event.get("is_mutation") else 0,
                event.get("risk_level", "low"),
                tags_json,
                event.get("summary", ""),
                event.get("target_path", ""),
                event.get("command_line", ""),
                event.get("cwd", ""),
                event.get("model_name", ""),
                event.get("user_prompt", ""),
                args_json,
                event.get("diff_preview", ""),
                event.get("result_preview", ""),
                event.get("exit_code"),
                event.get("error", ""),
                event.get("status", "completed"),
                event.get("completed_at"),
                event.get("duration_ms"),
                se_count,
                event_id,
            ),
        )

    if side_effects is not None:
        conn.execute("DELETE FROM side_effects WHERE event_id = ?", (event_id,))
        now = utc_now_iso()
        for eff in effects:
            conn.execute(
                """
                INSERT INTO side_effects (
                    event_id, effect_type, scope, target, detail,
                    before_meta_json, after_meta_json, recorded_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event_id,
                    eff.get("effect_type", "unknown"),
                    eff.get("scope", "file"),
                    eff.get("target", ""),
                    eff.get("detail", ""),
                    json.dumps(eff.get("before_meta", {}), ensure_ascii=False),
                    json.dumps(eff.get("after_meta", {}), ensure_ascii=False),
                    eff.get("recorded_at") or now,
                ),
            )
    return event_id


def record_metric(conn: sqlite3.Connection, event_name: str, elapsed_ms: int) -> None:
    conn.execute(
        "INSERT INTO hook_metrics (event_name, elapsed_ms, recorded_at) VALUES (?, ?, ?)",
        (event_name, int(elapsed_ms), utc_now_iso()),
    )
    # Keep hook_metrics bounded to recent 2000 rows
    conn.execute(
        "DELETE FROM hook_metrics WHERE id NOT IN (SELECT id FROM hook_metrics ORDER BY id DESC LIMIT 2000)"
    )


def _cutoff_iso(days: int | None) -> str | None:
    if not days or days <= 0:
        return None
    dt = datetime.now(timezone.utc) - timedelta(days=days)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _row_to_event(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    for k, target_k in (
        ("tags_json", "tags"),
        ("workspace_paths_json", "workspace_paths"),
        ("args_json", "args"),
    ):
        raw = d.pop(k, None)
        try:
            d[target_k] = json.loads(raw) if raw else ([] if target_k != "args" else {})
        except Exception:
            d[target_k] = [] if target_k != "args" else {}
    d["is_mutation"] = bool(d.get("is_mutation"))
    return d


def query_events(
    conn: sqlite3.Connection,
    *,
    mutations_only: bool = True,
    hide_readonly_commands: bool = False,
    category: str | None = None,
    tag: str | None = None,
    risk: str | None = None,
    source: str | None = None,
    conversation_id: str | None = None,
    search: str | None = None,
    target_path: str | None = None,
    days: int | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    limit: int = 100,
    offset: int = 0,
    include_effects: bool = False,
) -> tuple[list[dict[str, Any]], int]:
    where = ["1=1"]
    params: list[Any] = []

    if mutations_only:
        where.append("is_mutation = 1")
    if hide_readonly_commands:
        where.append("subcategory != 'command_readonly'")
    if category:
        where.append("category = ?")
        params.append(category)
    if tag:
        where.append("tags_json LIKE ?")
        params.append(f'%"{tag}"%')
    if risk:
        where.append("risk_level = ?")
        params.append(risk)
    if source:
        where.append("source = ?")
        params.append(source)
    if conversation_id:
        where.append("(conversation_id = ? OR root_conversation_id = ?)")
        params.extend([conversation_id, conversation_id])
    if target_path:
        where.append(
            "(LOWER(target_path) = LOWER(?) OR EXISTS (SELECT 1 FROM side_effects se WHERE se.event_id = events.id AND LOWER(se.target) = LOWER(?)))"
        )
        params.extend([target_path, target_path])
    if search:
        like = f"%{search}%"
        where.append(
            "(summary LIKE ? OR target_path LIKE ? OR command_line LIKE ? OR user_prompt LIKE ? OR tool_name LIKE ? OR result_preview LIKE ? OR error LIKE ? OR EXISTS (SELECT 1 FROM side_effects se WHERE se.event_id = events.id AND (se.target LIKE ? OR se.detail LIKE ?)))"
        )
        params.extend([like] * 9)

    cutoff = _cutoff_iso(days)
    if cutoff:
        where.append("started_at >= ?")
        params.append(cutoff)
    if date_from:
        where.append("started_at >= ?")
        params.append(date_from)
    if date_to:
        where.append("started_at <= ?")
        params.append(date_to if "T" in date_to else f"{date_to}T23:59:59.999Z")

    where_sql = " AND ".join(where)
    total = int(
        conn.execute(f"SELECT COUNT(*) FROM events WHERE {where_sql}", params).fetchone()[0]
    )
    rows = conn.execute(
        f"SELECT * FROM events WHERE {where_sql} ORDER BY started_at DESC, id DESC LIMIT ? OFFSET ?",
        [*params, limit, offset],
    ).fetchall()
    events = [_row_to_event(r) for r in rows]

    if include_effects and events:
        ids = [e["id"] for e in events]
        placeholders = ",".join("?" for _ in ids)
        se_rows = conn.execute(
            f"SELECT * FROM side_effects WHERE event_id IN ({placeholders}) ORDER BY id ASC",
            ids,
        ).fetchall()
        by_event: dict[int, list[dict[str, Any]]] = {}
        for r in se_rows:
            d = dict(r)
            for k, tk in (("before_meta_json", "before_meta"), ("after_meta_json", "after_meta")):
                raw = d.pop(k, "{}")
                try:
                    d[tk] = json.loads(raw) if raw else {}
                except Exception:
                    d[tk] = {}
            by_event.setdefault(d["event_id"], []).append(d)
        for e in events:
            e["side_effects"] = by_event.get(e["id"], [])

    return events, total


def get_event_detail(conn: sqlite3.Connection, event_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
    if not row:
        return None
    ev = _row_to_event(row)
    se_rows = conn.execute(
        "SELECT * FROM side_effects WHERE event_id = ? ORDER BY id ASC", (event_id,)
    ).fetchall()
    effects = []
    for r in se_rows:
        d = dict(r)
        for k, tk in (("before_meta_json", "before_meta"), ("after_meta_json", "after_meta")):
            raw = d.pop(k, "{}")
            try:
                d[tk] = json.loads(raw) if raw else {}
            except Exception:
                d[tk] = {}
        effects.append(d)
    ev["side_effects"] = effects
    return ev


def get_summary_stats(conn: sqlite3.Connection, *, days: int | None = None) -> dict[str, Any]:
    cutoff = _cutoff_iso(days)
    where = "WHERE started_at >= ?" if cutoff else ""
    params = [cutoff] if cutoff else []

    row = conn.execute(
        f"""
        SELECT
            COUNT(*) AS total_events,
            SUM(CASE WHEN is_mutation = 1 THEN 1 ELSE 0 END) AS total_mutations,
            SUM(CASE WHEN category IN ('file_write', 'file_edit', 'file_delete') THEN 1 ELSE 0 END) AS file_ops,
            SUM(CASE WHEN category = 'command' THEN 1 ELSE 0 END) AS commands,
            SUM(CASE WHEN category = 'command' AND subcategory != 'command_readonly' THEN 1 ELSE 0 END) AS mutating_commands,
            SUM(CASE WHEN category IN ('system_config', 'schedule') OR tags_json LIKE '%"env_change"%' OR tags_json LIKE '%"startup_change"%' OR tags_json LIKE '%"config_change"%' OR tags_json LIKE '%"pkg_install"%' THEN 1 ELSE 0 END) AS system_changes,
            SUM(CASE WHEN tags_json LIKE '%"outside_workspace"%' THEN 1 ELSE 0 END) AS outside_workspace,
            SUM(CASE WHEN risk_level = 'high' THEN 1 ELSE 0 END) AS high_risk,
            SUM(CASE WHEN status = 'error' OR (exit_code IS NOT NULL AND exit_code != 0) THEN 1 ELSE 0 END) AS errors,
            COUNT(DISTINCT COALESCE(NULLIF(root_conversation_id, ''), conversation_id)) AS conversations,
            SUM(CASE WHEN source = 'hook' THEN 1 ELSE 0 END) AS hook_events,
            SUM(CASE WHEN source = 'transcript' THEN 1 ELSE 0 END) AS transcript_events
        FROM events {where}
        """,
        params,
    ).fetchone()

    cat_rows = conn.execute(
        f"SELECT category, COUNT(*) AS cnt FROM events {where} GROUP BY category ORDER BY cnt DESC",
        params,
    ).fetchall()

    se_where = (
        "WHERE e.started_at >= ?" if cutoff else ""
    )
    se_stats = conn.execute(
        f"""
        SELECT se.scope, se.effect_type, COUNT(*) AS cnt
        FROM side_effects se
        JOIN events e ON e.id = se.event_id
        {se_where}
        GROUP BY se.scope, se.effect_type
        ORDER BY cnt DESC
        """,
        params,
    ).fetchall()

    touched_files = conn.execute(
        f"""
        SELECT COUNT(DISTINCT path) FROM (
            SELECT LOWER(target_path) AS path FROM events
            {where} {"AND" if where else "WHERE"} target_path != '' AND is_mutation = 1
            UNION
            SELECT LOWER(se.target) AS path FROM side_effects se
            JOIN events e ON e.id = se.event_id
            {se_where} {"AND" if se_where else "WHERE"} se.scope IN ('file', 'workspace', 'outside_workspace', 'config', 'git') AND se.target != ''
        )
        """,
        [*params, *params],
    ).fetchone()[0]

    # Daily timeline (last 30 days with activity)
    daily_rows = conn.execute(
        f"""
        SELECT
            substr(started_at, 1, 10) AS day,
            SUM(CASE WHEN category IN ('file_write', 'file_edit', 'file_delete') THEN 1 ELSE 0 END) AS files,
            SUM(CASE WHEN category = 'command' THEN 1 ELSE 0 END) AS commands,
            SUM(CASE WHEN is_mutation = 1 AND category NOT IN ('file_write', 'file_edit', 'file_delete', 'command') THEN 1 ELSE 0 END) AS other_mutations,
            SUM(CASE WHEN is_mutation = 0 THEN 1 ELSE 0 END) AS reads
        FROM events
        {where}
        GROUP BY day
        ORDER BY day DESC
        LIMIT 30
        """,
        params,
    ).fetchall()

    metric_row = conn.execute(
        "SELECT COUNT(*) AS cnt, ROUND(AVG(elapsed_ms), 1) AS avg_ms, MAX(elapsed_ms) AS max_ms FROM hook_metrics"
    ).fetchone()

    return {
        "total_events": row["total_events"] or 0,
        "total_mutations": row["total_mutations"] or 0,
        "file_ops": row["file_ops"] or 0,
        "commands": row["commands"] or 0,
        "mutating_commands": row["mutating_commands"] or 0,
        "system_changes": row["system_changes"] or 0,
        "outside_workspace": row["outside_workspace"] or 0,
        "high_risk": row["high_risk"] or 0,
        "errors": row["errors"] or 0,
        "conversations": row["conversations"] or 0,
        "hook_events": row["hook_events"] or 0,
        "transcript_events": row["transcript_events"] or 0,
        "touched_files": touched_files or 0,
        "by_category": [dict(r) for r in cat_rows],
        "side_effects_summary": [dict(r) for r in se_stats],
        "daily": list(reversed([dict(r) for r in daily_rows])),
        "hook_metrics": {
            "samples": metric_row["cnt"] or 0,
            "avg_ms": metric_row["avg_ms"] or 0,
            "max_ms": metric_row["max_ms"] or 0,
        },
    }


def query_touched_files(
    conn: sqlite3.Connection,
    *,
    outside_only: bool = False,
    search: str | None = None,
    days: int | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    cutoff = _cutoff_iso(days)
    params_e: list[Any] = []
    cond_e = ["target_path != ''", "is_mutation = 1"]
    if cutoff:
        cond_e.append("started_at >= ?")
        params_e.append(cutoff)
    if outside_only:
        cond_e.append("tags_json LIKE '%\"outside_workspace\"%'")
    if search:
        cond_e.append("target_path LIKE ?")
        params_e.append(f"%{search}%")

    params_se: list[Any] = []
    cond_se = [
        "se.target != ''",
        "se.scope IN ('file', 'workspace', 'outside_workspace', 'config', 'git')",
    ]
    if cutoff:
        cond_se.append("e.started_at >= ?")
        params_se.append(cutoff)
    if outside_only:
        cond_se.append("se.scope IN ('outside_workspace', 'config')")
    if search:
        cond_se.append("se.target LIKE ?")
        params_se.append(f"%{search}%")

    sql = f"""
    WITH combined AS (
        SELECT
            target_path AS path,
            category AS action,
            CASE WHEN tags_json LIKE '%"outside_workspace"%' THEN 1 ELSE 0 END AS is_outside,
            CASE WHEN tags_json LIKE '%"config_change"%' THEN 1 ELSE 0 END AS is_config,
            started_at AS ts,
            id AS event_id,
            COALESCE(NULLIF(root_conversation_id, ''), conversation_id) AS conv_id
        FROM events
        WHERE {' AND '.join(cond_e)}
        UNION ALL
        SELECT
            se.target AS path,
            se.effect_type AS action,
            CASE WHEN se.scope IN ('outside_workspace', 'config') THEN 1 ELSE 0 END AS is_outside,
            CASE WHEN se.scope = 'config' THEN 1 ELSE 0 END AS is_config,
            e.started_at AS ts,
            e.id AS event_id,
            COALESCE(NULLIF(e.root_conversation_id, ''), e.conversation_id) AS conv_id
        FROM side_effects se
        JOIN events e ON e.id = se.event_id
        WHERE {' AND '.join(cond_se)}
    )
    SELECT
        MAX(path) AS path,
        COUNT(*) AS touch_count,
        COUNT(DISTINCT conv_id) AS session_count,
        MAX(is_outside) AS is_outside,
        MAX(is_config) AS is_config,
        MIN(ts) AS first_seen,
        MAX(ts) AS last_seen,
        GROUP_CONCAT(DISTINCT action) AS actions
    FROM combined
    GROUP BY LOWER(path)
    ORDER BY last_seen DESC, touch_count DESC
    LIMIT ?
    """
    rows = conn.execute(sql, [*params_e, *params_se, limit]).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["is_outside"] = bool(d["is_outside"])
        d["is_config"] = bool(d["is_config"])
        d["actions"] = (d["actions"] or "").split(",") if d["actions"] else []
        out.append(d)
    return out


def query_side_effects(
    conn: sqlite3.Connection,
    *,
    scope: str | None = None,
    effect_type: str | None = None,
    search: str | None = None,
    days: int | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    where = ["1=1"]
    params: list[Any] = []
    if scope:
        if scope == "system":
            where.append("se.scope IN ('env', 'startup', 'config', 'package')")
        else:
            where.append("se.scope = ?")
            params.append(scope)
    if effect_type:
        where.append("se.effect_type = ?")
        params.append(effect_type)
    if search:
        like = f"%{search}%"
        where.append("(se.target LIKE ? OR se.detail LIKE ? OR e.command_line LIKE ?)")
        params.extend([like, like, like])
    cutoff = _cutoff_iso(days)
    if cutoff:
        where.append("e.started_at >= ?")
        params.append(cutoff)

    rows = conn.execute(
        f"""
        SELECT
            se.id, se.event_id, se.effect_type, se.scope, se.target, se.detail,
            se.recorded_at, e.tool_name, e.summary AS event_summary,
            e.command_line, e.conversation_id, e.root_conversation_id, e.started_at
        FROM side_effects se
        JOIN events e ON e.id = se.event_id
        WHERE {' AND '.join(where)}
        ORDER BY e.started_at DESC, se.id DESC
        LIMIT ?
        """,
        [*params, limit],
    ).fetchall()
    return [dict(r) for r in rows]


def query_conversations(
    conn: sqlite3.Connection, *, limit: int = 100
) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT
            COALESCE(NULLIF(e.root_conversation_id, ''), e.conversation_id) AS root_id,
            COUNT(*) AS total_events,
            SUM(CASE WHEN e.is_mutation = 1 THEN 1 ELSE 0 END) AS mutation_count,
            SUM(CASE WHEN e.category IN ('file_write', 'file_edit', 'file_delete') THEN 1 ELSE 0 END) AS file_ops,
            SUM(CASE WHEN e.category = 'command' THEN 1 ELSE 0 END) AS command_count,
            SUM(e.side_effect_count) AS side_effects,
            SUM(CASE WHEN e.risk_level = 'high' THEN 1 ELSE 0 END) AS high_risk,
            COUNT(DISTINCT e.conversation_id) AS agent_count,
            MIN(e.started_at) AS first_at,
            MAX(e.started_at) AS last_at,
            MAX(NULLIF(e.cwd, '')) AS cwd,
            MAX(NULLIF(e.model_name, '')) AS model_name,
            COALESCE(
                (SELECT NULLIF(s.first_user_prompt, '') FROM sessions s WHERE s.conversation_id = COALESCE(NULLIF(e.root_conversation_id, ''), e.conversation_id) LIMIT 1),
                (SELECT NULLIF(e2.user_prompt, '') FROM events e2 WHERE COALESCE(NULLIF(e2.root_conversation_id, ''), e2.conversation_id) = COALESCE(NULLIF(e.root_conversation_id, ''), e.conversation_id) AND e2.user_prompt != '' ORDER BY e2.started_at ASC LIMIT 1),
                ''
            ) AS first_prompt,
            GROUP_CONCAT(DISTINCT e.source) AS sources
        FROM events e
        GROUP BY root_id
        ORDER BY last_at DESC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["sources"] = (d["sources"] or "").split(",") if d["sources"] else []
        out.append(d)
    return out
