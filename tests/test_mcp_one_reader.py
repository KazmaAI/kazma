from __future__ import annotations

import asyncio
import json
import sys
import threading

import psutil
import pytest

from kazma_core.background import spawn_background
from kazma_core.bounded_cancel import cancel_and_wait
from kazma_core.mcp import spec_client
from kazma_core.mcp.manager import AsyncMCPManager, MCPBridgeError

pytestmark = pytest.mark.timeout(12)
SERVER = """
import json, subprocess, sys, time
def send(**data):
    print(json.dumps(data))
stops = []
for line in sys.stdin:
    msg = json.loads(line)
    method = msg.get("method")
    key = msg.get("id")
    if method == "notifications/cancelled":
        stops.append(msg["params"]["requestId"])
        send(method="notifications/progress")
        send(method="ping", id="check")
    elif method in (None, "late", "quiet"):
        print(key, file=sys.stderr)
        if key == "sample":
            send(id=sample, result="done")
        elif method == "late":
            time.sleep(.15)
            send(id=float(key), result="late")
    elif method == "ask":
        sample = key
        send(method="sampling/createMessage", id="sample")
    elif method == "busy":
        print("working", file=sys.stderr)
        while True:
            send(method="notifications/progress")
            time.sleep(.01)
    elif method == "ping":
        send(method="ping", id="during")
        assert "result" in json.loads(sys.stdin.readline())
        send(id=key, result=stops, error=None)
        send(method="ping", id="between")
    elif method == "bare":
        send(result=method)
    elif method in ("initialize", "tools/list", "tools/call", "end", "pause", "family"):
        if method == "family":
            subprocess.Popen([sys.executable, "-c", "import time; time.sleep(8)"])
        send(id=key, result={})
        if method == "end":
            break
        if method == "pause":
            time.sleep(.5)
    elif method in ("number", "float", "text", "null", "next"):
        send(id=True, result=False)
        send(id={"text": str(key), "float": float(key), "null": None}.get(method, key), result=method)
"""


@pytest.fixture
async def server():
    manager = AsyncMCPManager()
    await manager._connect_stdio("a", {"command": [sys.executable, "-u", "-c", SERVER], "timeout": 4})
    handle = manager._servers["a"]
    proc = handle.process
    try:
        yield manager, handle, proc, proc.stderr.readline
    finally:
        await manager.shutdown()
        assert proc.returncode is not None and all(not t.is_alive() for t in proc.channel.threads)


async def test_session_across_stops(server):
    m, h, proc, record = server
    stops = []
    children = psutil.Process().children()
    threads = {t for t in threading.enumerate() if t.name.startswith("mcp-")}
    for method in ["late"] * 2 + ["quiet"] * 28:
        task = spawn_background(m._send(h, method), name="call")
        stops.append(int(await record()))
        assert await cancel_and_wait(task, what="call") and task.cancelled()
        if method == "late":
            assert await m._send(h, "bare") == "bare"
        assert (await record()).strip() == b"check"
    assert await m._send(h, "ping") == stops
    assert (await record()).strip() == b"between"
    assert h.process.pid == proc.pid and proc.returncode is None
    assert {t for t in threading.enumerate() if t.name.startswith("mcp-")} == threads
    assert psutil.Process().children() == children
    with pytest.raises(MCPBridgeError, match="whose answer"):
        await m._send(h, "null")


@pytest.mark.parametrize("stop", [True, False])
async def test_sampling(server, monkeypatch, stop):
    m, h, _, record = server
    asked = asyncio.Event()

    async def decide(*args, **kwargs):
        asked.set()
        await asyncio.sleep(.5)
        return False, "declined"

    monkeypatch.setattr(spec_client, "request_sampling_hitl", decide)
    task = spawn_background(m._send(h, "ask", timeout=.3), name="call")
    await asked.wait()
    if stop:
        assert await cancel_and_wait(task, what="approval") and task.cancelled()
    else:
        assert await task == "done"
    assert b"sample" in [(await record()).strip() for _ in range(1 + stop)]
    assert await m._send(h, "text") == "text"


async def test_ids_and_end(server):
    m, h, proc, _ = server
    for method in ("number", "float", "text", "null", "bare"):
        assert await m._send_stdio(h, json.dumps(dict(method=method, id=7)) + "\n") == method
    await m._send_stdio(h, '{"method":"note"}\n')
    await m._send(h, "end")
    while h.connected:
        await asyncio.sleep(.01)
    with pytest.raises(MCPBridgeError, match="nothing was sent"):
        await m._send(h, "next")


async def test_progress_and_stderr(server):
    m, h, *_ = server
    with pytest.raises(MCPBridgeError, match="timed out\nstderr: working"):
        await m._send(h, "busy", timeout=.3)
    assert not h.connected


async def test_an_answer_over_the_limit_names_the_other_tools(server):
    m, h, proc, _ = server
    proc.stdout._limit = 8
    answer = await m.execute_mcp_tool("a", "tree", {})
    assert answer["outcome"] == "policy" and "file_list" in answer["content"] and not h.connected


@pytest.mark.parametrize("action", ["pause", "family", "stop", "close"])
async def test_pipe_lifetime(server, action):
    m, h, proc, _ = server
    await m._send(h, "family" if action == "family" else "pause")
    if action in ("stop", "close"):
        task = spawn_background(m._send(h, "next", {"text": "x" * 1048576}), name="large")
        while not proc.channel.job.running():
            await asyncio.sleep(.01)
        if action == "stop":
            await cancel_and_wait(task, what="large")
            assert await m._send(h, "text") == "text"
        else:
            await m.shutdown()
            with pytest.raises(MCPBridgeError):
                await task
