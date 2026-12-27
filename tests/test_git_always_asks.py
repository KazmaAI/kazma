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
ASK = (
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
    """python -c "import subprocess; subprocess.run(['git', 'push'])\"""", "git log --output x", "git stash show --output=x", "git config --global --edit",
)
READ = (
    "git diff --text", "git log --format='%h %s' -5", "git rev-list --filter=blob:none HEAD", "git branch --format=%(refname)",
    r"cd C:\git && dir", r"dir C:\git", "type a.txt | findstr git", "echo it's fine",
    "cat <<EOF\nit's fine\nEOF", "bash ./git-status.sh", "bash build.sh", "powershell git status",
    """python -c "print('git push')\"""", "sh -c 'git status'", "echo $(git log)", "git status\ngit diff", "git branch --list topic",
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


@pytest.mark.parametrize("name", ("exec", "shell_exec", "run_command", "code_exec", "python_exec"))
def test_command_tools_under_yolo(monkeypatch, name):
    monkeypatch.setattr(hitl, "standing_approval", lambda tid, tool: BY_YOLO)
    mw = SafetyMiddleware()
    for command in ASK + READ:
        args = ({"code": f"os.system({command!r})"} if name in ("python_exec", "code_exec")
                else {"command": command})
        assert _tc_is_git_write({"name": name, "arguments": args}) is (command in ASK)
        assert mw._allowed_without_asking(name, json.dumps(args), "", "git-test", True) is (command in READ)


def test_python_program_calls(monkeypatch):
    monkeypatch.setattr(hitl, "standing_approval", lambda tid, tool: BY_YOLO)
    writes = (
        "os.spawnve(0, 'git', ['git', 'commit'], env)", "os.execle('git','git','push',env)",
        "subprocess.run(['git','commit','-m','x'])", "os.system('git push')",
        "from subprocess import Popen as start; start(['git', action])",
        "import os as o; o.execvp('git', ['git', 'commit'])",
        "from os import spawnlp; spawnlp(0, 'git', 'git', 'add', '.')",
        "import subprocess as s; s.call(args=['git', 'status', option])",
        "from os import popen; popen('git push')", "subprocess.getoutput('git add .')",
        "subprocess.check_call(['git', 'merge'])", "subprocess.check_output(('git', 'pull'))",
        "subprocess.getstatusoutput('git commit')",
    )
    ordinary = (
        "# don't stop", "git = 'git commit'", "print('git push')", "git push", "run('git push')",
        "subprocess.run(['git', 'log', '--format=%h %s'])", "os.system('git diff')",
        "from os import spawnv; spawnv(0, 'git', ['git', 'status'])", "os.execl('git','git','log')",
        "subprocess.run(['echo', 'git', 'commit'])", "subprocess.run(['git','commit']) !!!",
    )
    wrong = set()
    for code in writes + ordinary:
        for tool in ("python_exec", "code_exec"):
            args = {"code": code}
            graph = _tc_is_git_write({"name": tool, "arguments": args})
            allowed = SafetyMiddleware()._allowed_without_asking(tool, json.dumps(args), "", "git-test", True)
            if graph is not (code in writes) or allowed is not (code in ordinary):
                wrong.add(code)
    assert not wrong, repr(wrong)
