"""MCP server management UI routes for the Kazma WebUI.

Provides a visual interface for managing MCP servers — add, remove,
start, stop, test connections, and view available tools.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from kazma_ui.models import MCPServerAddRequest, MCPServerTestRequest
from kazma_core.errors import refusal_message, safe_error
from kazma_core.mcp import command_key

if TYPE_CHECKING:
    from kazma_core.agent import KazmaAgent

logger = logging.getLogger(__name__)

__all__ = ["create_mcp_router"]


def _read_client_stderr(client: Any) -> str:
    """Best-effort capture of an MCPClient subprocess's stderr.

    Many MCP server failures (bad API key, missing dependency, install vs
    run command) only surface in stderr — the handshake just times out
    with no other signal. We read up to 2KB of whatever's buffered before
    the caller tears the subprocess down, so the UI can show *why* a
    server reported 0 tools instead of an opaque failure.

    Cross-platform: reads in a worker thread with a 1s cap (select() is
    unreliable on Windows pipes, so a thread is the portable way to do a
    non-blocking read with a timeout).

    Returns ``""`` when there's no subprocess (SSE transport) or the read
    fails. Never raises — diagnostics must not break the test path.
    """
    try:
        # The client drains stderr itself into a bounded tail (audit
        # 2026-10-26 AUD-038), kept after the process exits -- a second
        # reader here would race its drain thread for the bytes.
        tail = getattr(client, "stderr_tail", None)
        if callable(tail):
            return str(tail())[-2048:]
        proc = getattr(client, "_process", None)
        if proc is None or not hasattr(proc, "stderr") or proc.stderr is None:
            return ""
        import threading

        result: dict[str, str] = {"data": ""}

        def _read() -> None:
            try:
                data = (
                    proc.stderr.read1(2048)
                    if hasattr(proc.stderr, "read1")
                    else proc.stderr.read(2048)
                )
                if isinstance(data, bytes):
                    result["data"] = data.decode("utf-8", errors="replace")
                elif data:
                    result["data"] = str(data)
            except Exception:
                pass

        t = threading.Thread(target=_read, daemon=True)
        t.start()
        t.join(timeout=1.0)  # bounded — never block the test path
        return result["data"]
    except Exception:
        return ""


#: What a Test of a server can fail with that is the server's own answer --
#: a command not found, a process that exits, a closed port, a handshake
#: that times out or is not JSON. Said as it is (FA-245): every one answered
#: "internal_error (ref: ...)", and the page could not say which.
def _expected_test_failures() -> tuple[type[BaseException], ...]:
    import httpx

    from kazma_core.mcp.manager import MCPBridgeError
    from kazma_core.mcp_client import MCPError

    return (MCPError, MCPBridgeError, OSError, TimeoutError, asyncio.TimeoutError, ValueError, httpx.HTTPError)


def _test_failure(name: str, exc: BaseException, stderr: str) -> dict[str, Any]:
    from kazma_core.errors import validation_error

    if isinstance(exc, command_key.CommandKeyRequired):
        return {"success": False, "command_key": exc.fingerprint, "error": exc.message}
    if isinstance(exc, command_key.RefusedBeforeEffect):
        return {"success": False, "error": command_key.unavailable()}
    if isinstance(exc, _expected_test_failures()):
        reason = validation_error(exc)
        logger.warning("[mcp_api] test of %s failed: %s", name, reason)
        return {"success": False, "error": reason, "stderr": stderr}
    return {"success": False, "error": safe_error(exc), "stderr": stderr}


async def _probe_server(server_cfg: dict[str, Any], name: str) -> dict[str, Any]:
    """Connect to *server_cfg* once, list its tools, disconnect: the one Test
    behind Settings' Test of a saved server and the Add Server modal's.

    stdio and SSE go through ``MCPClient`` (stderr diagnostics);
    streamable HTTP through a throwaway ``AsyncMCPManager`` in ``quiet``
    mode -- no ops alert, no recorded failure (FA-256: a Test of an unsaved
    server paged the owner that a server's tools were gone).
    """
    from kazma_core.mcp_client import MCPClient, MCPServerConfig

    label = str(server_cfg.get("name") or name)
    transport = server_cfg.get("transport", "stdio")
    if transport in ("stdio", "sse"):
        client = MCPClient()
        try:
            config = MCPServerConfig(
                name=label,
                transport=transport,
                command=server_cfg.get("command", []),
                _resolved_workspace=server_cfg.get("_resolved_workspace"),
                url=server_cfg.get("url", ""),
                env=server_cfg.get("env", {}),
                working_dir=server_cfg.get("working_dir"),
                auth=server_cfg.get("auth", {}),
                trust=server_cfg.get("trust", "approval_required"),
            )
            await client.connect(config)
            tools = await client.list_tools()
            stderr_text = _read_client_stderr(client)
            await client.disconnect()
            return {
                "success": True,
                "tool_count": len(tools),
                "tools": [t.get("name", "") for t in tools[:10]],
                "stderr": stderr_text,
            }
        except Exception as e:
            stderr_text = _read_client_stderr(client)
            try:
                await client.disconnect()
            except Exception:
                logger.debug("[mcp_api] test client disconnect failed", exc_info=True)
            return _test_failure(label, e, stderr_text)

    # HTTP-based transports: the same manager path Start uses, quietly.
    from kazma_core.mcp.manager import AsyncMCPManager

    manager = AsyncMCPManager()
    try:
        count = await manager.connect_from_config([dict(server_cfg)], raise_on_error=True, quiet=True)
        tools = manager.get_all_tool_schemas()
        return {
            "success": True,
            "tool_count": count,
            "tools": [t.get("name", "") for t in tools[:10]],
            "stderr": "",
        }
    except Exception as e:
        return _test_failure(label, e, "")
    finally:
        await manager.shutdown()


def create_mcp_router(agent: KazmaAgent, templates: Jinja2Templates) -> APIRouter:
    """Create the MCP management router."""

    router = APIRouter(tags=["mcp"])

    def _get_configured_servers() -> list[dict[str, Any]]:
        """Get MCP servers from the agent via the facade method."""
        from kazma_core.mcp.oauth import oauth_status, sign_in_message

        servers = agent.get_mcp_servers()
        for server in servers:
            status = oauth_status(str(server.get("name", "")), resource_url=server.get("url"))
            server["oauth_status"] = status
            if server.get("status") != "running" and (message := sign_in_message(status)):
                server.update(oauth_required=True, connection_error=message)
        return servers

    @router.get("/mcp", response_class=HTMLResponse)
    async def mcp_page(request: Request) -> HTMLResponse:
        """Render the MCP server management page."""
        # kazma.yaml, the agent's config and the settings store: off the loop.
        servers = await asyncio.to_thread(_get_configured_servers)
        return templates.TemplateResponse(
            request,
            "mcp.html",
            {
                "servers": servers,
                "config": agent.config,
                "active_page": "mcp",
            },
        )

    @router.get("/api/mcp/servers")
    async def api_list_servers() -> list[dict[str, Any]]:
        """List configured MCP servers, annotated with OAuth status."""
        servers = await asyncio.to_thread(_get_configured_servers)
        try:
            manager = getattr(agent.tools, "_mcp", None)
            # Audit M5: surface per-server connection failures so the UI can
            # badge them instead of silently showing a disconnected server.
            conn_errors: dict[str, str] = {}
            if manager is not None:
                try:
                    conn_errors = manager.connection_errors
                except Exception:
                    conn_errors = {}
            for s in servers:
                name = s.get("name", "")
                if manager is not None and manager.oauth_challenge(name):
                    s["oauth_required"] = True
                if name in conn_errors:
                    s.setdefault("connection_error", conn_errors[name])
                    s["connected"] = False
        except Exception as exc:  # noqa: BLE001
            logger.debug("[mcp_api] oauth status annotation skipped: %s", exc)
        return servers

    @router.post("/api/mcp/servers/{name}/oauth/start")
    async def api_oauth_start(name: str) -> dict[str, Any]:
        """Begin an OAuth 2.1 + DCR login for an MCP server.

        Runs dynamic client registration + PKCE, starts a loopback callback
        listener, opens the user's browser at the authorization URL, and
        stores the resulting token (auto-refreshed on later connects).
        """
        from kazma_core.mcp.oauth import MCPOAuthError, start_oauth_flow

        servers = await asyncio.to_thread(agent.get_mcp_servers_config)
        server_cfg = next((s for s in servers if s.get("name") == name), None)
        if not server_cfg:
            return {"status": "error", "error": f"Server '{name}' not found"}
        if server_cfg.get("transport") not in ("streamable_http", "sse", "http"):
            return {"status": "error", "error": "OAuth login only applies to HTTP transports"}

        manager = getattr(agent.tools, "_mcp", None)
        challenge = manager.oauth_challenge(name) if manager is not None else None

        try:
            result = await start_oauth_flow(
                name,
                server_cfg.get("url", ""),
                www_authenticate=challenge or "",
            )
            return result
        except MCPOAuthError as exc:  # Kazma's own sentence, which says what to repair
            return {"status": "error", "error": refusal_message(exc)}
        except Exception as exc:
            logger.warning("[mcp_api] OAuth start failed for %s (%s)", name, type(exc).__name__)
            return {"status": "error", "error": f"OAuth login failed: {safe_error(exc, log=False)}"}

    @router.post("/api/mcp/servers/{name}/oauth/clear")
    def api_oauth_clear(name: str) -> dict[str, Any]:
        """Forget the stored OAuth token for a server (logout)."""
        from kazma_core.mcp.oauth import clear_oauth

        return {"status": "ok" if clear_oauth(name) else "error"}

    @router.get("/api/mcp/presets")
    def api_list_presets() -> dict[str, Any]:
        """List available MCP server presets for the Add Server dropdown.

        Returns presets grouped by category, so the UI can render optgroups:
        ``{"ok": true, "categories": [{name, presets}, ...]}``
        """
        try:
            from kazma_ui.mcp_presets import list_presets_grouped

            categories = list_presets_grouped()
            return {"ok": True, "categories": categories}
        except Exception as exc:
            logger.exception("[mcp_api] list_presets failed")
            return {"ok": False, "error": safe_error(exc), "categories": []}

    @router.post("/api/mcp/servers")
    def api_add_server(req: MCPServerAddRequest) -> dict[str, str]:
        """Add a new MCP server to the configuration."""
        result = agent.add_mcp_server(
            name=req.name,
            transport=req.transport,
            command=req.command,
            url=req.url,
            env=req.env,
            working_dir=req.working_dir,
            auth=req.auth,
            trust=req.trust,
        )
        return result

    @router.delete("/api/mcp/servers/{name}")
    async def api_remove_server(name: str) -> dict[str, str]:
        """Remove an MCP server from configuration (written in a thread: settings, YAML, vault)."""
        result = await asyncio.to_thread(agent.remove_mcp_server, name)
        if result.get("status") == "ok":
            # A removed server's tools leave the agent now, not at the next start.
            stopped = await agent.stop_mcp_server(name)
            agent.tools.mcp.stopped.discard(name)  # added again, it is a new server
            if stopped.get("status") != "ok":
                logger.warning("[mcp_api] %s removed but still running: %s", name, stopped.get("error"))
        return result

    @router.post("/api/mcp/servers/{name}/start")
    async def api_start_server(name: str, request: Request, decision: dict[str, str] | None = None) -> Any:
        """Start/connect an MCP server (``KazmaAgent.start_mcp_server``)."""
        if decision and "command_key" in decision:
            from fastapi.responses import JSONResponse
            from kazma_core.config_store import _said
            from kazma_core.db.pg_helpers import store_errors
            from kazma_ui.auth import admin_decision, get_request_principal

            principal = await asyncio.to_thread(get_request_principal, request) or {}
            # No credential at all: admin_decision lets it through only where sign-in is switched off.
            if principal.get("source", "session") != "session" or await asyncio.to_thread(admin_decision, request) != "ok":
                return JSONResponse({"error": _said("access.err_session_only", "Sign in as an administrator.")}, 403)
            try:
                if not await asyncio.to_thread(command_key.approve, name, decision["command_key"], agent.stored_mcp_servers):
                    return JSONResponse({"error": _said("settings.mcp_changed", "The server changed. Test it again.")}, 409)
            except store_errors() as exc:
                logger.warning("[MCP] Could not record permission (%s)", type(exc).__name__)
                return JSONResponse({"error": command_key.unavailable()}, 503)
        return await agent.start_mcp_server(name)

    @router.post("/api/mcp/servers/{name}/stop")
    async def api_stop_server(name: str) -> dict[str, Any]:
        """Stop/disconnect an MCP server (``KazmaAgent.stop_mcp_server``)."""
        return await agent.stop_mcp_server(name)

    @router.post("/api/mcp/servers/{name}/test")
    async def api_test_server(name: str) -> dict[str, Any]:
        """Test an MCP server connection without permanently connecting.

        Returns ``{success, tool_count, tools[], error, stderr}``. The
        ``stderr`` field carries the subprocess's last stderr bytes so the
        UI can surface *why* a 0-tools server failed (a long-standing
        "saved silently, no idea why" complaint — surfaced now).
        """
        servers = await asyncio.to_thread(agent.get_mcp_servers_config)
        server_cfg = None
        for s in servers:
            if s.get("name") == name:
                server_cfg = s
                break

        if not server_cfg:
            return {"success": False, "error": f"Server '{name}' not found"}

        # Expand ${KAZMA_ACTIVE_WORKSPACE} exactly like the Start path (the
        # manager's connect pins a workspace-bound server) so Test exercises
        # the command the server would actually run. The stdio client below
        # does not go through the manager. The root is a workspace-store
        # read: off the loop.
        try:
            from kazma_core.workspace.mcp_rebind import apply_workspace_to_server_config

            server_cfg = await asyncio.to_thread(apply_workspace_to_server_config, server_cfg)
        except Exception as exc:
            logger.debug("[mcp_api] workspace interpolation skipped for %s: %s", name, exc)

        return await _probe_server(server_cfg, name)

    @router.post("/api/mcp/test-config")
    async def api_test_config(server_cfg: dict[str, Any] = None) -> dict[str, Any]:
        """Validate an MCP server config WITHOUT persisting it.

        Used by the Add Server modal's "validate-before-save" flow: we test
        the candidate config first and only POST to ``/servers`` (which
        saves) if the test passes. This catches the common "install command
        pasted instead of run command" mistake (now also auto-rewritten
        client-side) plus missing-binary / bad-API-key / 0-tools cases
        BEFORE the broken entry is written to ``kazma.yaml``.
        """
        if not server_cfg:
            return {"success": False, "error": "Missing server config"}

        try:
            server_cfg = MCPServerTestRequest.model_validate(server_cfg).model_dump()
        except Exception:
            return {"success": False, "error": "Invalid server config"}

        try:
            from kazma_core.workspace.mcp_rebind import apply_workspace_to_server_config

            # The active workspace is a store read (audit 2026-10-26 AUD-111).
            server_cfg = await asyncio.to_thread(apply_workspace_to_server_config, server_cfg)
        except Exception as exc:
            logger.debug("[mcp_api] workspace interpolation skipped for test-config: %s", exc)

        return await _probe_server(server_cfg, "test")

    @router.get("/api/mcp/servers/{name}/tools")
    async def api_server_tools(name: str) -> list[dict[str, str]]:
        """Get tools from a connected MCP server."""
        return agent.tools.get_mcp_tools_for_server(name)

    return router
