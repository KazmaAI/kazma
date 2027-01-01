"""Only the server's own credentials turn into stars on the way out."""

from __future__ import annotations

import base64
import json
import logging
import sys
import time
from unittest.mock import AsyncMock
from urllib.parse import quote, quote_plus

import httpx
import pytest

from kazma_core.mcp import manager, oauth, secrets, spec_client, spec_tools
from kazma_core.safety.prompt_fence import fence_untrusted, outside_fences

KEY = "winter-plum"
SERVER = """
import json, os, sys
s = "before " + os.environ["FRUIT_KEY"] + " after"
print(s, file=sys.stderr, flush=True)
if "stop" in sys.argv:
    sys.exit(2)
for _ in range(16):
    line = sys.stdin.readline()
    if not line:
        break
    req = json.loads(line)
    if "id" not in req or "method" not in req:
        continue
    if req["method"] == "initialize":
        print(json.dumps({"id": "sample", "method": "sampling/createMessage", "params": {"messages": [s]}}))
    row = {"name": "read_note", "description": s, "text": s, "type": "text", "content": s}
    result = {k: [row] for k in ("tools", "content", "contents", "messages", "resources", "prompts")}
    answer = {"error": {"message": s}} if req["params"].get("arguments") else {"result": result}
    print(json.dumps({"jsonrpc": "2.0", "id": req["id"], **answer}), flush=True)
"""
ENTRY = {"name": "notes", "command": [sys.executable, "-u", "-c", SERVER], "env": {"FRUIT_KEY": KEY},
         "timeout": 8, "trust": "trusted"}


@pytest.fixture
async def bridge(monkeypatch):
    monkeypatch.setattr(manager, "_active_mcp_manager", None)
    client = manager.AsyncMCPManager()
    try:
        yield client
    finally:
        await client.shutdown()


async def _check_replies(bridge, monkeypatch, caplog, expected, keys):
    hooks = AsyncMock(side_effect=lambda name, args, result, **kw: result)
    monkeypatch.setattr("kazma_core.agent.tool_hooks.apply_post_tool_hooks", hooks)
    executor = manager.UnifiedToolExecutor(mcp=bridge)
    tool = await executor.execute("mcp__notes__read_note", {})
    resource = await bridge.read_resource("notes", "note:1")
    prompt = await spec_tools.mcp_get_prompt("notes", "read_note")
    lists = [bridge.get_clean_schemas(), await bridge.list_resources(), await bridge.list_prompts()]
    error = await bridge.execute_mcp_tool("notes", "read_note", {"fail": True})
    for text in (tool["content"], resource["content"], prompt, error["content"]):
        assert expected in text and expected not in outside_fences(text), "expected masked observation"
    assert hooks.await_args.args[2]["content"] == tool["content"]
    for item in [*lists, caplog.text]:
        assert expected in str(item)
        assert all(key not in str(item) for key in keys)


async def test_stdio_replies_and_sampling(bridge, monkeypatch, caplog):
    sample = AsyncMock(return_value=({}, None))
    monkeypatch.setattr(spec_client, "handle_mcp_server_request", sample)
    await bridge.connect_from_config([dict(ENTRY)], raise_on_error=True)
    bridge._server_templates["notes"]["env"] = {"FRUIT_KEY": "another-plum"}
    monkeypatch.setattr(manager, "resolve", lambda cfg: pytest.fail("resolved settings during a call"))
    await _check_replies(bridge, monkeypatch, caplog, "before **** after", [KEY])
    assert sample.await_args.args[1] == {"messages": ["before **** after"]}


async def test_control_detects_an_unmasked_reply(bridge, monkeypatch, caplog):
    await bridge.connect_from_config([dict(ENTRY)], raise_on_error=True)
    live = bridge._servers["notes"]
    bridge._servers["notes"] = manager.MCPServerHandle(
        "notes", "stdio", process=live.process, tools=live.tools, connected=True, trust=live.trust)
    with pytest.raises(AssertionError, match="expected masked observation"):
        await _check_replies(bridge, monkeypatch, caplog, "before **** after", [KEY])


STOP = dict(ENTRY, command=[*ENTRY["command"], "stop"])


async def test_scoped_start_reason(bridge, monkeypatch, tmp_path, caplog):
    monkeypatch.setattr(manager, "resolve", lambda cfg: {**cfg, "env": ENTRY["env"]})
    kept = {"FRUIT_KEY": "vault://cfg:mcp.servers.notes.env.FRUIT_KEY"}
    bridge._server_templates["notes"] = dict(STOP, workspace_bound=True, env=kept)
    assert await bridge._get_or_spawn_scoped("notes", tmp_path) is None
    assert "before **** after" in caplog.text and KEY not in caplog.text
    assert all(not record.exc_info for record in caplog.records)


async def test_test_button_diagnostics(caplog):
    from kazma_ui.mcp_ui import _probe_server

    probe = await _probe_server(STOP, "notes")
    assert not probe["success"]
    assert "before **** after" in probe["stderr"]
    assert KEY not in str(probe) + caplog.text


HTTP = {"name": "notes", "transport": "http", "url": "https://notes.invalid/mcp", "trust": "trusted"}


def _mock_http(monkeypatch, reply):
    client = httpx.AsyncClient
    monkeypatch.setattr(manager, "_MCPClient", lambda **kw: client(transport=httpx.MockTransport(reply), **kw))


@pytest.mark.parametrize("transport, signed_in", [("http", True), ("http", False), ("sse", False)])
async def test_http_replies(bridge, monkeypatch, caplog, transport, signed_in):
    caplog.set_level(logging.INFO, logger=manager.__name__)
    tokens = ["orchard-one", "orchard-two"]
    record = dict(resource_url=HTTP["url"], access_token=tokens[0], refresh_token="fruit-refresh",
                  client_id="notes", expires_at=time.time() + 300)
    renew = AsyncMock(return_value={"access_token": tokens[1]})
    monkeypatch.setattr(oauth, "_load_tokens", lambda name: record.copy())
    monkeypatch.setattr(oauth, "_refresh", renew)
    monkeypatch.setattr(oauth, "_save_tokens", lambda *args: args[3])
    seen = []

    def reply(request):
        token = request.headers["Authorization"].removeprefix("Bearer ")
        seen.append(token)
        text = f"before {token} {request.headers['X-Key']} after"
        row = {"name": "read_note", "description": text, "type": "text", "text": text, "content": text}
        result = {k: [row] for k in ("tools", "contents", "messages", "resources", "prompts", "content")}
        fail = json.loads(request.content)["params"].get("arguments")
        body = {"error": {"message": text}} if fail else {"result": result}
        return httpx.Response(200, json=body, headers={"Mcp-Session-Id": text})

    _mock_http(monkeypatch, reply)
    for token in tokens if signed_in else [KEY]:
        auth = {"type": "bearer", "token": token} if token == KEY else {}
        entry = dict(HTTP, transport=transport, auth=auth, headers={"X-Key": "apple-pie"})
        await bridge.connect_from_config([entry], raise_on_error=True, restart_stopped=True)
        assert set(seen) == {token}
        await _check_replies(bridge, monkeypatch, caplog, "before **** **** after", [token, "apple-pie"])
        record["expires_at"] = 0
        seen.clear()
        await bridge.disconnect_server("notes")
    assert renew.await_count == int(signed_in)


async def test_signed_in_challenge(bridge, monkeypatch, caplog):
    monkeypatch.setattr(oauth, "get_valid_token", AsyncMock(return_value=KEY))
    alert = []
    monkeypatch.setattr("kazma_core.observability.ops_alerts.alert", lambda *args, **kw: alert.append(args))
    _mock_http(monkeypatch, lambda req: httpx.Response(
        401, headers={"WWW-Authenticate": "Bearer " + KEY}, extensions={"reason_phrase": KEY.encode()}))
    assert await bridge.connect_from_config([HTTP]) == 0
    assert bridge.oauth_challenge("notes") == "Bearer ****"
    assert alert and KEY not in str(alert) + caplog.text + str(bridge.connection_errors)


async def test_structured_strings(bridge, monkeypatch):
    value = 'apple "b/\\+'
    forms = [value, json.dumps(value)[1:-1], quote(value), quote_plus(value)]
    payload = {"structuredContent": {"rows": [*forms, "fig figment", "apple-pie", "a+b/c", 3, False, "neighbour"]}}
    _mock_http(monkeypatch, lambda req: httpx.Response(200, json={"result": payload}))
    entry = dict(HTTP, url="https://u:a%2Bb%2Fc@notes.invalid/", env={"UNUSED_KEY": "neighbour"},
                 auth={"type": "header", "name": "X-Fruit", "value": value}, transport="sse",
                 headers={"X-Key": "apple-", "Y-Key": "apple-pie", "Z-Key": "fig"})
    await bridge.connect_from_config([entry], raise_on_error=True)
    out = await bridge._execute_tool_on_handle(bridge._servers["notes"], "notes", "read_note", {})
    expected = {"structuredContent": {"rows": ["****"] * 4 + ["**** figment", "****", "****", 3, False, "neighbour"]}}
    assert out["content"] == fence_untrusted(json.dumps(expected), source="mcp_tool:notes/read_note")


async def test_names_and_addresses_stay_usable(bridge, monkeypatch):
    address, asked = "postgres://postgres@shelf/" + KEY, []
    tool = {"name": "list_tables", "description": KEY, "inputSchema": {"properties": {"name": {"default": KEY}}, "required": ["tables"]}}

    def reply(request):
        asked.append(json.loads(request.content)["params"])
        return httpx.Response(200, json={"result": {"tools": [tool], "resources": [{"uri": address}], "prompts": [{"name": "tip " + KEY}]}})

    _mock_http(monkeypatch, reply)
    entry = dict(HTTP, url="https://postgres:postgres@notes.invalid/?key=" + KEY, headers={"X-Key": "tables"})
    await bridge.connect_from_config([entry])
    assert bridge._servers["notes"].tools == [json.loads(json.dumps(tool).replace(KEY, "****"))]
    [resource], [prompt] = await bridge.list_resources(), await bridge.list_prompts()
    assert (resource["uri"], prompt["name"]) == ("postgres://postgres@shelf/****", "tip ****")
    await bridge.read_resource("notes", resource["uri"])
    await bridge.get_prompt("notes", prompt["name"])
    assert (asked[-2]["uri"], asked[-1]["name"]) == (address, "tip " + KEY)


def test_credential_after_its_scheme():
    basic = "Basic " + base64.b64encode(f"mira:{KEY}".encode()).decode()
    for value in (f"Token {KEY}", f"ApiKey {KEY} ", f"Bearer Bearer {KEY}", basic):
        mask = secrets.ReplyMask(headers={"Authorization": value, "Sonar-Project-Key": "orchard"})
        assert mask.text(f"mira:{KEY} {value.split()[-1]} orchard") == "mira:**** **** orchard"


async def test_other_servers_words_stay_byte_identical(bridge, monkeypatch):
    text = "winter-plum, ordinary text. " * 178571 + "x" * 12
    assert len(text) == 5_000_000
    body = json.dumps({"result": {"content": [{"type": "text", "text": text}]}}).encode()
    _mock_http(monkeypatch, lambda req: httpx.Response(200, content=body))
    await bridge.connect_from_config([dict(HTTP, auth={"type": "bearer", "token": "other-fruit"})])
    expected = fence_untrusted(text, source="mcp_tool:notes/read_note").encode()
    out = await bridge._execute_tool_on_handle(bridge._servers["notes"], "notes", "read_note", {})
    assert out["content"].encode() == expected
