"""Git changes require a fresh decision on both approval paths."""
from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from kazma_core.agent.graph_tool_worker import _tc_is_git_write, tool_worker_node
from kazma_core.agent.task_ledger import is_git_write_command
from kazma_core.safety import hitl
from kazma_core.safety.hitl_grants import one_time_only
from kazma_core.safety.unasked import BY_TASK_GRANT, BY_TOOL_GRANT, BY_YOLO
from kazma_core.swarm.safety import SafetyMiddleware

TOOLS = ("git_commit", "git_push", "git_pull", "git_merge", "git_checkout")
ASK = tuple(x+" git push" for x in (
    "SHELL=/bin/bash", "sudo -u bob", "time -o file", "nice -n 1", "env -u X", "nohup", "timeout 5",
    "xargs -n 1", "find . -exec", "find . -execdir", "then", "do", "else", "!", "{", "&",
    "if", "while", "exec", "command", "call", "start", 'start "" /b', "if not exist x", 'if "a"=="b"')) + (
    "git tag\nv1", "git branch\nnew", "git log\n--output=x", "git tag (v1)", "git tag \x60v1\x60", "echo \x60git push\x60",
    "bash -ec 'git push'", "bash --norc -c 'git push'", "eval 'git push'", "iex 'git push'", "& {git push}", "@git push", "git status\0",
    "sh -c "*8+"echo ok", "git --help log", "git log --help", "git show --textconv", "git log --exec=x",
    "git log --show-signature", "git diff --recurse-submodules", "git remote -v x", "git reflog bad",
    "git config --list x", "git worktree show", "git symbolic-ref HEAD new",
    "powershell git push", "sudo git commit", "env git push", "xargs git add", "git diff --out=x",
    "git cat-file --filters HEAD:x", "git grep --open-files foo", "GIT log '",
    'echo "$(git push)"', "git log $(git push)", "git --paginate status", "git -C . stash push",
    "git add .", "git pull", "git checkout main", "git switch x", "git fetch",
    "git aliasname", "git -C dir push", "git -c color.ui=false commit", "git --git-dir=.git reset",
    "git --work-tree dir merge", "git --no-pager rebase", "git -c alias.x=y status",
    "git --config-env=core.editor=EDITOR log", "git -ccore.pager=more diff",
    "git diff --output=x", "git show --ext-diff", "git grep --open-files-in-pager foo",
    "git grep -Oless foo", "git branch new", "git tag v1", "git remote add x url",
    "git config user.name x", "git stash", "git worktree add foo", "git status&&git push",
    "git log;git add .", "echo x|git commit", "git status\ngit add .", "echo $(git push)",
    'cmd /c "git pull"', 'powershell -Command "git merge x"', "sh -c 'git push'",
    "git.exe restore .", "/usr/bin/git clean", r"C:\bin\git.exe commit", 'git status "',
    "git --unknown status", "git branch --list -D x", "git tag -l --delete v1",
    "git log --output x", "git stash show --output=x", "git config --global --edit",
)
READ = tuple(f"{cmd} {word} -q" for cmd in ("echo", "ls", "pytest", "grep", "cat", "dir", "type", "rg", "find")
             for word in ("git", "tests/git", "git.exe")) + (
    'grep -rn "git" docs', "pytest -k git -q", "ls git -la", "echo git push", "git branch --merged main",
    "git branch --contains X", "git branch --no-merged main", "git tag --points-at HEAD", "git tag -n",
    "git tag -n3", "git tag --contains HEAD", "git reflog -10", "git reflog show main", "git submodule status",
    "git symbolic-ref HEAD", "git notes show", "git bisect log", "git lfs ls-files",
    "git diff --text", "git log --format='%h %s' -5", "git rev-list --filter=blob:none HEAD", "git branch --format=%(refname)",
    r"cd C:\git && dir", r"dir C:\git", "type a.txt | findstr git", "echo it's fine",
    "cat <<EOF\nit's fine\nEOF", "bash ./git-status.sh", "bash build.sh", "powershell git status",
    "sh -c 'git status'", "echo $(git log)", "git status\ngit diff", "git branch --list topic",
    "if git status; then ls; fi", "if exist git dir", "if grep -q git x; then ls; fi", "command -v git", "start notepad",
    "git status", "git log --oneline", "git diff HEAD", "git show HEAD", "git blame x",
    "git grep foo", "git ls-files", "git rev-parse HEAD", "git describe", "git branch -a",
    "git tag --list", "git remote -v", "git stash list", "git worktree list",
    "git config --list", "git config --get user.name", "git -c color.ui=false status",
    "git --no-pager -C dir --git-dir=.git --work-tree . log", "grep -r foo .", "digit commit",
    'echo "git commit"', "git status && git log", "git diff --stat", "git branch --show-current",
)


def test_git_commands():
    wrong = [cmd for cmd in ASK + READ if is_git_write_command(cmd) is not (cmd in ASK)]
    assert not wrong, repr(wrong)


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize("by", (BY_YOLO, BY_TASK_GRANT, BY_TOOL_GRANT))
def test_one_decision_per_git_call(monkeypatch, tool, by):
    monkeypatch.setattr(hitl, "standing_approval", lambda tid, name: by)
    monkeypatch.setattr(hitl, "get_current_thread_id", lambda: "git-test")
    assert hitl.approval_need_reason(tool, {"enabled": True}) == ("always_ask", None)
    assert one_time_only([{"name": tool}]) == [tool]
    assert not asyncio.run(SafetyMiddleware().check(tool, "{}"))
    assert not SafetyMiddleware(allow_headless_danger=True).check_sync(tool)
    assert not asyncio.run(SafetyMiddleware(enabled=False).check(tool, "{}"))
    assert not asyncio.run(SafetyMiddleware(allow_headless_danger=True).check(tool, "{}"))

    cards = []

    class AskedError(Exception):
        pass

    def interrupt(payload):
        cards.append(payload)
        raise AskedError

    monkeypatch.setattr("langgraph.types.interrupt", interrupt)
    state = {"thread_id": "git-test", "messages": [], "tool_calls_done": [], "tool_results": {},
             "tool_calls_pending": [{"name": tool, "arguments": {}, "id": "c1"}]}
    executor = AsyncMock()
    with pytest.raises(AskedError):
        asyncio.run(tool_worker_node(state, tool_executor=executor, tracer=AsyncMock(), hitl_config={"enabled": True}))
    executor.execute.assert_not_called()
    assert cards[0]["always_ask"] and not cards[0]["yolo_allowed"]


@pytest.mark.parametrize("name", ("exec", "shell_exec", "run_command"))
def test_command_tools_under_yolo(monkeypatch, name):
    monkeypatch.setattr(hitl, "standing_approval", lambda tid, tool: BY_YOLO)
    mw = SafetyMiddleware()
    for command in ASK + READ:
        args = {"command": command}
        assert _tc_is_git_write({"name": name, "arguments": args}) is (command in ASK)
        assert mw._allowed_without_asking(name, json.dumps(args), "", "git-test", True) is (command in READ)


def test_shell_limits(monkeypatch):
    from kazma_core.safety import side_effects as se
    mw = SafetyMiddleware(allow_headless_danger=True)
    monkeypatch.setattr(mw, "is_danger_tool", lambda name: False)
    assert not mw._allowed_without_asking("shell_exec", "git push", "", "", False)
    assert not asyncio.run(mw.check("shell_exec", "git push"))
    for arg in ([], {"command": 1}, '{"command":', "x"*20001):
        assert se.git_write_call("shell_exec", arg)
    for error in (MemoryError, RecursionError):
        monkeypatch.setattr(se, "command_segments", lambda *a, **kw: (_ for _ in ()).throw(error()))
        assert se.git_write_call("shell_exec", "echo hi")


def test_git_without_operator(capsys, monkeypatch):
    from kazma_cli.ask import _hitl_decide_tty
    from kazma_core.cli.ask import ask_help_text
    assert not _hitl_decide_tty({"tool": "git_push", "always_ask": True}, stdin_consumed=True)["approved"]
    assert "--yolo" not in capsys.readouterr().err
    state = {"thread_id": "git-test", "messages": [], "tool_calls_done": [], "tool_results": {},
             "tool_calls_pending": [{"name": "git_commit", "arguments": {}, "id": "c1"}]}
    result = asyncio.run(tool_worker_node(state, tool_executor=AsyncMock(), tracer=AsyncMock(), hitl_config=None))
    assert "nobody can answer here" in str(result["tool_calls_done"])
    state["tool_calls_pending"][0]["id"] = "c2"
    monkeypatch.setattr(hitl, "get_hitl_config", lambda *_: {"enabled": False})
    result = asyncio.run(tool_worker_node(state, tool_executor=AsyncMock(), tracer=AsyncMock(), hitl_config={"enabled": False}))
    assert "approvals are off in Settings" in str(result["tool_calls_done"])
    assert "Git changes" in ask_help_text()
