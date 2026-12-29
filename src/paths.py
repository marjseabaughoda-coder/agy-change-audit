"""Canonical paths and path utilities for agy-change-audit."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Iterable


PLUGIN_ROOT = Path(__file__).resolve().parent.parent


def get_data_dir() -> Path:
    """Return canonical audit data directory (~/.gemini/antigravity-audit)."""
    override = os.environ.get("AGY_AUDIT_DIR", "").strip()
    if override:
        base = Path(override).expanduser()
    else:
        base = Path.home() / ".gemini" / "antigravity-audit"
    base.mkdir(parents=True, exist_ok=True)
    return base


def get_db_path() -> Path:
    override = os.environ.get("AGY_AUDIT_DB", "").strip()
    if override:
        p = Path(override).expanduser()
        p.parent.mkdir(parents=True, exist_ok=True)
        return p
    return get_data_dir() / "audit.db"


def get_pending_dir() -> Path:
    d = get_data_dir() / "pending_state"
    d.mkdir(parents=True, exist_ok=True)
    return d


def get_error_log_path() -> Path:
    return get_data_dir() / "hook_errors.log"


def get_gemini_config_dir() -> Path:
    return Path.home() / ".gemini" / "config"


def get_brain_roots() -> list[tuple[str, Path]]:
    home = Path.home()
    candidates = [
        ("antigravity", home / ".gemini" / "antigravity" / "brain"),
        ("antigravity-cli", home / ".gemini" / "antigravity-cli" / "brain"),
        ("antigravity-ide", home / ".gemini" / "antigravity-ide" / "brain"),
    ]
    return [(surface, p) for surface, p in candidates if p.is_dir()]


def normalize_path(p: str) -> str:
    if not p:
        return ""
    try:
        expanded = os.path.expandvars(os.path.expanduser(p.strip().strip('"\'')))
        return os.path.normpath(os.path.abspath(expanded))
    except Exception:
        return p.strip()


def is_inside_dir(path_str: str, parent_str: str) -> bool:
    if not path_str or not parent_str:
        return False
    try:
        p = os.path.normcase(normalize_path(path_str))
        parent = os.path.normcase(normalize_path(parent_str))
        if p == parent:
            return True
        return os.path.commonpath([p, parent]) == parent
    except Exception:
        return False


def is_inside_any(path_str: str, parents: Iterable[str]) -> bool:
    for parent in parents:
        if parent and is_inside_dir(path_str, parent):
            return True
    return False


def is_self_audit_path(path_str: str) -> bool:
    """True when path lives inside our own audit data store."""
    return is_inside_dir(path_str, str(get_data_dir()))


def is_artifact_path(path_str: str) -> bool:
    home = Path.home()
    for sub in ("antigravity", "antigravity-cli", "antigravity-ide"):
        if is_inside_dir(path_str, str(home / ".gemini" / sub / "brain")):
            return True
    return False


def is_config_path(path_str: str) -> bool:
    if is_inside_dir(path_str, str(get_gemini_config_dir())):
        return True
    norm = os.path.normcase(path_str.replace("/", "\\"))
    return any(
        seg in norm
        for seg in ("\\.agents\\", "\\.agent\\", "\\_agents\\", "\\_agent\\", "\\.claude\\")
    )
