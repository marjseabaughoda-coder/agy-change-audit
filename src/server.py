"""Zero-dependency local HTTP server for the Antigravity Change Audit Web Dashboard."""

from __future__ import annotations

import json
import os
import sys
import threading
import urllib.parse
import webbrowser
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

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
from exporter import export_csv, export_json, export_markdown
from importer import import_all_transcripts
from paths import get_db_path

UI_INDEX_PATH = Path(__file__).resolve().parent / "ui" / "index.html"


def _qp_str(qs: dict[str, list[str]], key: str) -> str | None:
    vals = qs.get(key)
    if not vals:
        return None
    v = vals[0].strip()
    return v if v else None


def _qp_int(qs: dict[str, list[str]], key: str, default: int | None = None) -> int | None:
    v = _qp_str(qs, key)
    if v is None:
        return default
    try:
        return int(v)
    except ValueError:
        return default


def _qp_bool(qs: dict[str, list[str]], key: str, default: bool = False) -> bool:
    v = _qp_str(qs, key)
    if v is None:
        return default
    return v.lower() in ("1", "true", "yes", "on")


class AuditRequestHandler(BaseHTTPRequestHandler):
    server_version = "AgyChangeAudit/1.0"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        # Quiet normal polling logs unless DEBUG env var is set
        if os.environ.get("AGY_AUDIT_DEBUG"):
            super().log_message(format, *args)

    def _send_bytes(
        self,
        data: bytes,
        content_type: str,
        status: int = 200,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _send_json(self, obj: Any, status: int = 200) -> None:
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self._send_bytes(raw, "application/json; charset=utf-8", status=status)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path in ("/", "/index.html"):
            if not UI_INDEX_PATH.is_file():
                self._send_json({"error": "UI index.html not found"}, status=500)
                return
            self._send_bytes(UI_INDEX_PATH.read_bytes(), "text/html; charset=utf-8")
            return

        if path == "/api/health":
            db_path = get_db_path()
            self._send_json(
                {
                    "ok": True,
                    "db_path": str(db_path),
                    "db_size_bytes": db_path.stat().st_size if db_path.is_file() else 0,
                }
            )
            return

        if path == "/api/summary":
            days = _qp_int(qs, "days")
            conn = get_connection()
            try:
                st = get_summary_stats(conn, days=days)
            finally:
                conn.close()
            db_path = get_db_path()
            st["db_path"] = str(db_path)
            st["db_size_bytes"] = db_path.stat().st_size if db_path.is_file() else 0
            self._send_json(st)
            return

        if path == "/api/events":
            conn = get_connection()
            try:
                limit = min(max(_qp_int(qs, "limit", 60) or 60, 1), 500)
                offset = max(_qp_int(qs, "offset", 0) or 0, 0)
                events, total = query_events(
                    conn,
                    mutations_only=_qp_bool(qs, "mutations_only", True),
                    hide_readonly_commands=_qp_bool(qs, "hide_readonly_cmd", False),
                    category=_qp_str(qs, "category"),
                    tag=_qp_str(qs, "tag"),
                    risk=_qp_str(qs, "risk"),
                    source=_qp_str(qs, "source"),
                    conversation_id=_qp_str(qs, "conversation_id"),
                    search=_qp_str(qs, "search"),
                    target_path=_qp_str(qs, "target_path"),
                    days=_qp_int(qs, "days"),
                    date_from=_qp_str(qs, "date_from"),
                    date_to=_qp_str(qs, "date_to"),
                    limit=limit,
                    offset=offset,
                    include_effects=True,
                )
            finally:
                conn.close()
            self._send_json({"total": total, "limit": limit, "offset": offset, "events": events})
            return

        if path.startswith("/api/events/"):
            raw_id = path[len("/api/events/") :].strip("/")
            try:
                event_id = int(raw_id)
            except ValueError:
                self._send_json({"error": "Invalid event ID"}, status=400)
                return
            conn = get_connection()
            try:
                ev = get_event_detail(conn, event_id)
            finally:
                conn.close()
            if not ev:
                self._send_json({"error": "Event not found"}, status=404)
                return
            self._send_json(ev)
            return

        if path == "/api/files":
            conn = get_connection()
            try:
                files = query_touched_files(
                    conn,
                    outside_only=_qp_bool(qs, "outside_only", False),
                    search=_qp_str(qs, "search"),
                    days=_qp_int(qs, "days"),
                    limit=min(max(_qp_int(qs, "limit", 250) or 250, 1), 1000),
                )
            finally:
                conn.close()
            self._send_json({"files": files})
            return

        if path == "/api/effects":
            conn = get_connection()
            try:
                effects = query_side_effects(
                    conn,
                    scope=_qp_str(qs, "scope"),
                    effect_type=_qp_str(qs, "effect_type"),
                    search=_qp_str(qs, "search"),
                    days=_qp_int(qs, "days"),
                    limit=min(max(_qp_int(qs, "limit", 250) or 250, 1), 1000),
                )
            finally:
                conn.close()
            self._send_json({"effects": effects})
            return

        if path == "/api/conversations":
            conn = get_connection()
            try:
                convs = query_conversations(
                    conn, limit=min(max(_qp_int(qs, "limit", 100) or 100, 1), 500)
                )
            finally:
                conn.close()
            self._send_json({"conversations": convs})
            return

        if path == "/api/export":
            fmt = (_qp_str(qs, "format") or "md").lower()
            if fmt not in ("md", "json", "csv"):
                self._send_json({"error": "Unsupported format"}, status=400)
                return
            filters = {
                "mutations_only": _qp_bool(qs, "mutations_only", True),
                "hide_readonly_commands": _qp_bool(qs, "hide_readonly_cmd", False),
                "category": _qp_str(qs, "category"),
                "tag": _qp_str(qs, "tag"),
                "risk": _qp_str(qs, "risk"),
                "source": _qp_str(qs, "source"),
                "conversation_id": _qp_str(qs, "conversation_id"),
                "search": _qp_str(qs, "search"),
                "days": _qp_int(qs, "days"),
                "date_from": _qp_str(qs, "date_from"),
                "date_to": _qp_str(qs, "date_to"),
                "limit": min(max(_qp_int(qs, "limit", 2000) or 2000, 1), 5000),
            }
            conn = get_connection()
            try:
                if fmt == "md":
                    body = export_markdown(conn, filters)
                    ctype = "text/markdown; charset=utf-8"
                elif fmt == "json":
                    body = export_json(conn, filters)
                    ctype = "application/json; charset=utf-8"
                else:
                    body = export_csv(conn, filters)
                    ctype = "text/csv; charset=utf-8"
            finally:
                conn.close()
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            fname = f"agy-audit-report-{stamp}.{fmt}"
            self._send_bytes(
                body.encode("utf-8"),
                ctype,
                extra_headers={"Content-Disposition": f'attachment; filename="{fname}"'},
            )
            return

        self._send_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path == "/api/import":
            try:
                res = import_all_transcripts()
                self._send_json({"ok": True, **res})
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=500)
            return
        self._send_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)


def run_server(host: str = "127.0.0.1", port: int = 18765, open_browser: bool = False) -> None:
    # Security: only bind loopback unless explicitly overridden
    ThreadingHTTPServer.allow_reuse_address = True
    httpd = ThreadingHTTPServer((host, port), AuditRequestHandler)
    url = f"http://{host}:{port}"
    print(f"Antigravity 改动审计面板已启动: {url}", flush=True)
    print(f"数据库位置: {get_db_path()}", flush=True)
    print("按 Ctrl+C 停止服务。", flush=True)

    if open_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n审计面板服务已停止。", flush=True)
    finally:
        httpd.server_close()


if __name__ == "__main__":
    run_server()
