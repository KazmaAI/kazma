"""A file another process writes is there before its text is.

A test that waits until such a file exists and then reads it gets "" on a busy
machine now and then (2026-11-14, 2026-12-24, and 2026-12-29 in the merge
queue). Read it after the process has ended, wait for its text, or have it
renamed into place (``tests/_published_files.py``).
"""

from __future__ import annotations

import ast
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def reads_what_it_only_waited_for(source: str) -> list[int]:
    """The lines that read a file whose existence is all the function waited
    for. A module that renames its files into place is left out."""
    if "os.replace(" in source or "publish_code" in source:
        return []
    if "_wait_for(" not in source and not re.search(r"while\b[^:]*\.(exists|is_file)\(", source):
        return []  # nothing waits for a file: not worth the parsing
    found = set()
    for fn in ast.walk(ast.parse(source)):
        if not isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        waited: dict[str, int] = {}
        reads: list[tuple[str, int]] = []
        for node in ast.walk(fn):
            if isinstance(node, ast.While) and "read_" not in ast.unparse(node.test):
                waited |= {ast.unparse(n.value): node.lineno for n in ast.walk(node.test)
                           if isinstance(n, ast.Attribute) and n.attr in ("exists", "is_file")}
            elif isinstance(node, ast.Call) and node.args and ast.unparse(node.func).endswith("_wait_for"):
                waited[ast.unparse(node.args[0])] = node.lineno
            elif isinstance(node, ast.Attribute) and node.attr in ("read_text", "read_bytes"):
                reads.append((ast.unparse(node.value), node.lineno))
        found |= {line for name, line in reads if line > waited.get(name, line)}
    return sorted(found)


def test_no_test_reads_a_file_it_only_waited_to_be_there():
    names = subprocess.run(["git", "ls-files", "*tests/*.py"], cwd=ROOT, capture_output=True, text=True,
                           check=True).stdout.splitlines()
    found = {name: lines for name in names if (ROOT / name).is_file()
             and (lines := reads_what_it_only_waited_for((ROOT / name).read_text(encoding="utf-8")))}
    assert len(names) > 1000 and not found, found


def test_control_both_waits_as_they_were_are_found():
    helper = "def f(child):\n    h._wait_for(result, child)\n    return result.read_text()\n"
    loop = "def f():\n    while not ready.exists() and busy():\n        pass\n    return int(ready.read_text())\n"
    assert reads_what_it_only_waited_for(helper) == [3] and reads_what_it_only_waited_for(loop) == [4]
    assert reads_what_it_only_waited_for(helper.replace("h._wait_for(result, child)", "child.join(120)")) == []
    assert reads_what_it_only_waited_for(loop.replace("ready.exists()", "(ready.exists() and ready.read_text())")) == []
