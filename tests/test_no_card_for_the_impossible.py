"""A call that cannot work gets its answer, not an approval card.

Each kind is asked at both doors, the chat graph and the tool registry. A call that can work still gets its card.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from kazma_core.paths import data_dir
from kazma_core.safety import call_preflight
from tests.test_approval_card_says_why import _graph, _registry, _turn
from tests.test_outside_text_fetch import _cards, _Script, gate_on  # noqa: F401 - gate_on is a fixture
from tests.test_space_files import as_owner, enforced, matrix  # noqa: F401 - fixtures

ABROAD = "C:/elsewhere/x.html" if Path("C:/").exists() else "/elsewhere/x.html"

#: (tool, arguments, what the answer says)
IMPOSSIBLE = [
    ("browser_navigate", {"url": "file:///G:/x.html"}, "refused: Blocked URL 'file:///G:/x.html'"),
    ("browser_navigate", {"url": "data:text/html,<h1>2027</h1>"}, "URL 'data:text/html"),
    ("browser_navigate", {"url": "javascript:alert(1)"}, "URL 'javascript:"),
    ("browser_navigate", {"url": "about:config"}, "URL 'about:config'"),
    ("browser_navigate", {"url": "127.0.0.1:9090/x"}, "private or reserved"),
    ("computer_use", {"goal": "look", "url": "http://localhost:9090"}, "'localhost' is not allowed"),
    ("read_url", {"url": "http://localhost:9090/images/x.png"}, "'localhost' is not allowed"),
    ("crawl_site", {"start_url": "http://192.168.1.1/"}, "private or reserved"),
    ("download_image", {"url": "http://[::1]/x.png"}, "not allowed"),
    ("generate_image", {"prompt": "a cat", "provider": "flux"}, "is ready (pollinations, dall-e)"),
    ("generate_image", {"prompt": "a cat", "provider": "midjourney"}, "not one Kazma knows"),
    ("generate_image", {"prompt": "a cat", "width": 4000}, "Width exceeds"),
    ("file_write", {"path": ABROAD, "content": "x"}, "request_path_access("),
    ("file_append", {"path": ABROAD, "content": "x"}, "request_path_access("),
    ("file_write", {"path": "notes.md"}, "missing required argument(s): content"),
]
#: The graph's own: the registry runs such code for a swarm worker.
IN_CHAT = [("python_exec", {"code": "from reportlab.pdfgen import canvas"}, "generate_pdf")]

#: The same tools, asked for something they can do.
POSSIBLE = [
    ("browser_navigate", {"url": "https://example.com/a?b=file:///x"}),
    ("browser_navigate", {"url": "example.com:8080/x"}),
    ("browser_navigate", {"url": "about:blank"}),
    ("computer_use", {"goal": "look"}),
    ("read_url", {"url": "https://unseen.example/x"}),
    ("generate_image", {"prompt": "a cat", "provider": "dall-e", "width": 512}),
    ("generate_image", {"prompt": "a cat", "provider": None, "width": None}),
    ("file_write", {"path": "notes.md", "content": "x"}),
    ("python_exec", {"code": "print(1)"}),
]


@pytest.fixture()
def host(gate_on, monkeypatch):  # noqa: F811 - the imported fixture
    monkeypatch.setattr("kazma_core.web_acquire.browser_isolation.launch_refusal", lambda: None)
    monkeypatch.setattr("kazma_core.workspace.path_policy.allow_absolute_paths", lambda: False)
    for name in ("FAL_KEY", "KAZMA_IMAGE_PROVIDER", "KAZMA_COMPUTER_USE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "set-for-this-test")


def _tools(ran: list[str]):
    """Fakes that record what ran; the memory recalled holds outside text, so each asks."""
    registry = _registry(ran, outside=True)

    async def file_write(path: str, content: str) -> str:
        ran.append("file_write")
        return "done"

    async def any_other(url="", start_url="", goal="", prompt="", provider="", width=0, path="", content="",
                        code="") -> str:
        ran.append("ran")
        return "done"

    for name in {case[0] for case in [*IMPOSSIBLE, *IN_CHAT]}:
        registry.register_function(name, file_write if name == "file_write" else any_other, description=name)
    return registry


def _chat(tool: str, args: dict):
    """The cards, the last answer and what ran: outside text recalled, then the call."""
    ran: list[str] = []
    script = _Script([[("memory_search", {"query": "x"}), (tool, args)]])
    snap = asyncio.run(_turn(_graph(script, _tools(ran)), script, "Make a picture."))
    said = [str(m.get("content")) for m in snap.values["messages"] if m.get("role") == "tool"]
    return _cards(snap), said[-1], ran[1:]


@pytest.mark.parametrize(("tool", "args", "words"), [*IMPOSSIBLE, *IN_CHAT])
def test_in_a_chat_it_gets_an_answer_and_no_card(host, tool, args, words):
    cards, said, ran = _chat(tool, args)
    assert (cards, ran) == ([], [])
    assert words in said and "no approval was asked" in said and "https://file" not in said


@pytest.mark.parametrize(("tool", "args"), POSSIBLE)
def test_in_a_chat_a_call_that_can_work_still_asks(host, tool, args):
    cards, _said, ran = _chat(tool, args)
    assert [t["name"] for t in cards[0]["tools"]] == [tool] and ran == []


@pytest.mark.parametrize(("tool", "args", "words"), [*IMPOSSIBLE, *((*case, "") for case in POSSIBLE)])
def test_the_registry_answers_the_same(host, monkeypatch, tool, args, words):
    asked: list[str] = []

    async def check(*, tool_name: str, **_kw: object) -> bool:
        asked.append(tool_name)
        return False

    bus = SimpleNamespace(enabled=True, danger_reason=lambda _name: "danger", check=check)
    monkeypatch.setattr("kazma_core.swarm.safety.get_safety", lambda: bus)
    result = asyncio.run(_tools(asked).execute(tool, dict(args)))
    assert result["refused"] and words in result["content"]
    assert asked == ([] if words else [tool])


def test_only_a_name_nothing_offers_is_no_tool():
    from kazma_core.agent.graph_tool_worker import _refuse_unstartable_calls
    from kazma_core.mcp.manager import UnifiedToolExecutor

    executor = UnifiedToolExecutor(local=_tools([]))
    executor._mcp._server_templates = {"up": {}, "away": {}}  # away: connecting again, the graph still offers its tools
    executor._mcp._servers["up"] = SimpleNamespace(name="up", connected=True, tools=[{"name": "act"}])
    names = ("draw_me_a_card", "mcp__up__no", "mcp__no__act", "generate_image", "mcp__up__act", "mcp__away__act")
    calls = [{"id": name, "name": name, "arguments": {}} for name in names]
    kept, refused = _refuse_unstartable_calls(calls, executor)
    assert kept == calls[3:] and all(f"no tool named '{said['name']}'" in said["content"] for said in refused)


async def test_a_grant_asked_in_the_same_step_leaves_the_file_call_its_card(host):
    from kazma_core.agent.graph_tool_worker import _refuse_unrunnable_calls

    write = {"id": "2", "name": "file_write", "arguments": {"path": ABROAD, "content": "x"}}
    grant = {"id": "1", "name": "request_path_access", "arguments": {"path": str(Path(ABROAD).parent)}}
    assert (await _refuse_unrunnable_calls([grant, write]))[0] == [grant, write]
    assert (await _refuse_unrunnable_calls([write]))[0] == []


async def test_the_answer_names_the_tool_for_an_own_page_only_when_there_is_one(monkeypatch):
    from kazma_core.agent.tool_registry import get_tool_registry

    for tools, named in ({}, "send_file"), ({"design_to_image": object()}, "design_to_image"):
        monkeypatch.setattr(get_tool_registry(), "_tools", tools)
        said = await call_preflight.call_refusal("browser_navigate", {"url": "file:///G:/x.html"})
        assert [t for t in ("send_file", "design_to_image") if t in said] == [named]


async def test_the_tool_itself_never_swaps_the_service_named(host):
    from kazma_core.agent.tool_refusal import RefusedBeforeEffect
    from kazma_core.tools.image_gen import generate_image

    with pytest.raises(RefusedBeforeEffect, match="has no key on this install"):
        await generate_image("a cat", provider="flux")


def test_a_picture_kazma_made_opens_for_its_space_only(host, matrix, enforced):  # noqa: F811 - fixtures
    from kazma_core.spaces.files import space_dir
    from kazma_core.tools.vision_analyze import _load_checked_local_image as opened

    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 100
    theirs = space_dir(matrix.SPACE_B) / "images" / "party.png"
    mine, upload, loose = (data_dir() / p for p in ("images/party.png", "attachments/a.png", "loose.png"))
    for path in (theirs, mine, upload, loose):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(png)
    with as_owner():
        assert opened(str(mine)) == (png, "image/png")
        # The same words for a picture that is not there as for a file it may not open.
        for path, why in ((upload, "read outside"), (mine.with_name("gone.png"), "read outside"),
                          (theirs, "Another space's folder"), (loose, "Kazma control-plane store")):
            assert opened(str(path)).startswith(f"Safety: {why}"), path
    with matrix.as_a():
        assert opened(str(mine)).startswith("Safety: ")
    for path in (mine, upload, loose):
        path.unlink()
