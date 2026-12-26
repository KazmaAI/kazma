"""A failed git or GitHub call reaches the registry as an error."""
from __future__ import annotations

import ast
import asyncio
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from kazma_core.agent.tool_registry import LocalToolRegistry, _graph_hitl_gate_ctx, call_authority
from kazma_skills.native.git_github_manager import tools as git

@pytest.mark.parametrize("case", ["status", "exit", "card", "http"])
def test_registry_records_tool_answer(monkeypatch, case):
    if case == "http":
        monkeypatch.setattr(git, "_token_and_owner", lambda: ("", True))
        monkeypatch.setattr(git, "_collect_pages", AsyncMock(return_value=([(403, "{}")], False, "HTTP 403")))
        check(git.github_read, "403", path="/users/demo")
    else:
        result = (1, "", "", "") if case == "exit" else (0, "", "", "requires approval")
        monkeypatch.setattr(git, "_git_read", AsyncMock(return_value=result, side_effect=OSError("fixture detail") if case == "status" else None))
        text = check(git.git_status, "")
        if case == "status":
            assert text.endswith("OSError") and "fixture detail" not in text

def _bad_returns(source):
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Return) and node.value and ast.unparse(node.value).lstrip("f'\"").startswith(("Error ", "SQL Error:", "Failed to ")):
            yield node.lineno

def test_failure_prefixes():
    assert list(_bad_returns('def bad(): return f"Error reading: {exc}"')) == [1]
    assert not list(_bad_returns(Path(git.__file__).read_text(encoding="utf-8")))

def check(tool, words, uncertain=False, **args):
    registry = LocalToolRegistry(include_builtins=False)
    registry.register(description="Fixture", category="test")(tool)
    with call_authority(_graph_hitl_gate_ctx, tool.__name__, args, "fixture"):
        reply = asyncio.run(registry.execute(tool.__name__, args))
    assert reply["is_error"] and reply["content"].startswith("Error:") and words in reply["content"], reply
    assert bool(reply.get("effect_uncertain")) == uncertain, reply
    return reply["content"]

def test_git_results(tmp_path, monkeypatch, caplog):
    root = tmp_path / "work"
    subprocess.run(["git", "init", "-b", "main", root], check=True, timeout=10)
    monkeypatch.setattr(git, "_get_workspace", lambda: root)
    monkeypatch.setattr(git, "_git_token", AsyncMock(return_value=""))
    monkeypatch.setattr("kazma_core.git_identity.get_commit_env", lambda: {})
    def run(*args):
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, timeout=10)
    run("config", "user.name", "Test")
    run("config", "user.email", "test@example.invalid")
    file = root / "note"
    file.write_text("base")
    run("add", "note")
    run("commit", "-m", "base")
    assert "remain staged" not in check(git.git_commit, "nothing to commit", message="empty")
    assert ". Files may remain staged." in check(git.git_commit, "pathspec", message="missing", files=["note", "missing"])
    hook = root / ".git/hooks/pre-commit"
    hook.write_bytes(b"#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    file.write_text("staged")
    assert ". Files may remain staged." in check(git.git_commit, "exit code 1", message="silent")
    hook.unlink()
    run("reset", "--hard")
    check(git.git_checkout, "absent", branch="absent")
    run("checkout", "-b", "other")
    file.write_text("other")
    run("commit", "-am", "other")
    run("clone", "--bare", ".", str(tmp_path / "remote"))
    run("--git-dir", str(tmp_path / "remote"), "update-ref", "refs/heads/main", "other")
    run("remote", "add", "origin", str(tmp_path / "remote"))
    check(git.git_pull, "no tracking")
    run("checkout", "main")
    file.write_text("local")
    check(git.git_checkout, "overwritten", branch="other")
    run("branch", "--set-upstream-to=origin/main", "main")
    for tool, args in [(git.git_merge, {"source_branch": "other"}), (git.git_pull, {})]:
        text = check(tool, "overwritten", **args)
        assert text.count("Updating ") == 1 and "git status" in text
    run("commit", "-am", "local")
    run("checkout", "--detach")
    check(git.git_push, "not currently on a branch")
    run("checkout", "main")
    hook = root / ".git/hooks/pre-push"
    hook.write_bytes(b"#!/bin/sh\necho fatal: connection >&2\nexit 1\n")
    hook.chmod(0o755)
    check(git.git_push, "fatal: connection", branch="main")
    hook.unlink()
    run("remote", "add", "closed", "http://127.0.0.1:1/repo")
    run("config", "branch.main.remote", "closed")  # a pull asks the remote its branch follows
    assert "Nothing merged" in check(git.git_pull, "127.0.0.1")
    run("config", "branch.main.remote", "origin")
    check(git.git_push, "rejected", branch="main")
    assert "merge --abort" in check(git.git_pull, "CONFLICT")
    run("merge", "--abort")
    assert "merge --abort" in check(git.git_merge, "CONFLICT", source_branch="other")
    monkeypatch.setattr(git, "_merge_upstream", AsyncMock(side_effect=TimeoutError()))
    check(git.git_pull, "TimeoutError", True)
    secret = "ghp_" + "x" * 36
    for tool, args in [(git.git_commit, {"message":"a"}), (git.git_checkout, {"branch":"other"}), (git.git_merge, {"source_branch":"other"})]:
        monkeypatch.setattr(git, "run_off_loop", AsyncMock(return_value=subprocess.CompletedProcess([], 1, "https://u:hidden@example.invalid", secret + "\nAuthorization: Basic " + "A1" * 20)))
        answer = check(tool, "Error:", **args) + caplog.text
        assert "hidden" not in answer and secret not in answer and "A1" * 20 not in answer
    monkeypatch.setattr(git, "run_off_loop", AsyncMock(side_effect=TimeoutError()))
    check(git.git_merge, "Error:", True, source_branch="other")

@pytest.mark.parametrize("direct", [False, True])
@pytest.mark.parametrize("code", [301, 302, 307, 308, 422, 404, 409, 408, 429, 502, 0])
@pytest.mark.parametrize("tool,args", [
    (git.github_create_pr, dict(title="pr", body="body", head="topic")),
    (git.github_merge_pr, dict(number=1)), (git.github_create_issue, dict(title="issue", body="body")),
    (git.github_comment_issue, dict(number=1, body="body")),
])
def test_github_result(monkeypatch, direct, code, tool, args):
    from kazma_gateway.routers.github_client import GitHubClient, GitHubError
    client = AsyncMock()
    client.__aenter__.return_value = client
    monkeypatch.setattr(git, "_resolve_owner_repo", AsyncMock(return_value=("demo", "repo")))
    monkeypatch.setattr(git, "_get_shared_client", lambda: None if direct else GitHubClient("fake"))
    monkeypatch.setattr(git, "_in_the_owners_space", lambda: True)
    monkeypatch.setattr(git, "_env_token", lambda: "fake")
    monkeypatch.setattr(git.httpx, "AsyncClient", lambda **kw: client)
    send = client.request if not direct else client.put if tool == git.github_merge_pr else client.post
    if 300 <= code < 400:
        for host in ("api.github.com", "outside.invalid"):
            url = "https://" + host + "/repos/new"
            send.return_value = git.httpx.Response(code, headers={"Location": url}, json={})
            assert (url in check(tool, "moved", **args)) == (host == "api.github.com")
        assert send.await_count == 2
        if not direct:
            reader = GitHubClient("fake")
            reader._client = client
            with pytest.raises(GitHubError):
                asyncio.run(reader.get("/repos/demo/repo"))
        return
    send.return_value = git.httpx.Response(code, json={"message": "fixture"})
    if not code:
        send.side_effect = TimeoutError("fixture")
    check(tool, "fixture", code in (0, 502), **args)
    if tool == git.github_merge_pr and code == 422:
        send.return_value = git.httpx.Response(200, json={"merged": False, "message": "blocked"})
        check(tool, "blocked", **args)

@pytest.mark.parametrize("status", ["not found", "unknown"])
def test_receipt(monkeypatch, status):
    from kazma_core.safety import github_follow
    monkeypatch.setattr(github_follow, "linked_token", lambda: "fake")
    monkeypatch.setattr(github_follow, "permission_sentence", AsyncMock(return_value=""))
    monkeypatch.setattr(git, "_act_one", AsyncMock(side_effect=[("already", None), (status, None), ("followed", None)]))
    text = check(git.github_follow, "bob: " + status, status == "unknown", users=["ada", "bob", "cy"])
    assert "ada: already" in text and "cy: followed" in text

@pytest.mark.parametrize("code", [-9, 0, 1, 128, 129])
def test_exit(code):
    if code in (1, 128):
        with pytest.raises(git.KnownEffectError):
            git._git_result(code, "")
    else:
        assert git._git_result(code, "") == ("Error: " if code else "")

@pytest.mark.parametrize("known,words", [
    (True, ["unable to access '", "could not read from remote repository", "authentication failed", "could not read username",
            "could not read password", "not found", "not currently on a branch", "src refspec", "failed to push some refs",
            "hung up unexpectedly upon initial contact: not found"]),
    (False, ["rpc failed", "hung up unexpectedly", "unexpected disconnect", "send-pack:", "unpack-objects", "bad line length"])])
def test_refusal(known, words):
    assert all(git._push_known(1, "", word + ("" if known else " not found")) == known for word in words)

@pytest.mark.parametrize("flag,summary", [(c, "") for c in " +-*="] + [("!", s) for s in ("rejected","remote rejected","remote failure")])
def test_flags(flag, summary):
    assert git._push_known(1, f"{flag}\tmain:main\t[{summary}]", "not found") == (flag == "=" or "rejected" in summary)

@pytest.mark.parametrize("first", ["auth", "rebase", "500", "lost", "remote", "timeout"])
def test_push(monkeypatch, tmp_path, first, caplog):
    monkeypatch.setattr(git, "_get_workspace", lambda: tmp_path)
    monkeypatch.setattr(git, "_git_token", AsyncMock(return_value="fake"))
    monkeypatch.setattr(git, "_owners_app_token", AsyncMock(return_value="fresh"))
    monkeypatch.setattr(git, "_rebase_onto_remote", AsyncMock(return_value=None))
    calls = []
    def run(cmd, **kw):
        if "push" not in cmd:
            return subprocess.CompletedProcess(cmd, 0, "https://demo:private-word@example.invalid/r", "")
        assert "--porcelain" in cmd
        calls.append(kw["env"].get("LC_ALL"))
        if first == "timeout":
            raise subprocess.TimeoutExpired(cmd, 1)
        word = {"auth": "authentication failed", "rebase": "fetch first", "500": "RPC failed; HTTP 500", "lost": "RPC failed", "remote": "remote: not found"}[first]
        if first in ("lost", "500"):
            word += "\nremote: Authentication failed\nerror: failed to push some refs"
        return subprocess.CompletedProcess(cmd, int(first != "rebase"), "", word) if len(calls) == 1 else subprocess.CompletedProcess(cmd, 1, "!\ta:b\t[rejected]", "")
    monkeypatch.setattr(git, "run_off_loop", AsyncMock(side_effect=run))
    retry = first in ("auth", "rebase")
    text = check(git.git_push, "[rejected]" if retry else "Error:", not retry, branch="main")
    assert "private-word" not in text and calls == ["C"] * (2 if retry else 1)
    assert "private-word" not in caplog.text and caplog.text.count("git failed") == 1
    if first == "timeout":
        monkeypatch.setattr(git, "run_off_loop", AsyncMock(side_effect=[subprocess.CompletedProcess([], 0, "local", ""), TimeoutError()]))
        check(git.git_pull, "Nothing merged")
