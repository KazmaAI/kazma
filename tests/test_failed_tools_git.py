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

@pytest.fixture(autouse=True)
def isolated_git(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "global"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("LC_ALL", "POSIX")
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "file")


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
    original = git.run_off_loop
    languages = []
    async def record(cmd, **kwargs):
        if cmd[1] in ("commit", "checkout", "merge"):
            languages.append((cmd[1], kwargs["env"].get("LC_ALL")))
        return await original(cmd, **kwargs)
    monkeypatch.setattr(git, "run_off_loop", record)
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
    assert {verb for verb, _ in languages} == {"commit", "checkout", "merge"}
    assert languages.count(("merge", "C")) == 2
    assert all(lang == "C" for _, lang in languages)
    run("commit", "-am", "local")
    run("checkout", "--detach")
    check(git.git_push, "not currently on a branch")
    run("checkout", "main")
    hook = root / ".git/hooks/pre-push"
    hook.write_bytes(b"#!/bin/sh\necho fatal: connection >&2\nexit 1\n")
    hook.chmod(0o755)
    check(git.git_push, "fatal: connection", branch="main")
    hook.unlink()
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "file:http")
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
            "hung up upon initial contact"]),
    (False, ["rpc failed", "hung up unexpectedly", "unexpected disconnect", "send-pack:", "unpack-objects", "bad line length"])])
def test_refusal(known, words):
    assert all(git._push_known(1, "", word + ("" if known else " not found")) == known for word in words)

@pytest.mark.parametrize("flag,summary", [(c, "") for c in " +-*="] + [("!", s) for s in ("rejected","remote rejected","remote failure")])
def test_flags(flag, summary):
    assert git._push_known(1, f"{flag}\tmain:main\t[{summary}]", "not found") == (flag == "=" or "rejected" in summary)

@pytest.mark.parametrize("first", ["auth", "rebase", "500", "lost", "remote", "separator", "return", "timeout"])
def test_push(monkeypatch, tmp_path, first, caplog):
    monkeypatch.setattr(git, "_get_workspace", lambda: tmp_path)
    monkeypatch.setattr(git, "_git_token", AsyncMock(return_value="fake"))
    monkeypatch.setattr(git, "_owners_app_token", AsyncMock(return_value="fresh"))

    calls = []
    secrets = ["fake"]
    url = "https://demo:private-word@example.invalid/r"
    def run(cmd, **kw):
        if "get-url" in cmd:
            assert "--push" in cmd
        if "push" not in cmd:
            return subprocess.CompletedProcess(cmd, 0, url, "")
        assert "--porcelain" in cmd and url not in cmd
        assert cmd[cmd.index("--") + 1] == "origin"
        secrets.append(kw["env"]["GIT_CONFIG_VALUE_0"].split()[-1])
        calls.append(kw["env"].get("LC_ALL"))
        if first == "timeout":
            raise subprocess.TimeoutExpired(cmd, 1)
        word = {
            "auth": "authentication failed", "rebase": "remote: non-fast-forward",
            "500": "RPC failed; HTTP 500", "lost": "RPC failed", "remote": "remote: not found", "separator": "remote: hook\u2028error: RPC failed; HTTP 413",
            "return": "remote: hook\rfatal: the remote end hung up unexpectedly\nnot found",
        }[first]
        if first in ("lost", "500"):
            word += "\nAuthentication failed\nremote: Authentication failed\nerror: failed to push some refs"
        if len(calls) == 1:
            return subprocess.CompletedProcess(cmd, int(first != "rebase"), "", word + "\n" + " ".join(secrets) + " " + url)
        return subprocess.CompletedProcess(cmd, 1, "!\ta:b\t[rejected]", "")
    monkeypatch.setattr(git, "run_off_loop", AsyncMock(side_effect=run))
    if first == "rebase":
        text = asyncio.run(git.git_push(branch="main"))
        assert text.startswith("remote: non-fast-forward")
        assert all(value not in text + caplog.text for value in [*secrets, "private-word"])
        assert not any("fetch" in call.args[0] or "rebase" in call.args[0] for call in git.run_off_loop.await_args_list)
        assert calls == ["C"]
        return
    retry = first == "auth"
    text = check(git.git_push, "[rejected]" if retry else "Error:", not retry, branch="main")
    assert all(value not in text + caplog.text for value in secrets)
    assert "private-word" not in text and calls == ["C"] * (2 if retry else 1)
    assert "private-word" not in caplog.text and caplog.text.count("git failed") == 1
    if first == "timeout":
        monkeypatch.setattr(git, "run_off_loop", AsyncMock(side_effect=[subprocess.CompletedProcess([], 0, "local", ""), TimeoutError()]))
        check(git.git_pull, "Nothing merged")

@pytest.fixture
def local_git(tmp_path, monkeypatch):
    root = tmp_path / "src"
    root.mkdir()
    monkeypatch.setattr(git, "_get_workspace", lambda: root)
    monkeypatch.setattr(git, "_git_token", AsyncMock(return_value=""))
    monkeypatch.setattr(git, "_owners_app_token", AsyncMock(return_value=""))

    def run(*args):
        return subprocess.run(["git", *args], cwd=root, capture_output=True, check=True, timeout=10).stdout

    run("init", "-b", "main")
    run("-c", "user.email=test@example.invalid", "-c", "user.name=Test", "commit", "--allow-empty", "-m", "base")
    run("clone", "--bare", ".", "../bare")
    run("remote", "add", "team", "../bare")
    run("fetch", "team")
    run("branch", "--set-upstream-to=team/main")
    return run


def test_tracking_pull(local_git):
    assert "up to date" in asyncio.run(git.git_pull())


def test_tracking_push(local_git):
    local_git("init", "--bare", "../destination")
    local_git("remote", "set-url", "--push", "team", "../destination")
    asyncio.run(git.git_push(remote="team"))
    assert local_git("--git-dir=../destination", "rev-parse", "main") == local_git("rev-parse", "HEAD")


@pytest.mark.parametrize("mode", ["drop", "413", "initial", "closed", "scheme"])
def test_push_transport(local_git, mode, monkeypatch):
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "http:git:file:nosuchfixture")
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from threading import Thread

    local_git("init", "--bare", "../empty")
    received = []
    refs = local_git(
        "receive-pack", "--stateless-rpc", "--advertise-refs", "../empty")

    class Handler(BaseHTTPRequestHandler):
        def handle(self):
            self.request.settimeout(5)
            if mode == "initial":
                self.request.recv(2048)
                self.request.sendall(refs[:-4])  # close before the flush packet
                return
            super().handle()

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "application/x-git-receive-pack-advertisement")
            self.end_headers()
            self.wfile.write(b"001f# service=git-receive-pack\n0000" + refs)

        def do_POST(self):
            received.append(self.rfile.read(int(self.headers["Content-Length"])))
            if mode == "413":
                self.send_error(413)

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        host = f"127.0.0.1:{server.server_port}/repo"
        if mode in ("closed", "scheme"):
            server.server_close()
            scheme = "git" if mode == "closed" else "nosuchfixture"
            local_git("remote", "add", "target", f"{scheme}://{host}")
            check(git.git_push, "unable to connect" if mode == "closed" else "remote-nosuchfixture", remote="target")
            return
        scheme = "git" if mode == "initial" else "http"
        local_git("remote", "add", "target", f"{scheme}://{host}")
        if mode == "drop":
            local_git("remote", "set-url", "--push", "target", "../bare")
            local_git("remote", "set-url", "--push", "--add", "target", f"http://{host}")
            local_git("branch", "--unset-upstream")
        thread = Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            words = {"initial": "initial contact", "413": "HTTP 413", "drop": "[up to date]"}
            check(git.git_push, words[mode], mode == "drop", remote="target")
            if mode != "initial":
                assert len(received) == 1 and b"PACK" in received[0]
        finally:
            server.shutdown()
            thread.join(5)


def test_partial_push():
    refused = "!\ta:b\t[remote rejected]"
    assert git._push_known(1, refused, "unpack-objects failed")
    assert not git._push_known(1, refused + "\n*\tc:d\t[new branch]", "authentication failed")
    assert not git._push_known(1, refused, "RPC failed; HTTP 413\nRPC failed; HTTP 500")
    assert not git._push_known(1, "*\ta:b\t[new branch]", "RPC failed; HTTP 413")
    for detail in ("rpc failed", "unexpected disconnect", "hung up unexpectedly"):
        assert not git._push_known(1, refused, detail)


@pytest.mark.parametrize("end", ["", "\nfatal: the remote end hung up unexpectedly"])
@pytest.mark.parametrize("why", [
    "fatal: could not read from remote repository.", "error: failed to push some refs to '../x'", "fatal: transport 'file' not allowed",
])
def test_a_push_that_began_with_a_submodule_is_never_known(why, end):
    """Git pushes the submodules first: one may have arrived before the next failed. The last line comes
    from another process, sometimes too late to be read."""
    assert not git._push_known(1, "", f"Pushing submodule 'mod'\n{why}{end}")
    assert git._push_known(1, "", why)


@pytest.mark.parametrize("end", ["", "\nfatal: the remote end hung up unexpectedly"])
def test_a_push_that_a_submodule_stopped_is_never_known(end):
    """Git's look at a submodule failed: the last line comes from another process, sometimes too late to be read."""
    why = "fatal: src refspec 'refs/heads/feature' must name a ref"
    assert not git._push_known(128, "", f"{why}\nfatal: process for submodule 'mod' failed{end}")
    assert git._push_known(128, "", why)


@pytest.mark.parametrize("mode", ["mirror", "force", "force-new", "only", "only-new", "submodule", "submodule-branch", "blocked"])
def test_push_settings(local_git, mode, monkeypatch):
    run = local_git
    run("config", "user.name", "Demo")
    run("config", "user.email", "demo@example.invalid")
    run("init", "--bare", "../backup")
    if mode.startswith("only"):
        run("config", "remote.backup.pushurl", "../backup")
    else:
        run("remote", "add", "backup", "../backup")
    if mode.endswith("-new"):
        run("branch", "--unset-upstream")
    if mode == "mirror":
        run("config", "remote.backup.mirror", "true")
    if mode.startswith("force"):
        run("commit", "--allow-empty", "-m", "remote")
        run("push", "backup", "main")
        tip = run("rev-parse", "HEAD")
        run("checkout", "-B", "main", "HEAD^")
        run("config", "remote.backup.push", "+refs/heads/*:refs/heads/*")
        check(git.git_push, "[rejected]", remote="backup")
        assert run("--git-dir=../backup", "rev-parse", "main") == tip
        return
    if mode == "blocked":
        monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "none")
        check(git.git_push, "transport 'file' not allowed", remote="backup")
        return
    if mode.startswith("submodule"):
        if mode == "submodule-branch":
            run("checkout", "-b", "feature", "--track", "team/main")
        run("-c", "protocol.file.allow=always", "submodule", "add", "../bare", "mod")
        run("-C", "mod", "-c", "user.name=Demo", "-c", "user.email=d@example.invalid",
            "commit", "--allow-empty", "-m", "child")
        if mode == "submodule-branch":
            run("-C", "mod", "remote", "add", "backup", "../../bare")
        run("commit", "-am", "parent")
        run("config", "push.recurseSubmodules", "on-demand")
        text = check(git.git_push, "push.recurseSubmodules", True, remote="backup")
        assert "push its commits separately" in text
        return
    asyncio.run(git.git_push(remote="backup"))
    assert run("--git-dir=../backup", "rev-parse", "main") == run("rev-parse", "HEAD")
    assert run("config", "branch.main.remote").strip() == (b"backup" if mode.endswith("-new") else b"team")


@pytest.mark.parametrize("mode", ["tag", "tag-new", "HEAD", "refs/heads/*", "HEAD:"])
def test_push_names(local_git, mode):
    run = local_git
    run("-c", "user.email=test@example.invalid", "-c", "user.name=Test", "commit", "--allow-empty", "-m", "next")
    run("tag", "v1")
    if mode == "tag-new":
        run("branch", "--unset-upstream")
    if mode in ("refs/heads/*", "HEAD:"):
        run("config", "remote.team.push", mode.rstrip(":") + ":refs/for/main")
        check(git.git_push, "remote.team.push", remote="team")
        assert run("--git-dir=../bare", "rev-parse", "main") == run("rev-parse", "HEAD^")
        return
    asyncio.run(git.git_push(branch="HEAD" if mode == "HEAD" else "v1", remote="team"))
    assert run("--git-dir=../bare", "rev-parse", "main" if mode == "HEAD" else "refs/tags/v1") == run("rev-parse", "HEAD")


def test_a_branch_that_follows_a_local_one_is_said(local_git):
    local_git("remote", "add", "fork", "../bare")
    local_git("checkout", "-b", "work", "--track", "main")
    check(git.git_pull, "follows a local branch", remote="fork")


@pytest.mark.parametrize("mode", ["missing", "fork", "untracked", "named"])
def test_pull_choice(local_git, mode):
    local_git("remote", "add", "fork", "../bare")
    if mode == "named":
        local_git("branch", "--unset-upstream")
        check(git.git_pull, "no tracking", remote="fork")
        assert local_git("rev-parse", "fork/main") == local_git("rev-parse", "main")
    elif mode == "untracked":
        local_git("branch", "--unset-upstream")
        text = check(git.git_pull, "Nothing fetched")
        assert "team" in text and "fork" in text
    else:
        check(git.git_pull, "not a remote" if mode == "missing" else "team", remote=mode)


def test_push_diagnostics():
    known = git._push_known
    size = "RPC failed; HTTP 413"
    side = "send-pack: unexpected disconnect while reading sideband packet"
    end = "fatal: the remote end hung up unexpectedly"
    ref = "=\ta:b\t[up to date]"
    assert known(1, "", size)
    assert known(1, "", f"{size}\n{side}\n{end}")
    assert not known(1, "", f"{size}\n{end}")
    assert not known(128, ref, size)
    assert not known(1, ref, "fatal: read error")
    assert not known(1, "", f"{size}\nother\n{side}")
    assert not known(1, "", f"{size}\n{side}\n{end}\n{end}")
    assert not known(1, "", "hook: git: 'remote-bad' is not a git command")
    assert known(128, "", "fatal: unable to look up missing (port 9418)")
    assert known(128, "", "fatal: transport 'ext' not allowed")
    for sep in ("\u2028", "\u0085"):
        assert not known(1, "", "hook" + sep + size)
