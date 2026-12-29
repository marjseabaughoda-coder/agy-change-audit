"""Fast pre/post side-effect tracker for files, workspace, git, env, startup, config, and packages."""

from __future__ import annotations

import hashlib
import json
import os
import re
import site
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from paths import (
    get_gemini_config_dir,
    get_pending_dir,
    is_artifact_path,
    is_config_path,
    is_inside_any,
    is_inside_dir,
    is_self_audit_path,
    normalize_path,
)

try:
    import winreg
except ImportError:
    winreg = None  # type: ignore[assignment]


SKIP_DIRS = {
    ".git",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".next",
    ".nuxt",
    ".cache",
    "dist",
    "build",
    "target",
    ".tox",
    ".eggs",
    ".idea",
    ".vs",
}

SENSITIVE_KEY_RE = re.compile(r"(?i)(token|secret|password|passwd|api_?key|private_?key|credential|auth)")
PKG_TRIGGER_RE = re.compile(
    r"(?i)\b(pip|pip3|conda|uv)\b[^\n]*\b(install|uninstall|remove|upgrade|add|create|update)\b"
)
WIN_PATH_RE = re.compile(
    r"""(?i)(?:"((?:[A-Za-z]:\\|~/|\$env:USERPROFILE\\|%USERPROFILE%\\)[^"`<>|;\r\n]+)"|'((?:[A-Za-z]:\\|~/|\$env:USERPROFILE\\|%USERPROFILE%\\)[^'`<>|;\r\n]+)'|((?:[A-Za-z]:\\|~/|\$env:USERPROFILE\\|%USERPROFILE%\\)[^\s"'`<>|;]+))"""
)

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _safe_id(raw: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", raw)[:120]


def _is_too_broad_dir(dir_path: str) -> bool:
    """Never recursively scan entire drives or top-level user/system roots."""
    norm = os.path.normcase(normalize_path(dir_path))
    home = os.path.normcase(normalize_path(str(Path.home())))
    broad = {
        home,
        os.path.normcase(os.path.dirname(home)),
        os.path.normcase(os.environ.get("SystemRoot", r"C:\Windows")),
        os.path.normcase(os.environ.get("ProgramFiles", r"C:\Program Files")),
        os.path.normcase(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")),
    }
    if norm in broad:
        return True
    # Drive root like c:\ or d:\
    if len(norm) <= 3 and norm.endswith("\\"):
        return True
    return False


def _mask_if_sensitive(key_name: str, val: Any) -> str:
    s = str(val)
    if SENSITIVE_KEY_RE.search(key_name):
        digest = hashlib.sha256(s.encode("utf-8", errors="replace")).hexdigest()[:8]
        return f"[已脱敏 len={len(s)} sha256:{digest}]"
    if len(s) > 200:
        return s[:200] + f"… (len={len(s)})"
    return s


def capture_file_meta(path_str: str) -> dict[str, Any]:
    if not path_str:
        return {"exists": False}
    norm = normalize_path(path_str)
    try:
        if not os.path.exists(norm):
            return {"exists": False, "path": norm}
        st = os.stat(norm)
        is_dir = os.path.isdir(norm)
        meta: dict[str, Any] = {
            "exists": True,
            "path": norm,
            "is_dir": is_dir,
            "size": st.st_size,
            "mtime_ns": st.st_mtime_ns,
        }
        if not is_dir and st.st_size <= 10 * 1024 * 1024:
            h = hashlib.sha256()
            with open(norm, "rb") as fh:
                while True:
                    chunk = fh.read(65536)
                    if not chunk:
                        break
                    h.update(chunk)
            meta["sha256"] = h.hexdigest()[:16]
        return meta
    except Exception:
        return {"exists": False, "path": norm}


def _read_reg_values(hive: Any, subkey: str) -> dict[str, list[Any]]:
    if winreg is None:
        return {}
    result: dict[str, list[Any]] = {}
    try:
        with winreg.OpenKey(hive, subkey, 0, winreg.KEY_READ) as key:
            idx = 0
            while True:
                try:
                    name, val, rtype = winreg.EnumValue(key, idx)
                    result[name] = [str(val), int(rtype)]
                    idx += 1
                except OSError:
                    break
    except OSError:
        pass
    return result


def capture_env_snapshot() -> dict[str, list[Any]]:
    if winreg is None:
        return {}
    return _read_reg_values(winreg.HKEY_CURRENT_USER, "Environment")


def capture_startup_snapshot() -> dict[str, Any]:
    snap: dict[str, Any] = {"run": {}, "run_once": {}, "startup_folder": {}}
    if winreg is not None:
        snap["run"] = _read_reg_values(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Run",
        )
        snap["run_once"] = _read_reg_values(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\RunOnce",
        )
    appdata = os.environ.get("APPDATA", "")
    if appdata:
        startup_dir = os.path.join(
            appdata, "Microsoft", "Windows", "Start Menu", "Programs", "Startup"
        )
        if os.path.isdir(startup_dir):
            try:
                for entry in os.scandir(startup_dir):
                    try:
                        st = entry.stat()
                        snap["startup_folder"][entry.name] = [st.st_mtime_ns, st.st_size]
                    except OSError:
                        pass
            except OSError:
                pass
    return snap


def _scan_dir_lightweight(
    root_dir: str,
    *,
    max_files: int = 3500,
    time_budget_ms: float = 120.0,
    exclude_audit_self: bool = True,
) -> dict[str, list[int]]:
    """Fast recursive mtime/size snapshot bounded by file count and wall-clock budget."""
    files: dict[str, list[int]] = {}
    if not root_dir or not os.path.isdir(root_dir):
        return files
    norm_root = normalize_path(root_dir)
    if _is_too_broad_dir(norm_root):
        return files

    deadline = time.perf_counter() + (time_budget_ms / 1000.0)
    stack = [norm_root]
    count = 0
    while stack:
        if count >= max_files or time.perf_counter() > deadline:
            break
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    if count >= max_files or time.perf_counter() > deadline:
                        break
                    name = entry.name
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if name in SKIP_DIRS:
                                continue
                            if exclude_audit_self and is_self_audit_path(entry.path):
                                continue
                            stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            if exclude_audit_self and is_self_audit_path(entry.path):
                                continue
                            st = entry.stat(follow_symlinks=False)
                            files[entry.path] = [st.st_mtime_ns, st.st_size]
                            count += 1
                    except OSError:
                        continue
        except OSError:
            continue
    return files


def capture_config_snapshot() -> dict[str, list[int]]:
    cfg = get_gemini_config_dir()
    if not cfg.is_dir():
        return {}
    return _scan_dir_lightweight(str(cfg), max_files=1200, time_budget_ms=50.0)


def _find_git_root(path_str: str) -> str | None:
    if not path_str or not os.path.exists(path_str):
        return None
    cur = normalize_path(path_str)
    if os.path.isfile(cur):
        cur = os.path.dirname(cur)
    for _ in range(10):
        if os.path.exists(os.path.join(cur, ".git")):
            return cur
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    return None


def capture_git_snapshots(dirs: list[str]) -> dict[str, dict[str, str]]:
    roots: list[str] = []
    seen: set[str] = set()
    for d in dirs:
        root = _find_git_root(d)
        if root:
            key = os.path.normcase(root)
            if key not in seen:
                seen.add(key)
                roots.append(root)

    snaps: dict[str, dict[str, str]] = {}
    for root in roots[:3]:
        try:
            proc = subprocess.run(
                ["git", "-C", root, "status", "--porcelain=v1", "-uall"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=1.5,
                creationflags=CREATE_NO_WINDOW,
            )
            if proc.returncode == 0:
                entries: dict[str, str] = {}
                for line in proc.stdout.splitlines():
                    if len(line) >= 4:
                        status_code = line[:2]
                        rel = line[3:].strip().strip('"')
                        entries[rel] = status_code
                snaps[root] = entries
        except Exception:
            continue
    return snaps


def extract_command_paths(command_line: str) -> list[str]:
    if not command_line:
        return []
    out: list[str] = []
    seen: set[str] = set()
    userprofile = str(Path.home())
    for m in WIN_PATH_RE.finditer(command_line):
        raw = (m.group(1) or m.group(2) or m.group(3) or "").rstrip(".,;:)]}")
        raw = re.sub(r"(?i)\$env:USERPROFILE", lambda _: userprofile, raw)
        raw = re.sub(r"(?i)%USERPROFILE%", lambda _: userprofile, raw)
        norm = normalize_path(raw)
        if not norm or is_self_audit_path(norm):
            continue
        key = os.path.normcase(norm)
        if key not in seen:
            seen.add(key)
            out.append(norm)
        if len(out) >= 15:
            break
    return out


def capture_explicit_paths(paths: list[str]) -> dict[str, list[int]]:
    snap: dict[str, list[int]] = {}
    for p in paths:
        if is_self_audit_path(p):
            continue
        try:
            if os.path.isfile(p):
                st = os.stat(p)
                snap[p] = [st.st_mtime_ns, st.st_size]
            elif os.path.isdir(p) and not _is_too_broad_dir(p):
                # Shallow immediate children scan for explicitly referenced folders
                with os.scandir(p) as it:
                    for idx, entry in enumerate(it):
                        if idx >= 150:
                            break
                        if entry.is_file(follow_symlinks=False) and not is_self_audit_path(entry.path):
                            st = entry.stat(follow_symlinks=False)
                            snap[entry.path] = [st.st_mtime_ns, st.st_size]
            else:
                # Target may not exist yet (will be created by command); watch parent shallowly if safe
                parent = os.path.dirname(p)
                if parent and os.path.isdir(parent) and not _is_too_broad_dir(parent):
                    if os.path.exists(p):
                        st = os.stat(p)
                        snap[p] = [st.st_mtime_ns, st.st_size]
        except OSError:
            continue
    return snap


def capture_packages_snapshot(command_line: str) -> dict[str, str]:
    """Fast dist-info scan when command invokes pip/conda/uv package installs."""
    if not PKG_TRIGGER_RE.search(command_line or ""):
        return {}
    pkgs: dict[str, str] = {}
    dirs: list[str] = []
    try:
        dirs.extend(site.getsitepackages())
    except Exception:
        pass
    try:
        user_site = site.getusersitepackages()
        if user_site:
            dirs.append(user_site)
    except Exception:
        pass
    for d in dict.fromkeys(dirs):
        if not d or not os.path.isdir(d):
            continue
        try:
            with os.scandir(d) as it:
                for entry in it:
                    name = entry.name
                    if name.endswith(".dist-info"):
                        stem = name[: -len(".dist-info")]
                        if "-" in stem:
                            pkg, ver = stem.rsplit("-", 1)
                            pkgs[pkg.lower()] = ver
                        else:
                            pkgs[stem.lower()] = ""
        except OSError:
            continue
    return pkgs


def capture_command_snapshot(
    command_line: str,
    cwd: str,
    workspace_paths: list[str],
) -> dict[str, Any]:
    scan_dirs: list[str] = []
    for d in [cwd, *(workspace_paths or [])]:
        if d:
            norm = normalize_path(d)
            if os.path.isdir(norm) and norm not in scan_dirs:
                scan_dirs.append(norm)

    ws_files: dict[str, list[int]] = {}
    for d in scan_dirs[:2]:
        ws_files.update(_scan_dir_lightweight(d, max_files=3000, time_budget_ms=100.0))

    explicit = extract_command_paths(command_line)
    explicit_files = capture_explicit_paths(explicit)

    return {
        "env": capture_env_snapshot(),
        "startup": capture_startup_snapshot(),
        "config": capture_config_snapshot(),
        "git": capture_git_snapshots(scan_dirs),
        "ws_files": ws_files,
        "explicit_paths": explicit,
        "explicit_files": explicit_files,
        "packages": capture_packages_snapshot(command_line),
    }


def _file_scope(path_str: str, workspace_paths: list[str]) -> str:
    if is_config_path(path_str):
        return "config"
    if is_artifact_path(path_str):
        return "file"
    if workspace_paths and is_inside_any(path_str, workspace_paths):
        return "workspace"
    if workspace_paths:
        return "outside_workspace"
    return "file"


def _diff_file_maps(
    before: dict[str, list[int]],
    after: dict[str, list[int]],
    workspace_paths: list[str],
    *,
    force_scope: str | None = None,
    seen_targets: set[str],
) -> list[dict[str, Any]]:
    effects: list[dict[str, Any]] = []
    all_keys = set(before.keys()) | set(after.keys())
    for path in sorted(all_keys):
        if is_self_audit_path(path):
            continue
        norm_key = os.path.normcase(normalize_path(path))
        if norm_key in seen_targets:
            continue
        b = before.get(path)
        a = after.get(path)
        scope = force_scope or _file_scope(path, workspace_paths)
        if b is None and a is not None:
            seen_targets.add(norm_key)
            et = "config_created" if scope == "config" else "file_created"
            effects.append(
                {
                    "effect_type": et,
                    "scope": scope,
                    "target": path,
                    "detail": f"新建文件 ({a[1]} B)",
                    "before_meta": {"exists": False},
                    "after_meta": {"exists": True, "size": a[1]},
                }
            )
        elif b is not None and a is None:
            seen_targets.add(norm_key)
            et = "config_deleted" if scope == "config" else "file_deleted"
            effects.append(
                {
                    "effect_type": et,
                    "scope": scope,
                    "target": path,
                    "detail": f"删除文件 (原 {b[1]} B)",
                    "before_meta": {"exists": True, "size": b[1]},
                    "after_meta": {"exists": False},
                }
            )
        elif b is not None and a is not None and (b[0] != a[0] or b[1] != a[1]):
            seen_targets.add(norm_key)
            delta = a[1] - b[1]
            sign = "+" if delta >= 0 else ""
            et = "config_modified" if scope == "config" else "file_modified"
            effects.append(
                {
                    "effect_type": et,
                    "scope": scope,
                    "target": path,
                    "detail": f"修改文件 ({b[1]} B -> {a[1]} B, {sign}{delta} B)",
                    "before_meta": {"size": b[1]},
                    "after_meta": {"size": a[1]},
                }
            )
    return effects


def diff_file_tool(
    before: dict[str, Any],
    after: dict[str, Any],
    workspace_paths: list[str],
    *,
    is_append: bool = False,
) -> list[dict[str, Any]]:
    path = after.get("path") or before.get("path") or ""
    if not path or is_self_audit_path(path):
        return []
    scope = _file_scope(path, workspace_paths)
    b_exists = bool(before.get("exists"))
    a_exists = bool(after.get("exists"))
    b_size = int(before.get("size", 0))
    a_size = int(after.get("size", 0))

    if not b_exists and a_exists:
        et = "config_created" if scope == "config" else "file_created"
        return [
            {
                "effect_type": et,
                "scope": scope,
                "target": path,
                "detail": f"新建文件 ({a_size} B)",
                "before_meta": before,
                "after_meta": after,
            }
        ]
    if b_exists and not a_exists:
        et = "config_deleted" if scope == "config" else "file_deleted"
        return [
            {
                "effect_type": et,
                "scope": scope,
                "target": path,
                "detail": f"删除文件 (原 {b_size} B)",
                "before_meta": before,
                "after_meta": after,
            }
        ]
    if b_exists and a_exists:
        changed = (
            before.get("sha256") != after.get("sha256")
            or b_size != a_size
            or before.get("mtime_ns") != after.get("mtime_ns")
        )
        if changed:
            delta = a_size - b_size
            sign = "+" if delta >= 0 else ""
            if scope == "config":
                et = "config_modified"
            elif is_append:
                et = "file_appended"
            else:
                et = "file_modified"
            return [
                {
                    "effect_type": et,
                    "scope": scope,
                    "target": path,
                    "detail": f"修改文件 ({b_size} B -> {a_size} B, {sign}{delta} B)",
                    "before_meta": before,
                    "after_meta": after,
                }
            ]
    return []


def diff_command_snapshots(
    before: dict[str, Any],
    after: dict[str, Any],
    workspace_paths: list[str],
) -> list[dict[str, Any]]:
    effects: list[dict[str, Any]] = []
    seen_file_targets: set[str] = set()

    # 1. User Environment Variables (HKCU\Environment)
    b_env = before.get("env", {})
    a_env = after.get("env", {})
    for k in sorted(set(b_env) | set(a_env)):
        bv = b_env.get(k)
        av = a_env.get(k)
        if bv is None and av is not None:
            effects.append(
                {
                    "effect_type": "env_added",
                    "scope": "env",
                    "target": f"HKCU\\Environment\\{k}",
                    "detail": f"新增用户环境变量 = {_mask_if_sensitive(k, av[0])}",
                    "before_meta": {},
                    "after_meta": {"value": _mask_if_sensitive(k, av[0])},
                }
            )
        elif bv is not None and av is None:
            effects.append(
                {
                    "effect_type": "env_deleted",
                    "scope": "env",
                    "target": f"HKCU\\Environment\\{k}",
                    "detail": f"删除用户环境变量 (原值: {_mask_if_sensitive(k, bv[0])})",
                    "before_meta": {"value": _mask_if_sensitive(k, bv[0])},
                    "after_meta": {},
                }
            )
        elif bv != av:
            effects.append(
                {
                    "effect_type": "env_modified",
                    "scope": "env",
                    "target": f"HKCU\\Environment\\{k}",
                    "detail": f"修改用户环境变量: {_mask_if_sensitive(k, bv[0])} -> {_mask_if_sensitive(k, av[0])}",
                    "before_meta": {"value": _mask_if_sensitive(k, bv[0])},
                    "after_meta": {"value": _mask_if_sensitive(k, av[0])},
                }
            )

    # 2. Startup Registry & Startup Folder
    b_st = before.get("startup", {})
    a_st = after.get("startup", {})
    for bucket, prefix in (
        ("run", r"HKCU\...\Run\\"),
        ("run_once", r"HKCU\...\RunOnce\\"),
        ("startup_folder", r"StartupFolder\\"),
    ):
        bm = b_st.get(bucket, {})
        am = a_st.get(bucket, {})
        for k in sorted(set(bm) | set(am)):
            bv = bm.get(k)
            av = am.get(k)
            if bv is None and av is not None:
                effects.append(
                    {
                        "effect_type": "startup_added",
                        "scope": "startup",
                        "target": f"{prefix}{k}",
                        "detail": f"新增开机启动项: {av[0] if isinstance(av, list) else av}",
                    }
                )
            elif bv is not None and av is None:
                effects.append(
                    {
                        "effect_type": "startup_deleted",
                        "scope": "startup",
                        "target": f"{prefix}{k}",
                        "detail": f"删除开机启动项: {bv[0] if isinstance(bv, list) else bv}",
                    }
                )
            elif bv != av:
                effects.append(
                    {
                        "effect_type": "startup_modified",
                        "scope": "startup",
                        "target": f"{prefix}{k}",
                        "detail": f"修改开机启动项: {bv} -> {av}",
                    }
                )

    # 3. Antigravity Global Config (~/.gemini/config)
    effects.extend(
        _diff_file_maps(
            before.get("config", {}),
            after.get("config", {}),
            workspace_paths,
            force_scope="config",
            seen_targets=seen_file_targets,
        )
    )

    # 4. Workspace / CWD lightweight scan
    effects.extend(
        _diff_file_maps(
            before.get("ws_files", {}),
            after.get("ws_files", {}),
            workspace_paths,
            seen_targets=seen_file_targets,
        )
    )

    # 5. Explicitly referenced paths in CommandLine
    effects.extend(
        _diff_file_maps(
            before.get("explicit_files", {}),
            after.get("explicit_files", {}),
            workspace_paths,
            seen_targets=seen_file_targets,
        )
    )

    # 6. Git status changes (captures files missed by capped directory scans)
    b_git = before.get("git", {})
    a_git = after.get("git", {})
    for root in sorted(set(b_git) | set(a_git)):
        bm = b_git.get(root, {})
        am = a_git.get(root, {})
        for rel in sorted(set(bm) | set(am)):
            bs = bm.get(rel)
            as_ = am.get(rel)
            if bs == as_:
                continue
            full_path = normalize_path(os.path.join(root, rel))
            norm_key = os.path.normcase(full_path)
            if norm_key in seen_file_targets:
                continue
            seen_file_targets.add(norm_key)
            effects.append(
                {
                    "effect_type": "git_change",
                    "scope": "git",
                    "target": full_path,
                    "detail": f"Git 状态变更: {bs or '(clean)'} -> {as_ or '(clean)'}",
                }
            )

    # 7. Python Packages diff (only present when pkg command detected)
    b_pkg = before.get("packages", {})
    a_pkg = after.get("packages", {})
    if b_pkg or a_pkg:
        for pkg in sorted(set(b_pkg) | set(a_pkg)):
            bv = b_pkg.get(pkg)
            av = a_pkg.get(pkg)
            if bv is None and av is not None:
                effects.append(
                    {
                        "effect_type": "pkg_installed",
                        "scope": "package",
                        "target": pkg,
                        "detail": f"安装 Python 包 {pkg}=={av}",
                    }
                )
            elif bv is not None and av is None:
                effects.append(
                    {
                        "effect_type": "pkg_removed",
                        "scope": "package",
                        "target": pkg,
                        "detail": f"卸载 Python 包 {pkg} (原 {bv})",
                    }
                )
            elif bv != av:
                effects.append(
                    {
                        "effect_type": "pkg_updated",
                        "scope": "package",
                        "target": pkg,
                        "detail": f"更新 Python 包 {pkg}: {bv} -> {av}",
                    }
                )

    # Cap total side effects per single command so massive `npm install` or `git checkout` doesn't flood DB
    if len(effects) > 200:
        overflow = len(effects) - 200
        effects = effects[:200]
        effects.append(
            {
                "effect_type": "file_modified",
                "scope": "workspace",
                "target": "(更多变更已折叠)",
                "detail": f"该命令额外触发了 {overflow} 项文件/状态变更（为保持日志精简已折叠）",
            }
        )
    return effects


def save_pending_state(call_key: str, payload: dict[str, Any]) -> None:
    p = get_pending_dir() / f"{_safe_id(call_key)}.json"
    tmp = p.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False)
    os.replace(tmp, p)


def pop_pending_state(call_key: str) -> dict[str, Any] | None:
    p = get_pending_dir() / f"{_safe_id(call_key)}.json"
    if not p.is_file():
        return None
    try:
        with open(p, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception:
        data = None
    try:
        p.unlink(missing_ok=True)
    except OSError:
        pass
    return data


def prune_stale_pending(max_age_seconds: int = 86400) -> None:
    d = get_pending_dir()
    cutoff = time.time() - max_age_seconds
    try:
        for entry in os.scandir(d):
            if entry.is_file():
                try:
                    if entry.stat().st_mtime < cutoff:
                        os.unlink(entry.path)
                except OSError:
                    pass
    except OSError:
        pass
