"""Tool-call classification, risk analysis, prompt cleaning, and diff formatting."""

from __future__ import annotations

import difflib
import hashlib
import os
import re
from typing import Any

from paths import is_artifact_path, is_config_path, is_inside_any, normalize_path

FILE_WRITE_TOOLS = {"write_file", "write_to_file"}
FILE_EDIT_TOOLS = {"edit_file", "replace_file_content", "multi_replace_file_content"}
FILE_DELETE_TOOLS = {"delete_file", "remove_file"}
COMMAND_TOOLS = {"run_command", "execute_command", "run_shell_command"}
SCHEDULE_TOOLS = {"schedule"}
MEDIA_TOOLS = {"generate_image", "image-generator"}
SUBAGENT_TOOLS = {
    "invoke_subagent",
    "define_subagent",
    "send_message",
    "manage_subagents",
    "run_workflow",
    "swarm",
}
READ_ONLY_TOOLS = {
    "read_file",
    "view_file",
    "view_file_outline",
    "view_code_item",
    "list_dir",
    "find_by_name",
    "grep_search",
    "search_web",
    "search_marketplace",
    "list_resources",
    "read_resource",
    "list_plugin_accounts",
    "update_focus",
    "update_steps",
    "ask_question",
    "command_status",
}

DESTRUCTIVE_RE = re.compile(
    r"(?i)(?:^|[\s;|&(])("
    r"rm\s+-[^\s]*r|rm\s+-[^\s]*f|remove-item|del\s+|erase\s+|rmdir|rd\s+/s|"
    r"format-volume|clear-disk|diskpart|reg\s+delete|schtasks\s+/delete|"
    r"git\s+reset\s+--hard|git\s+clean\s+-[^\s]*f|git\s+push\s+[^\n]*--force|"
    r"taskkill|stop-process|drop\s+table|truncate\s+table|shutdown\b|restart-computer"
    r")"
)

SYSTEM_REG_ENV_RE = re.compile(
    r"(?i)("
    r"\breg\s+(add|delete|import)\b|\bsetx\b|\bschtasks\b|\bsc\.exe\b|\bnetsh\b|"
    r"\bset-itemproperty\b|\bnew-itemproperty\b|\bremove-itemproperty\b|"
    r"HKLM:|HKCU:|HKEY_LOCAL_MACHINE|HKEY_CURRENT_USER|"
    r"SetEnvironmentVariable|New-Service|Set-Service|Start-Process[^\n]*-Verb\s+RunAs|"
    r"Set-ExecutionPolicy|Add-MpPreference|net\s+user|net\s+localgroup"
    r")"
)

PKG_CMD_RE = re.compile(
    r"(?i)(?:^|[\s;|&(])("
    r"(?:python\s+-m\s+)?pip(?:3)?\s+(?:install|uninstall|upgrade)|"
    r"conda\s+(?:install|remove|uninstall|create|update)|"
    r"uv\s+(?:pip\s+install|pip\s+uninstall|add|remove|tool\s+install)|"
    r"(?:npm|pnpm|yarn)\s+(?:install|i|add|remove|uninstall|update)\b|"
    r"(?:winget|choco|scoop)\s+(?:install|uninstall|upgrade|remove)\b|"
    r"cargo\s+install\b|dotnet\s+tool\s+(?:install|uninstall)\b"
    r")"
)

GIT_WRITE_RE = re.compile(
    r"(?i)(?:^|[\s;|&(])git\s+(?:commit|push|pull|merge|rebase|checkout|switch|reset|revert|cherry-pick|stash|tag|init|clone|add|rm|mv|branch\s+-[dDmM]|clean|config)\b"
)

NETWORK_RE = re.compile(
    r"(?i)("
    r"\b(?:Invoke-WebRequest|Invoke-RestMethod|iwr|irm|curl|wget|ssh|scp|sftp)\b|"
    r"\bgit\s+(?:clone|fetch|pull|push)\b|"
    r"\b(?:pip|pip3|npm|pnpm|yarn|conda|winget|choco|scoop)\s+install\b"
    r")"
)

# Heuristics for commands that are very likely pure read-only inspection
WRITE_OPERATORS_RE = re.compile(
    r"(?i)("
    r"(?<!2)(?<!1)>{1,2}(?!\s*nul\b)(?!\s*&)|"
    r"\b(?:Out-File|Set-Content|Add-Content|New-Item|Remove-Item|Move-Item|Copy-Item|Rename-Item|"
    r"Clear-Content|Set-ItemProperty|New-ItemProperty|Remove-ItemProperty|"
    r"mkdir|md|ni|ri|rm|mv|cp|ren|del|rmdir|touch|tee|sed\s+-i|"
    r"WriteAllText|WriteAllBytes|WriteAllLines|"
    r"setx|reg\s+(?:add|delete|import)|schtasks|taskkill|Stop-Process|Start-Process|"
    r"npm|pnpm|yarn|pip|pip3|conda|winget|choco|scoop)\b"
    r")"
)

READONLY_CMD_HEAD_RE = re.compile(
    r"(?i)^\s*(?:"
    r"get-childitem|gci|dir|ls|get-content|gc|cat|type|get-item|get-location|pwd|"
    r"get-command|gcm|where(?:\.exe)?|which|select-string|findstr|grep|rg|"
    r"get-process|get-service|systeminfo|whoami|hostname|ver|ipconfig|netstat|"
    r"test-path|write-output|echo|"
    r"git\s+(?:status|log|diff|show|branch(?!\s+-[dDmM])|rev-parse|remote\s+-v|describe|ls-files)|"
    r"(?:python|py|node|npm|git|dotnet|go|cargo|java)\s+--?version"
    r")\b"
)

EXIT_CODE_RE = re.compile(r"Command exited with code\s+(-?\d+)")


def clean_user_prompt(raw: str, max_len: int = 400) -> str:
    if not raw:
        return ""
    text = raw
    m = re.search(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", text, re.DOTALL)
    if m:
        text = m.group(1)
    text = re.sub(r"<ADDITIONAL_METADATA>.*?</ADDITIONAL_METADATA>", "", text, flags=re.DOTALL)
    text = re.sub(r"<USER_SETTINGS_CHANGE>.*?</USER_SETTINGS_CHANGE>", "", text, flags=re.DOTALL)
    text = " ".join(text.split())
    if len(text) > max_len:
        return text[: max_len - 1] + "…"
    return text


def parse_exit_code(result_text: str) -> int | None:
    if not result_text:
        return None
    m = EXIT_CODE_RE.search(result_text)
    if m:
        try:
            return int(m.group(1))
        except ValueError:
            return None
    return None


def _truncate(s: str, max_len: int) -> str:
    if not s or len(s) <= max_len:
        return s
    return s[:max_len] + f"\n... [已截断，共 {len(s)} 字符]"


def sanitize_args(tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
    """Return a compact, database-friendly copy of tool arguments."""
    if not isinstance(args, dict):
        return {}
    out: dict[str, Any] = {}
    for k, v in args.items():
        if tool_name in FILE_WRITE_TOOLS and k in ("Content", "CodeContent") and isinstance(v, str):
            out[f"{k}_length"] = len(v)
            out[f"{k}_sha256"] = hashlib.sha256(v.encode("utf-8", errors="replace")).hexdigest()[:16]
            out[f"{k}_preview"] = _truncate(v, 1200)
        elif tool_name in FILE_EDIT_TOOLS and k == "Edits" and isinstance(v, list):
            compact_edits = []
            for item in v[:20]:
                if isinstance(item, dict):
                    compact_edits.append(
                        {
                            "Target": _truncate(str(item.get("Target", "")), 2000),
                            "Replacement": _truncate(str(item.get("Replacement", "")), 2000),
                        }
                    )
            out[k] = compact_edits
        elif isinstance(v, str):
            limit = 16000 if (tool_name in COMMAND_TOOLS and k == "CommandLine") else 3000
            out[k] = _truncate(v, limit)
        else:
            out[k] = v
    return out


def sanitize_result(tool_name: str, result_text: str) -> str:
    if not result_text:
        return ""
    if tool_name in READ_ONLY_TOOLS:
        return _truncate(result_text, 400)
    return _truncate(result_text, 8000)


def build_diff_preview(tool_name: str, args: dict[str, Any], target_path: str) -> str:
    if not isinstance(args, dict):
        return ""
    name = os.path.basename(target_path) if target_path else "file"

    if tool_name in FILE_EDIT_TOOLS:
        chunks: list[str] = []
        edits = args.get("Edits")
        if isinstance(edits, list) and edits:
            for idx, item in enumerate(edits[:12], 1):
                if not isinstance(item, dict):
                    continue
                t = str(item.get("Target", ""))
                r = str(item.get("Replacement", ""))
                diff = list(
                    difflib.unified_diff(
                        t.splitlines(),
                        r.splitlines(),
                        fromfile=f"{name} (修改前 #{idx})",
                        tofile=f"{name} (修改后 #{idx})",
                        lineterm="",
                        n=2,
                    )
                )
                if diff:
                    chunks.append("\n".join(diff))
        elif "Target" in args or "Replacement" in args:
            t = str(args.get("Target", ""))
            r = str(args.get("Replacement", ""))
            diff = list(
                difflib.unified_diff(
                    t.splitlines(),
                    r.splitlines(),
                    fromfile=f"{name} (修改前)",
                    tofile=f"{name} (修改后)",
                    lineterm="",
                    n=2,
                )
            )
            if diff:
                chunks.append("\n".join(diff))
        elif "TargetContent" in args or "ReplacementContent" in args:
            t = str(args.get("TargetContent", ""))
            r = str(args.get("ReplacementContent", ""))
            diff = list(
                difflib.unified_diff(
                    t.splitlines(),
                    r.splitlines(),
                    fromfile=f"{name} (修改前)",
                    tofile=f"{name} (修改后)",
                    lineterm="",
                    n=2,
                )
            )
            if diff:
                chunks.append("\n".join(diff))
        return _truncate("\n\n".join(chunks), 6000)

    if tool_name in FILE_WRITE_TOOLS:
        content = args.get("Content") or args.get("CodeContent") or ""
        if isinstance(content, str) and content:
            lines = content.splitlines()
            preview = "\n".join(f"+ {ln}" for ln in lines[:40])
            if len(lines) > 40:
                preview += f"\n... (共 {len(lines)} 行, {len(content)} 字符)"
            return _truncate(preview, 4000)
    return ""


def extract_target_path(tool_name: str, args: dict[str, Any]) -> str:
    if not isinstance(args, dict):
        return ""
    for key in ("Path", "TargetFile", "AbsolutePath", "path", "file_path", "ScriptPath"):
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            return normalize_path(val)
    return ""


def is_command_likely_readonly(cmd: str) -> bool:
    if not cmd or not cmd.strip():
        return True
    if WRITE_OPERATORS_RE.search(cmd):
        return False
    if DESTRUCTIVE_RE.search(cmd) or SYSTEM_REG_ENV_RE.search(cmd) or PKG_CMD_RE.search(cmd) or GIT_WRITE_RE.search(cmd):
        return False
    lines = [ln.strip() for ln in cmd.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    if not lines:
        return True
    # Conservative: only mark readonly if every non-empty line looks read-only
    return all(READONLY_CMD_HEAD_RE.match(ln) for ln in lines)


def classify_tool_call(
    tool_name: str,
    args: dict[str, Any],
    *,
    cwd: str = "",
    workspace_paths: list[str] | None = None,
    error: str = "",
    exit_code: int | None = None,
    side_effects: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    ws = [normalize_path(p) for p in (workspace_paths or []) if p]
    if cwd and not ws:
        ws = [normalize_path(cwd)]

    target_path = extract_target_path(tool_name, args)
    command_line = ""
    if tool_name in COMMAND_TOOLS and isinstance(args, dict):
        command_line = str(args.get("CommandLine") or args.get("command") or "").strip()

    tags: list[str] = []
    category = "read_only"
    subcategory = ""
    is_mutation = False
    risk_level = "info"
    summary = f"调用工具 {tool_name}"

    if tool_name in FILE_WRITE_TOOLS:
        category = "file_write"
        is_mutation = True
        risk_level = "low"
        if args.get("Append"):
            subcategory = "file_appended"
            verb = "追加写入文件"
        elif args.get("Overwrite"):
            subcategory = "file_overwritten"
            verb = "覆盖写入文件"
        else:
            subcategory = "file_created"
            verb = "创建/写入文件"
        base = os.path.basename(target_path) if target_path else "(未知路径)"
        summary = f"{verb}: {base}"
    elif tool_name in FILE_EDIT_TOOLS:
        category = "file_edit"
        subcategory = "file_modified"
        is_mutation = True
        risk_level = "low"
        base = os.path.basename(target_path) if target_path else "(未知路径)"
        edits = args.get("Edits") if isinstance(args, dict) else None
        if isinstance(edits, list) and len(edits) > 1:
            summary = f"编辑文件 ({len(edits)} 处): {base}"
        else:
            summary = f"编辑文件: {base}"
    elif tool_name in FILE_DELETE_TOOLS:
        category = "file_delete"
        subcategory = "file_deleted"
        is_mutation = True
        risk_level = "high"
        tags.append("destructive")
        base = os.path.basename(target_path) if target_path else "(未知路径)"
        summary = f"删除文件: {base}"
    elif tool_name in COMMAND_TOOLS:
        category = "command"
        is_mutation = True
        risk_level = "low"
        tool_summary = str(args.get("toolSummary") or "").strip() if isinstance(args, dict) else ""
        first_line = command_line.splitlines()[0].strip() if command_line else ""
        short_cmd = (first_line[:90] + "…") if len(first_line) > 90 else first_line
        summary = f"执行命令: {tool_summary}" if tool_summary else f"执行命令: {short_cmd}"

        if args.get("IsDaemon"):
            tags.append("background_daemon")
        if DESTRUCTIVE_RE.search(command_line):
            tags.append("destructive")
            risk_level = "high"
        if SYSTEM_REG_ENV_RE.search(command_line):
            tags.append("elevated_or_registry")
            risk_level = "high"
            subcategory = "command_system"
        if PKG_CMD_RE.search(command_line):
            tags.append("pkg_install")
            risk_level = "medium" if risk_level != "high" else "high"
            subcategory = subcategory or "command_pkg"
        if GIT_WRITE_RE.search(command_line):
            tags.append("git_write")
            risk_level = "medium" if risk_level == "low" else risk_level
            subcategory = subcategory or "command_git"
        if NETWORK_RE.search(command_line):
            tags.append("network")
        if not subcategory:
            if is_command_likely_readonly(command_line):
                subcategory = "command_readonly"
                risk_level = "info"
            else:
                subcategory = "command_mutating"
                risk_level = "medium" if risk_level == "low" else risk_level
    elif tool_name in SCHEDULE_TOOLS:
        category = "schedule"
        subcategory = "cron" if args.get("CronExpression") else "timer"
        is_mutation = True
        risk_level = "medium"
        tags.append("background_daemon")
        expr = args.get("CronExpression") or f"{args.get('DurationSeconds', '?')}s"
        summary = f"创建定时/计划任务 ({expr})"
    elif tool_name in MEDIA_TOOLS:
        category = "media"
        subcategory = "image_generated"
        is_mutation = True
        risk_level = "low"
        summary = f"生成图片: {args.get('ImageName') or args.get('Prompt', '')[:40]}"
    elif tool_name == "manage_task":
        action = str(args.get("Action") or "").lower()
        if action in ("kill", "send_input"):
            category = "command"
            subcategory = f"task_{action}"
            is_mutation = True
            risk_level = "medium" if action == "kill" else "low"
            summary = f"后台任务操作 ({action}): {args.get('TaskId', '')}"
        else:
            category = "read_only"
            subcategory = f"task_{action}"
            summary = f"查看后台任务 ({action})"
    elif tool_name == "call_mcp_tool" or tool_name.startswith("mcp_"):
        category = "mcp"
        lower_name = tool_name.lower()
        mcp_sub = str(args.get("ToolName") or tool_name)
        is_ro_mcp = any(
            tok in mcp_sub.lower()
            for tok in ("list_", "get_", "read_", "search_", "take_snapshot", "snapshot", "query", "status")
        )
        is_mutation = not is_ro_mcp
        risk_level = "low" if is_mutation else "info"
        subcategory = "mcp_read" if is_ro_mcp else "mcp_action"
        summary = f"MCP 调用: {mcp_sub}"
    elif tool_name == "webview_browser" or tool_name.startswith("browser_"):
        category = "browser"
        subcategory = "browser_action"
        is_mutation = False
        risk_level = "info"
        summary = f"浏览器操作: {args.get('intention', tool_name)[:60]}"
    elif tool_name in SUBAGENT_TOOLS:
        category = "subagent"
        subcategory = tool_name
        is_mutation = tool_name == "run_workflow"
        risk_level = "low" if is_mutation else "info"
        role = args.get("Role") or args.get("Description") or ""
        summary = f"子代理/工作流 ({tool_name})" + (f": {str(role)[:50]}" if role else "")
    elif tool_name in READ_ONLY_TOOLS:
        category = "read_only"
        subcategory = tool_name
        is_mutation = False
        risk_level = "info"
        if tool_name == "read_file" and target_path:
            summary = f"读取文件: {os.path.basename(target_path)}"
        elif tool_name == "search_web":
            summary = f"网页搜索: {str(args.get('query', ''))[:60]}"
        else:
            summary = f"只读操作: {tool_name}"
    else:
        category = "mcp" if "_" in tool_name else "read_only"
        is_mutation = False
        risk_level = "info"
        summary = f"工具调用: {tool_name}"

    # Check path scopes for file operations
    if target_path and is_mutation:
        if is_config_path(target_path):
            tags.append("config_change")
            category = "system_config"
            if risk_level in ("info", "low"):
                risk_level = "medium"
        if is_artifact_path(target_path):
            tags.append("artifact")
        elif ws and not is_inside_any(target_path, ws):
            tags.append("outside_workspace")
            if risk_level == "low":
                risk_level = "medium"

    # Upgrade tags/risk based on actually observed side effects!
    effects = side_effects or []
    if effects:
        is_mutation = True
        if subcategory == "command_readonly":
            subcategory = "command_mutating"
            if risk_level == "info":
                risk_level = "low"
        for eff in effects:
            sc = eff.get("scope", "")
            et = eff.get("effect_type", "")
            if sc == "env":
                tags.append("env_change")
                risk_level = "high"
            elif sc == "startup":
                tags.append("startup_change")
                risk_level = "high"
            elif sc == "config":
                tags.append("config_change")
                if risk_level in ("info", "low"):
                    risk_level = "medium"
            elif sc == "package":
                tags.append("pkg_install")
                if risk_level in ("info", "low"):
                    risk_level = "medium"
            elif sc == "outside_workspace":
                tags.append("outside_workspace")
                if risk_level in ("info", "low"):
                    risk_level = "medium"
            if et == "file_deleted":
                tags.append("destructive")
                if risk_level in ("info", "low"):
                    risk_level = "medium"

    if error or (exit_code is not None and exit_code != 0):
        tags.append("failed")

    # Deduplicate tags preserving order
    dedup_tags = list(dict.fromkeys(tags))

    return {
        "category": category,
        "subcategory": subcategory,
        "is_mutation": is_mutation,
        "risk_level": risk_level,
        "tags": dedup_tags,
        "summary": summary,
        "target_path": target_path,
        "command_line": command_line,
    }
