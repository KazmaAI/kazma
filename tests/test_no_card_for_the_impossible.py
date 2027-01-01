"""A call that cannot work gets its answer, not an approval card.

Each kind is asked at both doors, the chat graph and the tool registry. A call that can work still gets its card.
"""

from __future__ import annotations

import ast
import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from kazma_core.safety import call_preflight
from tests.test_approval_card_says_why import THREAD, _graph, _registry, _turn
from tests.test_outside_text_fetch import _cards, _Script, gate_on  # noqa: F401 - gate_on is a fixture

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
    ("file_write", {"path": "notes.md", "content": "x"}),
    ("python_exec", {"code": "print(1)"}),
]


@pytest.fixture()
def host(gate_on, monkeypatch):  # noqa: F811 - the imported fixture
    monkeypatch.setattr("kazma_core.web_acquire.browser_isolation.launch_refusal", lambda: None)
    monkeypatch.setattr("kazma_core.workspace.path_policy.allow_absolute_paths", lambda: False)
    monkeypatch.delenv("KAZMA_COMPUTER_USE", raising=False)


def _tools(ran: list[str], *, outside: bool = True):
    """Fakes that record what ran; *outside*: the memory recalled holds outside text, so each asks."""
    registry = _registry(ran, outside=outside)

    async def file_write(path: str, content: str) -> str:
        ran.append("file_write")
        return "done"

    async def any_other(url="", start_url="", goal="", path="", content="", code="") -> str:
        ran.append("ran")
        return "done"

    for name in {case[0] for case in [*IMPOSSIBLE, *IN_CHAT]}:
        registry.register_function(name, file_write if name == "file_write" else any_other, description=name)
    return registry


def _chat(*calls: tuple[str, dict], outside: bool = True):
    """The cards, the answers and what ran: a memory recalled, then the calls, one a round."""
    ran: list[str] = []
    script = _Script([[("memory_search", {"query": "x"}), *calls]])
    snap = asyncio.run(_turn(_graph(script, _tools(ran, outside=outside)), script, "Make a picture."))
    said = [str(m.get("content")) for m in snap.values["messages"] if m.get("role") == "tool"]
    return _cards(snap), said[1:], ran[1:]


@pytest.mark.parametrize(("tool", "args", "words"), [*IMPOSSIBLE, *IN_CHAT])
def test_in_a_chat_it_gets_an_answer_and_no_card(host, tool, args, words):
    cards, [said], ran = _chat((tool, args))
    assert (cards, ran) == ([], [])
    assert words in said and "no approval was asked" in said and "https://file" not in said


@pytest.mark.parametrize(("tool", "args"), POSSIBLE)
def test_in_a_chat_a_call_that_can_work_still_asks(host, tool, args):
    cards, _said, ran = _chat((tool, args))
    assert [t["name"] for t in cards[0]["tools"]] == [tool] and ran == []


@pytest.mark.parametrize(("calls", "rounds"), [
    ([("file_write", {"path": "notes.md"})] * 9, 2),
    ([("file_write", {"path": f"{n}.md"}) for n in range(9)], 6),
    ([("browser_navigate", {"url": f"file:///{n}"}) for n in range(9)], 6),
    ([("browser_navigate", {"url": f"http://localhost:{n + 1}"}) for n in range(9)], 6),
    ([("python_exec", {"code": f"{n}\nfrom reportlab.pdfgen import canvas"}) for n in range(9)], 6),
])
def test_a_model_that_goes_on_with_such_calls_is_stopped(host, calls, rounds):
    cards, said, ran = _chat(*calls)
    assert (cards, len(said), ran) == ([], rounds, [])


@pytest.mark.parametrize(("tool", "args", "put_right"), [
    ("file_write", {"path": "notes.md"}, {"path": "notes.md", "content": "x"}),
    ("file_write", {"path": ABROAD, "content": "x"}, {"path": "x.html", "content": "x"}),
    ("read_url", {"url": "wiki:Home"}, {"url": "https://wiki.example.com/Home"}),
    ("read_url", {"url": "http://localhost:8080/a"}, {"url": "https://docs.example.com/a"}),
])
def test_a_hook_that_puts_the_call_right_has_its_say_first(host, monkeypatch, tool, args, put_right):
    from kazma_core.agent import tool_hooks
    from kazma_core.safety.yolo import enable_yolo

    enable_yolo(THREAD)  # gate_on closes it
    for matcher, ran in ("another_tool", 0), (tool, 1):
        monkeypatch.setattr(tool_hooks, "_pre_hooks", [(matcher, lambda _event: {"updatedInput": put_right})])
        assert len(_chat((tool, args), outside=False)[2]) == ran


@pytest.mark.parametrize("address", ["javascript:alert(1)", "data:text/html,x", "file:///G:/x.html", "http://[::1]/"])
async def test_a_step_of_computer_use_opens_web_pages_only(monkeypatch, address):
    from kazma_core.tools.computer_use import ComputerAction, _act
    from kazma_skills.native.browser_automation import tools as browser

    opened: list[str] = []
    monkeypatch.setattr(browser, "_navigate_sync", lambda url: opened.append(url) or ("title", "text"))
    said = [await _act(ComputerAction(action="navigate", url=url)) for url in (address, "example.com/a")]
    assert said[0].startswith("Error: navigate failed") and opened == ["https://example.com/a"]


def _unchecked(source: str) -> list[str]:
    """The functions that make a web address and never ask ``validate_url`` about it."""
    named = {f.name: {getattr(n, "id", getattr(n, "attr", "")) for n in ast.walk(f)} for f in ast.walk(ast.parse(source))
             if isinstance(f, ast.FunctionDef | ast.AsyncFunctionDef)}
    return [name for name, used in named.items() if "web_address" in used and "validate_url" not in used]


def test_whoever_makes_a_web_address_has_it_checked():
    texts = [p.read_text(encoding="utf-8") for p in Path(__file__).parents[1].glob("kazma-*/kazma_*/**/*.py")]
    found = [name for text in texts if "web_address(" in text for name in _unchecked(text)]
    assert found == ["_page_key"]  # the name a refusal is remembered by: nothing is opened
    assert _unchecked("async def go(u):\n    await page.goto(web_address(u))") == ["go"]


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
