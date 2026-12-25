"""What the test files over scripts/prepush.py share: the script itself, loaded once, and their stand-ins."""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parents[1]


def _load():
    spec = importlib.util.spec_from_file_location("prepush_under_test", REPO / "scripts" / "prepush.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


prepush = _load()


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@localhost", *args], cwd=repo, check=True,
                       capture_output=True)

    git("init", "-q", "-b", "main")
    (repo / ".gitignore").write_text("secret.env\n")
    for name in ("kept.py", "edited.py", "removed.py"):
        (repo / name).write_text("x = 1\n")
    git("add", "-A")
    git("commit", "-q", "-m", "one")
    (repo / "committed.py").write_text("y = 1\n")
    git("add", "-A")
    git("commit", "-q", "-m", "two")
    (repo / "edited.py").write_text("x = 2\n")
    (repo / "removed.py").unlink()
    (repo / "new.py").write_text("z = 1\n")
    (repo / "secret.env").write_text("KEY=demo\n")
    return repo


A, B = "tests/e2e/test_a.py", "tests/e2e/test_b.py"


def _prepush(monkeypatch, *flags: str, fails: tuple[str, ...] = (), near: tuple[str, ...] = (), idle: tuple[str, ...] = (),
             does: Callable[..., None] | None = None) -> int:
    """run_parts for *flags* on this checkout. Every part passes but those in *fails*, and those in *idle*, where
    nothing ran; *near* are the browser files near the change."""
    import fast_test

    monkeypatch.setattr(fast_test, "read_schedule", lambda: None)
    monkeypatch.setattr(prepush, "lower_priority", lambda: None)
    monkeypatch.setattr(prepush, "changelog_problem", lambda base: "no entry" if "changelog" in fails else "")
    monkeypatch.setattr(prepush, "MANDATORY", set())
    monkeypatch.setattr(prepush, "plan_files", lambda *args, **kw: {
        "changed": [], "near": [], "left": [], "scan near": [], "checks left": 0, "gates": [], "here": ["tests/test_a.py"], "named": {},
        "browser": [A, B], "browser near": list(near)})
    monkeypatch.setattr(prepush, "pr_plan", lambda *args, **kw: {"unit": [], "e2e": [], "jobs": {}, "reason": "control"})
    monkeypatch.setattr(prepush, "workflow_tests", lambda: {"unified-turn-lifecycle": set(), "playwright-smoke": set()})
    monkeypatch.setattr(prepush, "ci_commands", lambda *args: [])
    monkeypatch.setattr(prepush, "locked_tool", lambda group, words: words)

    def ends(part, *_):
        part.ok, part.note, part.ran_nothing = part.name not in (*fails, *idle), "1 passed", {}
        part.nothing = part.name in idle

    for name in ("run_tests", "run_commands", "run_linux", "run_browser"):
        monkeypatch.setattr(prepush, name, does or ends)
    args = prepush.parser().parse_args(list(flags))
    return prepush.run_parts(args, prepush.selected_parts(args))


def _run_main(monkeypatch, tmp_path, *, cores: int | None = None, schedule: dict | None = None,
              held: list[int] | None = None, changed: tuple[str, ...] = ("kazma-ui/kazma_ui/a.py",),
              near: bool = False, all_browsers: bool = False,
              chosen: list[str] | None = None, **parts) -> int:
    """run_parts with the plan and the parts stubbed. The machine's setting
    is *schedule* (never the real ``.kazma``), and a hold is noted in *held*,
    never made: the test process keeps its cores. The change is *changed*:
    by default one under the web UI."""
    import fast_test

    monkeypatch.setattr(fast_test, "read_schedule", lambda: schedule)
    monkeypatch.setattr(fast_test, "limit_to_cores", lambda n: (held if held is not None else []).append(n) or True)
    monkeypatch.setattr(prepush, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(prepush, "lower_priority", lambda: None)
    monkeypatch.setattr(prepush, "plan_files", lambda base, minutes, *, gates: {
        "changed": list(changed), "near": ["tests/test_a.py"], "left": [], "gates": ["tests/test_b.py"], "named": {},
        "scan near": ["tests/test_a.py"], "checks left": 0,
        "here": ["tests/test_a.py", "tests/test_b.py"],
        "browser": ["tests/e2e/test_c.py", "tests/e2e/test_d.py"], "browser near": ["tests/e2e/test_d.py"]})
    # These invented paths model a small run. The real planner treats a missing module as a deletion.
    monkeypatch.setattr(prepush, "pr_plan", lambda changed, *, scan: {"unit": ["tests/test_a.py", "tests/test_b.py"]})
    monkeypatch.setattr(prepush, "untracked_files", list)
    for name, run in parts.items():
        monkeypatch.setattr(prepush, f"run_{name}", run)
    import argparse

    args = argparse.Namespace(base="x", near=near, all_browsers=all_browsers, near_minutes=1.0, only="named",
                              whole=False, list=False, processes=None, browsers=None, cores=cores)
    return prepush.run_parts(args, chosen or [p for p in prepush.PARTS if p in parts])
