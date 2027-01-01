"""Shared document inputs and impossible file calls, checked off-loop."""

from __future__ import annotations

import ast
import logging
from pathlib import Path, PureWindowsPath
from typing import Any

logger = logging.getLogger(__name__)


def workspace_file(path: str) -> tuple[Path | None, str | None]:
    """Resolve a workspace-relative/absolute path with strict containment."""
    try:
        from kazma_core.workspace.binding import resolve_active_root, resolve_tool_path

        root = resolve_active_root().resolve()
    except Exception:  # pragma: no cover - defensive
        return None, "Error: workspace is unavailable"
    candidate = resolve_tool_path(path, root=root)
    try:
        candidate.relative_to(root)
    except ValueError:
        return None, f"Error: path is outside the active workspace: {path}"
    from kazma_core.store_registry import is_kazma_store, store_refusal

    # The workspace can be the install folder, which holds Kazma's .env
    # (audit 2026-11, FA-001).
    if is_kazma_store(candidate):
        return None, f"Safety: {store_refusal(candidate, door='the document tools')}"
    if not candidate.is_file():
        return None, f"Error: file not found: {path}"
    return candidate, None


def _host_lookup(code: str) -> bool:
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError):
        return False
    paths = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant):
            if _host_path(node.value.value):
                paths.update(t.id for t in node.targets if isinstance(t, ast.Name))
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call):
            continue
        name = getattr(call.func, "attr", getattr(call.func, "id", ""))
        if name not in {"open", "Path", "PdfReader", "Document", "exists", "isfile", "listdir",
                        "walk", "scandir", "glob", "iglob", "stat", "getsize", "read_pdf"}:
            continue
        for arg in [*call.args, *(kw.value for kw in call.keywords)]:
            if isinstance(arg, ast.Name) and arg.id in paths:
                return True
            if isinstance(arg, ast.Constant) and _host_path(arg.value):
                return True
    return False


def _host_path(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    return PureWindowsPath(value).is_absolute() or value.startswith(
        ("/mnt/data", "/Users/", "/home/", "/attachments/", "/media/")
    ) or "/attachments/" in value


def path_refusal(raw: str) -> str | None:
    """Why no file is written at *raw*, or None. In Kazma's install the owner's switch can allow an approved write."""
    from kazma_core.safety.deployment_policy import policy_read_failures
    from kazma_core.workspace.path_policy import check_path_access, denied_message

    try:
        access = check_path_access(raw, "write") if raw else None
    except policy_read_failures():
        logger.warning("[file_write] Path policy unavailable before approval. The tool will check it.")
        return None
    if access is None or access.allowed or access.via == "install":
        return None
    return denied_message(raw, "write", result=access)


def file_refusal(name: str, args: dict[str, Any]) -> str | None:
    if name == "file_write":
        from kazma_core.safety.deployment_policy import policy_read_failures
        from kazma_core.tools.text_newlines import encoding_refusal, save_refusal
        from kazma_core.workspace.path_policy import check_path_access

        raw, text = str(args.get("path") or ""), str(args.get("content") or "")
        if why := encoding_refusal(args.get("encoding"), text):
            return why.removeprefix("Error: ")
        if raw and "\ufffd" in text:
            try:
                access = check_path_access(raw, "write")
            except policy_read_failures():
                logger.warning("[file_write] Path policy unavailable before approval. The tool will check it.")
                return None
            if access.allowed:
                return save_refusal(Path(access.resolved), raw, before_card=True) or None
        return None
    if name == "document_import":
        return workspace_file(str(args.get("path") or ""))[1]
    if name == "convert_document":
        from kazma_core.documents.renderers import builtin_plugins
        from kazma_core.workspace.binding import resolve_tool_path
        from kazma_core.agent.tool_registry import _workspace_scope_error

        raw = str(args.get("file_path") or "")
        source = Path(raw).suffix.lower().lstrip(".")
        target = str(args.get("target_format") or "").lower().strip().lstrip(".")
        if source == target == "pdf":
            return "PDF to PDF is not a conversion. Use pdf_optimize for print or size."
        if not any(f"convert:{source}:{target}" in p.operations for p in builtin_plugins()):
            return "Unsupported conversion. Explain the limitation and ask before changing the request."
        from kazma_core.safety.file_task import input_path, received_here

        if input_path(raw) or received_here(raw):
            return None
        path = resolve_tool_path(raw)
        return _workspace_scope_error(path, raw, "document conversion reads") or (
            None if path.is_file() else "Conversion source file not found."
        )
    if name.startswith("mcp__"):
        from kazma_core.mcp.manager import _mcp_raw_tool_name, _path_arguments, mcp_path_preflight
        from kazma_core.workspace.binding import resolve_tool_path

        tool = _mcp_raw_tool_name(name)
        denied = mcp_path_preflight(tool, args, chat=True)
        if denied:
            return str(denied["content"])
        if tool in {"read_file", "read_text_file", "read_multiple_files", "read_media_file"}:
            if any(not resolve_tool_path(path).is_file() for path in _path_arguments(args)[0]):
                return "MCP input file not found."
    elif _host_lookup(str(args.get("code") or "")):
        from kazma_core.sandbox.e2b import e2b_enabled
        from kazma_core.tools.code_exec import use_docker_jail

        if use_docker_jail() or e2b_enabled():
            return "The sandbox cannot see host files or attachments. Use the native document tools."
    return None
