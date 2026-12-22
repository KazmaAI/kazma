"""Reject new fixed browser waits and order claims based on unsynchronized writes."""
from __future__ import annotations

import ast
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).parent
KNOWN = ROOT / "fixtures" / "existing_browser_waits.txt"


def _name(call):
    return getattr(call.func, "attr", getattr(call.func, "id", ""))


def _any_message(call):
    if _name(call) not in {"wait_for_selector", "wait_for_function", "wait_for"}:
        return False
    arg = call.args[0] if call.args else getattr(call.func, "value", None)
    if isinstance(arg, ast.Call) and _name(arg) in {"locator", "query_selector"} and arg.args:
        arg = arg.args[0]
    if not isinstance(arg, ast.Constant) or not isinstance(arg.value, str):
        return False
    text = "".join(arg.value.split()).replace('"', "'")
    for selector in (".message", ".message-assistant", ".message-user", ".message.assistant"):
        for prefix in ("", "#chat-messages", "#messages"):
            key = prefix + selector
            if text == key or f"querySelector('{key}')" in text and "textContent" not in text:
                return True
            if any(f"querySelectorAll('{key}').length{end}" in text for end in (">0", ">=1", "!==0")):
                return True
    return False


def _waits(source):
    found = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        if _name(node) in {"sleep", "wait_for_timeout"}:
            if not node.args or not isinstance(node.args[0], ast.Constant) or node.args[0].value == 0:
                continue
        elif not _any_message(node):
            continue
        found.append(ast.unparse(node))
    return found


def _inventory():
    return Counter(f"{path.relative_to(ROOT).as_posix()} {call}"
                   for path in sorted((ROOT / "e2e").rglob("*.py"))
                   for call in _waits(path.read_text("utf8")))


def test_no_new_unconditional_browser_wait():
    known = Counter(KNOWN.read_text("utf8").splitlines())
    actual = _inventory()
    assert actual == known, (actual - known, known - actual)


def test_the_browser_gate_sees_the_ambiguous_message_and_delay():
    assert len(_waits("""
page.locator('.message-assistant').wait_for()
page.wait_for_timeout(300)
page.wait_for_function("() => document.querySelectorAll('#chat-messages .message').length > 0")
page.wait_for_function("(expected) => document.querySelector('.message').textContent.includes(expected)")
""")) == 3


def _late_notes(source):
    """A wrapper records a completed write and the test orders those notes."""
    tree = ast.parse(source)
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}

    def scope(node):
        while node in parents:
            node = parents[node]
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                return node
        return None

    def locks(node):
        held = set()
        while node in parents:
            node = parents[node]
            if isinstance(node, (ast.With, ast.AsyncWith)):
                held.update(ast.unparse(item.context_expr) for item in node.items)
        return held

    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)]
    ordered = {ast.unparse(c.func.value) for c in calls if isinstance(c.func, ast.Attribute)
               and c.func.attr == "index"}
    for c in calls:
        if not isinstance(c.func, ast.Attribute) or c.func.attr != "append":
            continue
        if ast.unparse(c.func.value) not in ordered:
            continue
        for write in calls:
            if write.lineno >= c.lineno or scope(write) is not scope(c):
                continue
            if (_name(write).startswith(("real_", "original_", "save", "commit", "write", "insert", "update"))
                    or _name(write) in {"pause", "begin_turn", "execute"}):
                if not locks(write) & locks(c):
                    yield c.lineno
                    break


def test_ordered_write_notes():
    failures = {}
    for path in ROOT.rglob("*.py"):
        source = path.read_text("utf8")
        if ".index(" in source and ".append(" in source:
            if lines := list(_late_notes(source)):
                failures[str(path.relative_to(ROOT))] = lines
    assert not failures, failures


def test_a_lock_must_cover_both_the_call_and_the_note():
    old = """
def paused():
    done = real_pause()
    if done:
        events.append("paused")
assert events.index("paused") < events.index("sent")
"""
    assert list(_late_notes(old)) == [5]
    locked = old.replace("    done", "    with lock:\n        done").replace(
        "    if done:\n        events", "        if done:\n            events")
    assert not list(_late_notes(locked))
