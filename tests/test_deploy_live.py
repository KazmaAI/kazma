"""Every deploy is checked, and undone if it fails (resilience plan C2).

``scripts/deploy_live.py`` pulls into the live install, reloads it, checks it
(the new commit answering, ready and deep health, one test turn kept out of
memory, a clean log since the boot) and, when a check fails, reverts the
deployed commits on ``main``, pulls the revert into the live install, reloads
and pages the owner naming the failed check.

Real git repositories in a temporary folder (an origin, a dev clone, a live
clone) and a stub server; the reload and the page are recorded, never run. A
good deploy passes; a planted bad one is undone; ``--no-revert`` (the
negative control) leaves it deployed.
"""

from __future__ import annotations

import ast
import contextlib
import importlib.util
import io
import json
import subprocess
import sys
import threading
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("_deploy_live", ROOT / "scripts" / "deploy_live.py")
deploy_live = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = deploy_live
spec.loader.exec_module(deploy_live)


#: The test's own git starts no maintenance that outlives the command: it
#: would work on the repositories beside what is tested.
_ALONE = ("-c", "maintenance.auto=false", "-c", "gc.auto=0")


def _matches_by_name() -> bool:
    """Whether this machine's git makes the revert as it is asked. CI's does;
    Debian's (2.47, the local Linux check) matches files by their contents."""
    said = subprocess.run(["git", "--version"], capture_output=True, text=True, check=True).stdout.split()[2]
    return [int(n) for n in said.split(".")[:2]] >= [int(n) for n in deploy_live.REVERT_GIT.split(".")]


MATCHES_BY_NAME = _matches_by_name()
_REVERT_GIT = deploy_live.REVERT_GIT


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *_ALONE, *args], capture_output=True, text=True,
                          check=True).stdout.strip()


@pytest.fixture
def repos(tmp_path, monkeypatch):
    # The machine's git settings do not decide the deploy: with none (a fresh
    # machine, CI on 2026-11-09), a pull into a checkout with its own commit
    # stopped at "Need to specify how to reconcile divergent branches". The
    # developer's own `pull.rebase` had hidden it.
    if not MATCHES_BY_NAME:
        # The deploy refuses to start on such a git (its own test); all else
        # of it is tested there too, with no two files alike.
        monkeypatch.setattr(deploy_live, "REVERT_GIT", "2.43")
    empty = tmp_path / "gitconfig"
    empty.write_text("", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(empty))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--bare", "-b", "main", str(origin)], capture_output=True, check=True)
    dev = tmp_path / "dev"
    subprocess.run(["git", "clone", str(origin), str(dev)], capture_output=True, check=True)
    for repo in (dev,):
        _git(repo, "config", "user.email", "t@example.com")
        _git(repo, "config", "user.name", "t")
    (dev / "app.txt").write_text("v1\n", encoding="utf-8")
    _git(dev, "add", "app.txt")
    _git(dev, "commit", "-m", "v1")
    _git(dev, "push", "origin", "HEAD:main")
    live = tmp_path / "live"
    subprocess.run(["git", "clone", str(origin), str(live)], capture_output=True, check=True)
    _git(live, "config", "user.email", "t@example.com")
    _git(live, "config", "user.name", "t")
    return dev, live


def _push(dev: Path, text: str) -> str:
    (dev / "app.txt").write_text(text, encoding="utf-8")
    _git(dev, "commit", "-am", text.strip())
    _git(dev, "push", "origin", "HEAD:main")
    return _git(dev, "rev-parse", "HEAD")


class _Stub(BaseHTTPRequestHandler):
    commit = ""
    answer = "OK"
    memory = (200, {"ok": True})
    bind_status = 200
    deletions: list[tuple[int, dict]] | None = None
    log: Path | None = None
    answers: list[str] | None = None
    stream = None
    calls: list[str] = []

    def _send(self, status, body, ctype="application/json"):
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self.calls.append(f"GET {self.path}")
        if self.path == "/health/live":
            return self._send(200, {"build": {"commit": self.commit[:12]}})
        return self._send(200, {"status": "ready"})

    def do_PUT(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
        self.calls.append(f"PUT {self.path}")
        self._send(*(self.memory if body == {"remember": False} else (400, {})))

    def do_DELETE(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.calls.append(f"DELETE {self.path}")
        status, answer = self.deletions.pop(0) if self.deletions else (200, {"ok": True})
        if self.log is not None and answer.get("status") == "error":  # as sse_chat's delete_session does
            with self.log.open("a", encoding="utf-8") as log:
                log.write(json.dumps({"timestamp": datetime.now(UTC).isoformat(), "level": "ERROR",
                                      "logger": "kazma_ui.sse_chat", "message": "delete_session failed: locked"}) + "\n")
        self._send(status, answer)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
        if self.path == "/api/chat/sessions":
            self.calls.append(f"POST {self.path} {body['session_id']}")
            return self._send(self.bind_status, body if self.bind_status == 200 else {"detail": "Not Found"})
        self.calls.append(f"POST {self.path}")
        if self.answers:
            self.streamed.append(body["session_id"])
            self.answer = self.answers.pop(0)
        if self.stream is not None:
            return self._send(200, self.stream, "text/event-stream")
        frame = f"event: done\ndata: {json.dumps({'content': self.answer})}\n\n".encode()
        self._send(200, frame, "text/event-stream")

    def log_message(self, *args):
        return


@pytest.fixture
def stub():
    handler = type("H", (_Stub,), {"calls": [], "answer": "OK", "commit": ""})
    server = HTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield handler, f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


@pytest.fixture
def recorded(monkeypatch):
    calls = {"live": [], "pages": []}

    def run_live(live, *args, timeout=1800):
        calls["live"].append(args)
        return 0, ""

    monkeypatch.setattr(deploy_live, "run_live", run_live)
    monkeypatch.setattr(deploy_live, "page", lambda live, title, detail: calls["pages"].append((title, detail)))
    return calls


def _server(live: Path, url: str, handler, commit_after: str):
    handler.commit = commit_after
    return deploy_live.Server(live, base=url)


def test_a_good_deploy_passes(repos, stub, recorded):
    dev, live = repos
    handler, url = stub
    after = _push(dev, "v2\n")
    assert deploy_live.deploy(live, dev=dev, server=_server(live, url, handler, after)) == 0
    assert _git(live, "rev-parse", "HEAD") == after
    assert any(a[:2] == ("scripts/service/kazma_guard.py", "--reload") for a in recorded["live"])
    assert recorded["pages"] == []
    # The test chat was kept out of memory first, and deleted after.
    puts = [c for c in handler.calls if c.startswith("PUT /api/memory/v2/chats/deploy-check-")]
    deletes = [c for c in handler.calls if c.startswith("DELETE /api/chat/sessions/deploy-check-")]
    assert puts and deletes and handler.calls.index(puts[0]) < handler.calls.index(deletes[0])


class _TwoSpacesStub(_Stub):
    """The live server once Spaces is on and the owner is in two spaces: a
    space route that names none is refused (``space_required``, 400)."""

    def _refused(self) -> bool:
        if self.headers.get("X-Kazma-Space") == "default":
            return False
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.calls.append(f"{self.command} {self.path} (no space)")
        self._send(400, {"ok": False, "code": "space_required"})
        return True

    def do_PUT(self):
        if not self._refused():
            super().do_PUT()

    def do_POST(self):
        if not self._refused():
            super().do_POST()


@pytest.fixture
def two_spaces():
    handler = type("TwoSpaces", (_TwoSpacesStub,), {"calls": [], "answer": "OK", "commit": ""})
    server = HTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield handler, f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def test_the_check_names_the_owners_own_space(two_spaces, tmp_path):
    """Live 6 Dec: the owner had made a shared space, so the test chat that
    named no space was refused (HTTP 400, space_required) and a good deploy
    was paged as failed. Every check names the owner's own space."""
    handler, url = two_spaces
    assert deploy_live.test_turn(deploy_live.Server(tmp_path, base=url)) == ""
    assert not any("(no space)" in c for c in handler.calls)


def test_control_a_check_that_names_no_space_is_refused(two_spaces, tmp_path, monkeypatch):
    handler, url = two_spaces
    monkeypatch.setattr(deploy_live, "OWNER_SPACE", "")
    problem = deploy_live.test_turn(deploy_live.Server(tmp_path, base=url))
    assert problem == "the test chat could not be kept out of memory (HTTP 400)"


@pytest.mark.parametrize("answer", ["book", "Tokyo", "not OK", "", "OK2", "حسنا لا"])
def test_test_chat_rejects_other_answers(stub, tmp_path, answer):
    handler, url = stub
    handler.answer = answer
    problem = deploy_live.test_turn(deploy_live.Server(tmp_path, base=url))
    assert "the test turn answered" in problem
    assert handler.calls.count("POST /api/chat/stream") == 2


@pytest.mark.parametrize("answer", ["OK", "ok.", "**OK**", "OK 👍", "o K a Y", "أوكي", "اوكي", "حسنا", "حسنًا"])
def test_test_chat_accepts_whole_answers(stub, tmp_path, answer):
    handler, url = stub
    handler.answer = answer
    assert deploy_live.test_turn(deploy_live.Server(tmp_path, base=url)) == ""
    assert handler.calls.count("POST /api/chat/stream") == 1


@pytest.mark.parametrize("answer", ["Sure, OK.", "OK, I'm here", "حسنًا، OK"])
def test_test_chat_with_more_than_ok_is_a_warning(stub, tmp_path, capsys, answer):
    """A chatty model is no reason to take a good update back, and a second
    chat could only fail what passed."""
    handler, url = stub
    handler.answer = answer
    assert deploy_live.test_turn(deploy_live.Server(tmp_path, base=url)) == ""
    assert "said more than OK" in capsys.readouterr().out and handler.calls.count("POST /api/chat/stream") == 1


@pytest.mark.parametrize("deletions,others,code", [(2, 0, 0), (1, 0, 0), (2, 1, 1)])
def test_a_test_chat_the_server_cannot_delete_takes_no_update_back(repos, stub, recorded, deletions, others, code):
    """The server logs an ERROR for it, and the log check counted that line.
    Any other ERROR still fails the deploy, another chat's failed deletion too."""
    dev, live = repos
    handler, url = stub
    after = _push(dev, "v2\n")
    handler.log = live / ".kazma" / "kazma.log"
    handler.log.parent.mkdir(exist_ok=True)
    handler.deletions = [(200, {"status": "error"})] * deletions
    if others:
        handler.log.write_text(json.dumps({"timestamp": "2999-01-01T00:00:00+00:00", "level": "ERROR",
                                           "logger": "kazma_ui.sse_chat", "message": "delete_session failed: x"}) + "\n",
                               encoding="utf-8")
    assert deploy_live.deploy(live, dev=dev, server=_server(live, url, handler, after)) == code
    assert len(recorded["pages"]) == code


def test_test_chat_retries_in_a_new_private_chat(stub, tmp_path):
    handler, url = stub
    handler.answers = ["wrong", "OK"]
    handler.streamed = []
    assert deploy_live.test_turn(deploy_live.Server(tmp_path, base=url)) == ""
    chats = [call.split()[-1] for call in handler.calls if call.startswith("POST /api/chat/sessions ")]
    assert len(set(chats)) == 2 and handler.streamed == chats
    assert handler.calls == [call for chat in chats for call in (
        f"POST /api/chat/sessions {chat}", f"PUT /api/memory/v2/chats/{chat}/memory",
        "POST /api/chat/stream", f"DELETE /api/chat/sessions/{chat}",
    )]


@pytest.mark.parametrize("status,body", [(404, {"ok": False, "code": "not_found", "error": "not_found"}),
                                         (500, {}), (200, {"ok": False})])
def test_test_chat_requires_keep_out(stub, tmp_path, status, body):
    handler, url = stub
    handler.memory = status, body
    problem = deploy_live.test_turn(deploy_live.Server(tmp_path, base=url))
    assert "kept out of memory" in problem and f"HTTP {status}" in problem
    assert "POST /api/chat/stream" not in handler.calls
    assert handler.calls[-1].startswith("DELETE /api/chat/sessions/")


def test_test_chat_skips_only_a_missing_route(stub, tmp_path, capsys):
    handler, url = stub
    handler.bind_status = 404
    handler.memory = 404, {"detail": "Not Found"}
    assert deploy_live.test_turn(deploy_live.Server(tmp_path, base=url)) == ""
    assert any(c.startswith("PUT ") for c in handler.calls)
    assert "skipped" in capsys.readouterr().out and "POST /api/chat/stream" in handler.calls


@pytest.mark.parametrize("statuses", [(204,), (404,), (500, 200), (500, 500), (200, 200)])
def test_test_chat_cleanup_warns_only_after_retry(stub, tmp_path, capsys, statuses):
    handler, url = stub
    body = {"status": "error"} if statuses == (200, 200) else {}
    handler.deletions = [(status, body) for status in statuses]
    assert deploy_live.test_turn(deploy_live.Server(tmp_path, base=url)) == ""
    deletes = [c for c in handler.calls if c.startswith("DELETE ")]
    assert deletes == [deletes[0]] * len(statuses)
    warning = capsys.readouterr().out
    if statuses[-1] == 500 or body:
        assert f"the test chat {deletes[0].split('/')[-1]} could not be deleted (HTTP {statuses[-1]})" in warning
    else:
        assert not warning


def test_test_chat_reports_cleanup_beside_failure_without_echoing_text(stub, tmp_path, capsys):
    handler, url = stub
    handler.deletions = [(500, {})] * 2
    handler.answer = "fake-token https://example.invalid/" + "x" * 100
    problem = deploy_live.test_turn(deploy_live.Server(tmp_path, base=url))
    warning = capsys.readouterr().out
    assert "the test turn answered" in problem and "could not be deleted (HTTP 500)" in problem
    assert "could not be deleted" in warning
    assert all(s not in problem + warning for s in ("fake-token", "example.invalid", "xxxxx"))


@pytest.mark.parametrize("stream", [b"", b'event: error\ndata: {}\n\nevent: done\ndata: {"content":"OK"}\n\n',
                                    b'event: done\ndata: {"stopped_for_shutdown":true}\n\n'])
def test_test_chat_does_not_repeat_broken_streams(stub, tmp_path, stream):
    handler, url = stub
    handler.stream = stream
    assert deploy_live.test_turn(deploy_live.Server(tmp_path, base=url))
    assert handler.calls.count("POST /api/chat/stream") == 1
    assert handler.calls[-1].startswith("DELETE /api/chat/sessions/")


def test_a_bad_deploy_is_undone_and_the_page_names_the_check(repos, stub, recorded):
    dev, live = repos
    handler, url = stub
    before = _git(live, "rev-parse", "HEAD")
    after = _push(dev, "v2 broken\n")
    handler.answer = "Something went wrong."
    assert deploy_live.deploy(live, dev=dev, server=_server(live, url, handler, after)) == 1
    # Reverted on main and pulled: the live tree is the one before the deploy.
    assert (live / "app.txt").read_text(encoding="utf-8") == "v1\n"
    assert _git(live, "rev-parse", "HEAD") != before          # a revert commit, never a reset
    # The revert is on origin/main (built in no checkout), never on the one
    # the script ran from.
    assert _git(dev.parent / "origin.git", "log", "-1", "--format=%s", "main") == 'Revert "v2 broken"'
    (title, detail), = recorded["pages"]
    assert title == "A deploy failed and was undone" and "the test turn answered" in detail


def test_without_revert_the_bad_deploy_stays(repos, stub, recorded):
    # The negative control.
    dev, live = repos
    handler, url = stub
    after = _push(dev, "v2 broken\n")
    handler.answer = "nope"
    assert deploy_live.deploy(live, dev=dev, revert=False, server=_server(live, url, handler, after)) == 1
    assert (live / "app.txt").read_text(encoding="utf-8") == "v2 broken\n"
    assert recorded["pages"][0][0] == "A deploy failed its checks"


def test_a_modified_live_checkout_is_left_alone(repos, recorded):
    dev, live = repos
    (live / "app.txt").write_text("edited by hand\n", encoding="utf-8")
    _push(dev, "v2\n")
    assert deploy_live.deploy(live, dev=dev) == 2
    assert recorded["live"] == []


def test_an_install_changed_since_its_last_deploy_is_not_deployed(repos, recorded, monkeypatch):
    """Before it pulls, the deploy asks the live install's own check whether
    it is as its last deploy recorded: changed, nothing is pulled and the
    owner is paged with what changed. An install whose code cannot check yet
    (exit 1: deployed before the check) goes on, said (the control)."""
    dev, live = repos
    _push(dev, "v2\n")
    before = _git(live, "rev-parse", "HEAD")
    asked = []

    def run_live(live_dir, *args, timeout=1800):
        asked.append(args)
        if "--check" in args:
            return 10, "kazma-core/kazma_core/x.py\n.git/hooks/post-merge\n"
        return 0, ""

    def went_on(*_args, **_kwargs):
        raise AssertionError("the deploy pulled and reloaded")

    monkeypatch.setattr(deploy_live, "run_live", run_live)
    monkeypatch.setattr(deploy_live, "wait_for_build", went_on)
    assert deploy_live.deploy(live, dev=dev, server=deploy_live.Server(live, base="http://127.0.0.1:9")) == 2
    assert _git(live, "rev-parse", "HEAD") == before
    assert asked == [("-m", "kazma_core.safety.install_drift", "--check")]
    title, detail = recorded["pages"][-1]
    assert "changed since the last" in title and ".git/hooks/post-merge" in detail

    monkeypatch.setattr(deploy_live, "run_live", lambda live_dir, *a, timeout=1800: (1, "usage"))
    assert deploy_live.install_as_recorded(live) is True


def test_the_deploys_git_runs_no_hook_of_the_live_checkout(repos, tmp_path):
    """A hook in the live checkout ran as the owner at the deploy's pull: the
    deploy's git runs none (``core.hooksPath`` to nothing). Control: git run
    without it runs the hook."""
    _dev, live = repos
    marker = tmp_path / "hook-ran"
    hook = live / ".git" / "hooks" / "post-checkout"
    hook.write_text(f"#!/bin/sh\necho ran > '{marker.as_posix()}'\n", encoding="utf-8", newline="\n")
    hook.chmod(0o755)
    deploy_live.git(live, "checkout", "-q", "-b", "through-the-deploy")
    assert not marker.exists()
    _git(live, "checkout", "-q", "-b", "plain")
    assert marker.exists()


def test_the_deploys_git_takes_the_one_no_hook_setting():
    """The deploy's hooks settings are ``git_read.no_hook_settings()``, not
    a copy of its own: a copy said ``core.hooksPath=nul`` on Windows, a
    folder of the live work tree to git, and left hooks a configuration
    names running."""
    from kazma_core.safety.git_read import no_hook_settings

    words = deploy_live.GIT_PROGRAMS_OFF
    pairs = {tuple(words[i + 1].split("=", 1)) for i in range(0, len(words), 2) if words[i] == "-c"}
    assert set(no_hook_settings()) <= pairs
    assert ("core.fsmonitor", "false") in pairs


@pytest.mark.skipif(sys.platform != "win32", reason="os.devnull names a work-tree folder only on Windows")
def test_a_hook_in_the_live_checkouts_nul_folder_is_never_found(repos, tmp_path):
    """A hook planted in the live checkout's ``nul`` folder (through a
    ``\\\\?\\`` path) was found by the deploy's git while its hooks path was
    ``os.devnull``. Control: that old setting finds it."""
    import os

    from tests.test_git_hooks_null_device import _plant

    _dev, live = repos
    mark = tmp_path / "hook-ran"
    written, made = _plant("nul", live, mark)
    assert written, "the hook could not be planted"

    def commit(*settings: str) -> str:
        return subprocess.run(["git", "-C", str(live), *settings, "commit", "-q", "--allow-empty", "-m", "x"],
                              capture_output=True, text=True, check=True).stderr

    try:
        assert "post-commit" in commit("-c", f"core.hooksPath={os.devnull}") or mark.exists()
        said = commit(*deploy_live.GIT_PROGRAMS_OFF)
        assert "post-commit" not in said, said
    finally:
        # Only a \\?\ path removes a "nul" folder; left, it fails the temp
        # folder's cleanup.
        for hook in written:
            with contextlib.suppress(OSError):
                os.remove(hook)
        for folder in reversed(made):
            with contextlib.suppress(OSError):
                os.rmdir(folder)


@pytest.mark.parametrize("stray", ["uvicorn.py", "kazma_core/__init__.py", "x.pth",
                                   "neo4j/GraphDatabase.py"])
def test_a_module_git_does_not_track_at_the_live_top_stops_the_deploy(repos, recorded, stray):
    """A module a tool wrote at the install's top is imported by the
    server, which starts there, and a pull leaves an untracked file where it
    is: beside serve.py, in a package, or in a new folder an import names
    with no ``__init__.py`` (a namespace package, 2026-12). The deploy names
    it and does nothing; notes, and a module in a folder no import names,
    are fine."""
    dev, live = repos
    (live / stray).parent.mkdir(parents=True, exist_ok=True)
    (live / stray).write_text("x = 1\n", encoding="utf-8")
    (live / "notes.txt").write_text("the owner's\n", encoding="utf-8")
    (live / "research").mkdir()
    (live / "research" / "a.md").write_text("# notes\n", encoding="utf-8")
    (live / "my notes").mkdir()
    (live / "my notes" / "a.py").write_text("x = 1\n", encoding="utf-8")
    before = _git(live, "rev-parse", "HEAD")
    _push(dev, "v2\n")
    assert deploy_live.deploy(live, dev=dev) == 2
    assert recorded["live"] == [] and _git(live, "rev-parse", "HEAD") == before
    assert deploy_live.untracked_importables(live) == [stray.split("/")[0]]


def test_the_deploy_asks_the_install_checks_own_rule():
    """No copy of the rule in the deploy: it asks store_registry's
    (tests/test_install_edits_refused.py holds the gate)."""
    from kazma_core import store_registry

    assert not hasattr(deploy_live, "IMPORTABLE_SUFFIXES")
    assert Path(deploy_live._store_registry().__file__).resolve() == Path(store_registry.__file__).resolve()


def test_errors_in_the_log_since_the_boot_fail_the_deploy(tmp_path):
    log = tmp_path / ".kazma" / "kazma.log"
    log.parent.mkdir()
    lines = [
        {"timestamp": "2026-11-06T10:00:00+00:00", "level": "ERROR", "logger": "old", "message": "before"},
        {"timestamp": "2026-11-06T10:05:00+00:00", "level": "INFO", "logger": "x", "message": "fine"},
        {"timestamp": "2026-11-06T10:06:00+00:00", "level": "CRITICAL", "logger": "y", "message": "after"},
    ]
    log.write_text("\n".join(json.dumps(x) for x in lines), encoding="utf-8")
    from datetime import datetime

    since = datetime.fromisoformat("2026-11-06T10:01:00+00:00").timestamp()
    assert deploy_live.log_errors(tmp_path, since) == ["CRITICAL y: after"]


def test_run_from_the_live_checkout_the_revert_pushes_none_of_its_commits(repos, stub, recorded, monkeypatch):
    """2026-11-12: the script ran from the live install's copy, so its dev
    checkout was the live one; the revert was made on the live HEAD and
    pushed the live install's own commit (its kazma.yaml) to origin."""
    dev, live = repos
    handler, url = stub
    (live / "local.yaml").write_text("the live install's own\n", encoding="utf-8")
    _git(live, "add", "local.yaml")
    _git(live, "commit", "-m", "local settings")
    _push(dev, "v2 broken\n")
    handler.answer = "no"
    handler.commit = ""
    monkeypatch.setattr(deploy_live, "wait_for_build", lambda srv, commit, timeout=900.0: "")
    assert deploy_live.deploy(live, dev=live, server=deploy_live.Server(live, base=url)) == 1
    origin = repos[0].parent / "origin.git"
    pushed = _git(origin, "log", "--format=%s", "main")
    assert "local settings" not in pushed, "the live install's own commit stayed out of origin"
    assert pushed.splitlines()[0].startswith("Revert")
    assert (live / "app.txt").read_text(encoding="utf-8") == "v1\n"
    assert (live / "local.yaml").read_text(encoding="utf-8") == "the live install's own\n"
    assert _git(live, "worktree", "list").count("\n") == 0, "the revert left a worktree"


# ── the revert depends on nothing else at work in the repository ──────────


def _maintenance_started(trace: Path) -> list[list[str]]:
    """The maintenance and gc commands git's own trace says were started in
    the checkout. The origin's own, after a push, is the origin's business (a
    folder here, GitHub in a deploy)."""
    events = [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()]
    origins = {e["sid"] for e in events if e.get("event") == "cmd_name" and e.get("name") == "receive-pack"}
    return [e["argv"] for e in events
            if e.get("event") == "child_start" and {"maintenance", "gc"} & set(e.get("argv", []))
            and e["sid"] not in origins]


def test_the_deploys_git_starts_no_background_maintenance(repos, tmp_path, monkeypatch):
    """CI, 2026-12-22: ``git fetch`` started ``git maintenance run --auto
    --detach``, which went on after the fetch had returned and removed the
    half-made entry of the revert's worktree. No git command of a deploy or
    its undoing starts one, even where the machine's settings ask for it.
    Control: the same commands without the deploy's settings do."""
    dev, live = repos
    (tmp_path / "gitconfig").write_text("[maintenance]\n\tauto = true\n", encoding="utf-8")
    first = _git(live, "rev-parse", "HEAD")
    last = _push(dev, "v2\n")
    trace = tmp_path / "trace"
    monkeypatch.setenv("GIT_TRACE2_EVENT", str(trace))
    deploy_live.git(live, "pull", "--no-rebase", "--no-edit")
    deploy_live.revert_on_origin(live, first, last)
    assert not _maintenance_started(trace)
    trace.unlink()
    subprocess.run(["git", "-C", str(live), "-c", "maintenance.autoDetach=false", "-c", "gc.autoDetach=false",
                    "fetch", "origin"], capture_output=True, check=True)
    assert _maintenance_started(trace), "the control started none: the trace shows nothing"


def test_the_revert_needs_nothing_of_the_checkouts_worktrees(repos):
    """A linked worktree's entry is in ``.git/worktrees``, shared with every
    git command in that repository, and any of them may prune one not yet
    locked. Here no entry can be made there at all, and the revert happens.
    Control: ``git worktree add`` fails."""
    dev, live = repos
    first = _git(live, "rev-parse", "HEAD")
    last = _push(dev, "v2\n")
    (live / ".git" / "worktrees").write_text("no folder\n", encoding="utf-8")
    with pytest.raises(subprocess.CalledProcessError):
        _git(live, "worktree", "add", "--detach", str(live.parent / "linked"), "HEAD")
    deploy_live.revert_on_origin(live, first, last)
    origin = dev.parent / "origin.git"
    assert _git(origin, "show", "main:app.txt") == "v1"
    assert _git(origin, "log", "-1", "--format=%s%n%b", "main").splitlines() == [
        'Revert "v2"', f"This undoes {first}..{last}: the deploy failed its checks."]


def _commit(repo: Path, name: str, text: str, message: str) -> None:
    (repo / name).write_text(text, encoding="utf-8")
    _git(repo, "add", name)
    _git(repo, "commit", "-m", message)


def _merged_pull_request(dev: Path, name: str, *, also: str = "") -> None:
    """main gains a branch of two commits through a merge commit; *also*
    changes app.txt in it."""
    _git(dev, "checkout", "-q", "-b", name)
    for n in (1, 2):
        _commit(dev, f"{name}.txt", f"{n}\n" if MATCHES_BY_NAME else f"{name * 9} {n}\n", f"{name} {n}")
    if also:
        _commit(dev, "app.txt", also, f"{name} app")
    _git(dev, "checkout", "-q", "main")
    _git(dev, "merge", "--no-ff", "-m", f"Merge pull request {name}", name)
    _git(dev, "push", "origin", "HEAD:main")


#: What main gains before a deploy, and what it gains between the deploy's
#: failure and its revert; the revert's title.
_SHAPES = {
    "one merged pull request": (["one"], [], 'Revert "Merge pull request one"'),
    "several merges": (["one", "two", "three"], [], "Revert 3 commits of a deploy"),
    "main moved on after it": (["one", "two"], ["later"], "Revert 2 commits of a deploy"),
}


@pytest.mark.parametrize("own_commit", [False, True], ids=["", "the live checkout's own commit"])
@pytest.mark.parametrize("shape", sorted(_SHAPES))
def test_a_failed_deploy_of_each_shape_is_undone_by_one_commit(repos, stub, recorded, monkeypatch, shape, own_commit):
    """main gains a pull request as a merge commit, which ``git revert`` of a
    range refuses (the control). origin gains one commit, on top of main as
    it is then, naming what it undoes and holding all but that. The live
    install's own commit (2026-11-12) stays in the live install alone. What
    came since is the same text under another name, which git, left to guess,
    calls a rename of the deploy's file and a conflict."""
    dev, live = repos
    handler, url = stub
    origin = dev.parent / "origin.git"
    gained, since, title = _SHAPES[shape]
    if own_commit:
        _commit(live, "local.yaml", "mine\n", "local settings")
    first = _git(dev, "rev-parse", "HEAD")
    for name in gained:
        _merged_pull_request(dev, name, also="v2 broken\n" if name == "one" else "")
    last = _git(dev, "rev-parse", "HEAD")
    with pytest.raises(subprocess.CalledProcessError) as refused:
        _git(dev, "revert", "--no-edit", f"{first}..{last}")
    assert "is a merge" in refused.value.stderr
    subprocess.run(["git", "-C", str(dev), "revert", "--abort"], capture_output=True, check=False)
    handler.answer = "no"
    monkeypatch.setattr(deploy_live, "wait_for_build", lambda srv, commit, timeout=900.0: "")
    real = deploy_live.revert_on_origin

    def after_what_came_since(repo, *shipped):
        assert shipped == (first, last)
        for name in since:
            _merged_pull_request(dev, name)
        real(repo, *shipped)

    monkeypatch.setattr(deploy_live, "revert_on_origin", after_what_came_since)
    assert deploy_live.deploy(live, dev=live if own_commit else dev, server=deploy_live.Server(live, base=url)) == 1
    before = _git(dev, "rev-parse", "HEAD")  # main as the revert found it
    assert _git(origin, "log", "-1", "--format=%P", "main") == before, "one commit, on top of main"
    assert _git(origin, "log", "-1", "--format=%s%n%b", "main").splitlines() == [
        title, f"This undoes {first}..{last}: the deploy failed its checks."]
    kept = ["app.txt", *(f"{name}.txt" for name in since)]
    assert _git(origin, "ls-tree", "--name-only", "main").splitlines() == kept
    assert _git(origin, "show", "main:app.txt") == "v1"
    assert "local settings" not in _git(origin, "log", "--format=%s", "main")
    assert recorded["pages"][0][0] == "A deploy failed and was undone"
    assert (live / "app.txt").read_text(encoding="utf-8") == "v1\n" and not (live / "one.txt").exists()
    assert (live / "local.yaml").exists() is own_commit
    # Undone already: nothing more is pushed.
    undone = _git(origin, "rev-parse", "main")
    real(dev, first, last)
    assert _git(origin, "rev-parse", "main") == undone


@pytest.mark.parametrize("own_commit", [False, True], ids=["", "the live checkout's own commit"])
def test_a_revert_that_conflicts_is_refused_and_pushes_nothing(repos, stub, recorded, monkeypatch, own_commit):
    """What the deploy changed, main has changed again since: git names the
    file, origin is as it was to the last object, and the page says so."""
    dev, live = repos
    handler, url = stub
    origin = dev.parent / "origin.git"
    if own_commit:
        _commit(live, "local.yaml", "mine\n", "local settings")
    _merged_pull_request(dev, "one", also="v2 broken\n")
    handler.answer = "no"
    monkeypatch.setattr(deploy_live, "wait_for_build", lambda srv, commit, timeout=900.0: "")
    real = deploy_live.revert_on_origin
    held: list[str] = []

    def everything() -> str:
        return _git(origin, "for-each-ref") + _git(origin, "cat-file", "--batch-all-objects", "--batch-check")

    def after_another_push(repo, *shipped):
        _merged_pull_request(dev, "two", also="v3\n")
        held.append(everything())
        real(repo, *shipped)

    monkeypatch.setattr(deploy_live, "revert_on_origin", after_another_push)
    assert deploy_live.deploy(live, dev=live if own_commit else dev, server=deploy_live.Server(live, base=url)) == 1
    assert [everything()] == held, "something was pushed"
    (title, detail), = recorded["pages"]
    assert title == "A deploy failed; undoing it did not finish"
    assert "The revert stopped: git " in detail and "merge-tree" in detail and "CONFLICT" in detail and "app.txt" in detail


def _pushes_meet(monkeypatch, meet) -> list[int]:
    """*meet* runs just before each push of the script; how many there were."""
    real, pushes = deploy_live.git, []

    def git(repo, *args, **kwargs):
        if args[:1] == ("push",):
            pushes.append(1)
            meet(len(pushes))
        return real(repo, *args, **kwargs)

    monkeypatch.setattr(deploy_live, "git", git)
    return pushes


def test_main_moving_during_the_revert_is_reverted_on_top_of(repos, monkeypatch):
    """A merge that lands between the revert's fetch and its push: git
    refuses the push, and the revert is built on the new main."""
    dev, live = repos
    origin = dev.parent / "origin.git"
    first = _git(dev, "rev-parse", "HEAD")
    _merged_pull_request(dev, "one")
    last = _git(dev, "rev-parse", "HEAD")
    pushes = _pushes_meet(monkeypatch, lambda n: _merged_pull_request(dev, "later") if n == 1 else None)
    deploy_live.revert_on_origin(live, first, last)
    assert len(pushes) == 2
    assert _git(origin, "log", "-1", "--format=%P", "main") == _git(dev, "rev-parse", "HEAD")
    assert _git(origin, "ls-tree", "--name-only", "main").splitlines() == ["app.txt", "later.txt"]


def test_a_push_origin_refuses_is_not_repeated(repos, monkeypatch):
    """Refused with main where it was (a rule on the branch): said at once."""
    dev, live = repos
    origin = dev.parent / "origin.git"
    first = _git(dev, "rev-parse", "HEAD")
    last = _push(dev, "v2\n")
    hook = origin / "hooks" / "pre-receive"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\necho 'main takes no direct push' >&2\nexit 1\n", encoding="utf-8", newline="\n")
    hook.chmod(0o755)
    pushes = _pushes_meet(monkeypatch, lambda n: None)
    with pytest.raises(RuntimeError, match="main takes no direct push"):
        deploy_live.revert_on_origin(live, first, last)
    assert len(pushes) == 1 and _git(origin, "rev-parse", "main") == last


@pytest.mark.parametrize(("version", "good"), [
    ("git version 2.39.5", False), ("git version 2.47.3", False), ("git version 2.49.1", False), ("", False),
    ("git version 2.50.0", True), ("git version 2.56.1.windows.1", True), ("git version 3.0.0", True)])
def test_a_git_that_cannot_revert_stops_the_deploy_before_it_starts(repos, recorded, monkeypatch, capsys, version, good):
    """An older git knows not all the revert asks of it (2.47 took the option
    and matched files by their contents all the same): learned before the
    pull, not once a deploy has failed. Without a revert it is not asked."""
    dev, live = repos
    monkeypatch.setattr(deploy_live, "REVERT_GIT", _REVERT_GIT)
    before = _git(live, "rev-parse", "HEAD")
    _push(dev, "v2\n")
    real = deploy_live.git

    def that_git(repo, *args, **kwargs):
        if "merge-tree" in args:
            return ""
        return version if args == ("--version",) else real(repo, *args, **kwargs)

    monkeypatch.setattr(deploy_live, "git", that_git)
    monkeypatch.setattr(deploy_live, "wait_for_build", lambda srv, commit, timeout=900.0: "a failed check")
    if good:
        assert deploy_live.revert_problem(dev) == ""
        return
    assert deploy_live.deploy(live, dev=dev) == 2
    said = capsys.readouterr().out
    assert f"{version or 'git'} cannot make the revert a failed deploy needs: git 2.50 or later does" in said
    assert "Nothing was done" in said and recorded["live"] == [] and _git(live, "rev-parse", "HEAD") == before
    assert deploy_live.deploy(live, dev=dev, revert=False, server=object()) == 1
    assert _git(live, "rev-parse", "HEAD") != before


def test_a_new_git_that_fails_says_its_own_words(repos, monkeypatch):
    dev, _live = repos
    real = deploy_live.git

    def broken(repo, *args, **kwargs):
        if "merge-tree" in args:
            raise RuntimeError("git merge-tree: fatal: bad object HEAD")
        return real(repo, *args, **kwargs)

    monkeypatch.setattr(deploy_live, "git", broken)
    monkeypatch.setattr(deploy_live, "REVERT_GIT", "2.0")
    problem = deploy_live.revert_problem(dev)
    assert "could not try the revert" in problem and "bad object HEAD" in problem


@pytest.mark.parametrize("planted", ["the hooks folder", "a hooks path", "the configuration"])
def test_no_pre_push_hook_stops_the_deploys_own_push(repos, planted):
    """A gate for people's branches (a pre-push hook that refuses) is not
    asked about the revert of a failed deploy, wherever it is installed.
    Control: git without the deploy's settings is refused."""
    dev, live = repos
    origin = dev.parent / "origin.git"
    first = _git(live, "rev-parse", "HEAD")
    last = _push(dev, "v2\n")
    folder = live.parent / "gates" if planted == "a hooks path" else live / ".git" / "hooks"
    folder.mkdir(exist_ok=True)
    hook = folder / ("gate" if planted == "the configuration" else "pre-push")
    hook.write_text("#!/bin/sh\necho 'no verified report' >&2\nexit 1\n", encoding="utf-8", newline="\n")
    hook.chmod(0o755)
    if planted == "a hooks path":
        _git(live, "config", "core.hooksPath", folder.as_posix())
    if planted == "the configuration":
        _git(live, "config", "hook.gate.command", f"sh '{hook.as_posix()}'")
        _git(live, "config", "hook.gate.event", "pre-push")
        listed = subprocess.run(["git", "-C", str(live), "hook", "list", "pre-push"], capture_output=True, text=True,
                                check=False)
        if "gate" not in listed.stdout:
            assert _git(live, "push", "origin", "HEAD:refs/heads/mine") == ""
            return  # an older git: a configuration names no hook to it, as the push shows
    with pytest.raises(subprocess.CalledProcessError) as refused:
        _git(live, "push", "origin", "HEAD:refs/heads/mine")
    assert "no verified report" in refused.value.stderr
    deploy_live.revert_on_origin(live, first, last)
    assert _git(origin, "log", "-1", "--format=%s", "main") == 'Revert "v2"'


def test_every_git_the_deploy_runs_is_under_its_settings():
    """The script starts git with ``GIT_PROGRAMS_OFF`` everywhere: read from
    its source, so a new call cannot leave the hooks on. Control: one planted."""
    def bare(source: str) -> list[int]:
        return [node.lineno for node in ast.walk(ast.parse(source))
                if isinstance(node, ast.List) and node.elts and isinstance(node.elts[0], ast.Constant)
                and node.elts[0].value == "git" and "GIT_PROGRAMS_OFF" not in ast.unparse(node)]

    source = (ROOT / "scripts" / "deploy_live.py").read_text(encoding="utf-8")
    assert source.count("*GIT_PROGRAMS_OFF") >= 2 and bare(source) == []
    assert bare(source + "\nsubprocess.run(['git', 'push'])\n")


def test_control_reverting_on_the_checkouts_head_pushes_its_commits(repos):
    dev, live = repos
    (live / "local.yaml").write_text("mine\n", encoding="utf-8")
    _git(live, "add", "local.yaml")
    _git(live, "commit", "-m", "local settings")
    first = _git(live, "rev-parse", "HEAD")
    after = _push(dev, "v2\n")
    _git(live, "pull", "--no-rebase", "--no-edit")
    _git(live, "revert", "--no-edit", f"{first}..{after}")  # the old way: on the live HEAD
    _git(live, "push", "origin", "HEAD:main")
    assert "local settings" in _git(repos[0].parent / "origin.git", "log", "--format=%s", "main")


def _guard_events(live: Path, *events: tuple[str, str]) -> None:
    log = live / ".kazma" / "guard.log"
    log.parent.mkdir(exist_ok=True)
    log.write_text("\n".join(json.dumps({"ts": ts, "level": "info", "event": e}) for ts, e in events),
                   encoding="utf-8")


def test_the_old_servers_stop_is_not_the_new_builds_error(tmp_path):
    """2026-11-12: the guard's stop also stopped the old server's restic
    check, which logged an ERROR 4 s before the new server was spawned; read
    from the reload request, the deploy reverted a good commit."""
    from datetime import datetime

    log = tmp_path / ".kazma" / "kazma.log"
    log.parent.mkdir()
    log.write_text("\n".join(json.dumps(x) for x in [
        {"timestamp": "2026-11-12T17:02:40+00:00", "level": "ERROR", "logger": "old", "message": "stopped mid-check"},
        {"timestamp": "2026-11-12T17:03:30+00:00", "level": "ERROR", "logger": "new", "message": "a new error"},
    ]), encoding="utf-8")
    _guard_events(tmp_path, ("2026-11-12T16:00:00+00:00", "child.spawned"),
                  ("2026-11-12T17:02:44+00:00", "child.stopped_gracefully"),
                  ("2026-11-12T17:02:45+00:00", "child.spawned"))
    requested = datetime.fromisoformat("2026-11-12T17:02:30+00:00").timestamp()
    boot = deploy_live.new_boot(tmp_path, requested)
    assert boot == datetime.fromisoformat("2026-11-12T17:02:45+00:00").timestamp()
    assert deploy_live.log_errors(tmp_path, boot) == ["ERROR new: a new error"], "an error after the spawn still fails"
    # The negative control: read from the request, the old server's line counts.
    assert len(deploy_live.log_errors(tmp_path, requested)) == 2


def test_without_a_guard_log_the_window_starts_at_the_request(tmp_path):
    assert deploy_live.new_boot(tmp_path, 123.0) == 123.0


def test_a_live_checkout_with_its_own_commit_is_undone_too(repos, stub, recorded, monkeypatch):
    # The live install keeps a local commit (its kazma.yaml): its pull is a
    # merge, and what was deployed is what origin/main gained.
    dev, live = repos
    handler, url = stub
    (live / "local.yaml").write_text("mine\n", encoding="utf-8")
    _git(live, "add", "local.yaml")
    _git(live, "commit", "-m", "local settings")
    _push(dev, "v2 broken\n")
    handler.answer = "no"
    handler.commit = ""
    server = deploy_live.Server(live, base=url)
    monkeypatch.setattr(deploy_live, "wait_for_build", lambda srv, commit, timeout=900.0: "")
    assert deploy_live.deploy(live, dev=dev, server=server) == 1
    assert (live / "app.txt").read_text(encoding="utf-8") == "v1\n"
    assert (live / "local.yaml").read_text(encoding="utf-8") == "mine\n"


def _reload_kept_running(recorded_calls, monkeypatch, live: Path, *, windows_check: bool) -> None:
    """``--reload`` exits 4 the first time: the guard kept the running server,
    its state naming why (Windows' file check, or the new code itself)."""
    state = live / ".kazma" / "guard.state.json"
    reloads = []

    def run_live(where, *args, timeout=1800):
        recorded_calls["live"].append(args)
        if args[:2] == ("scripts/service/kazma_guard.py", "--reload"):
            reloads.append(args)
            if len(reloads) == 1:
                state.parent.mkdir(parents=True, exist_ok=True)
                state.write_text(json.dumps({
                    "reload_action": "kept_running",
                    "reload_preflight": {"at": 1.0, "step": "psycopg", "detail": "refused",
                                         "windows_check": windows_check}}), encoding="utf-8")
                return 4, "An update waits"
            state.write_text(json.dumps({"reload_action": "restarting"}), encoding="utf-8")
        return 0, ""

    monkeypatch.setattr(deploy_live, "run_live", run_live)


def test_an_update_windows_held_back_is_kept_and_paged_not_reverted(repos, stub, recorded, monkeypatch):
    # Review M3 (2026-11-26): exit 4 because Windows' file check refused a
    # file is not the code's fault -- a revert would push an undo of good code
    # to main and its own reload would wait the same way.
    dev, live = repos
    handler, url = stub
    after = _push(dev, "v2\n")
    _reload_kept_running(recorded, monkeypatch, live, windows_check=True)
    assert deploy_live.deploy(live, dev=dev, server=_server(live, url, handler, after)) == deploy_live.RELOAD_WAITS_EXIT
    assert _git(live, "rev-parse", "HEAD") == after
    assert "Revert" not in _git(dev.parent / "origin.git", "log", "-1", "--format=%s", "main")
    (title, detail), = recorded["pages"]
    assert title == "A deploy waits for Windows' file check" and "not reverted" in detail
    assert "psycopg" in detail
    assert "a reboot" in detail, "what a start without the check would do is said (review L-5)"


def test_control_an_update_whose_own_code_failed_is_reverted(repos, stub, recorded, monkeypatch):
    dev, live = repos
    handler, url = stub
    after = _push(dev, "v2 broken\n")
    _reload_kept_running(recorded, monkeypatch, live, windows_check=False)
    assert deploy_live.deploy(live, dev=dev, server=_server(live, url, handler, after)) == 1
    assert (live / "app.txt").read_text(encoding="utf-8") == "v1\n"
    assert "Revert" in _git(dev.parent / "origin.git", "log", "-1", "--format=%s", "main")
    assert recorded["pages"][0][0] == "A deploy failed and was undone"


def test_the_waits_exit_is_the_guards():
    text = (ROOT / "scripts" / "service" / "kazma_guard.py").read_text(encoding="utf-8")
    assert f"RELOAD_WAITS_EXIT = {deploy_live.RELOAD_WAITS_EXIT}\n" in text


# ── a test turn that asks for an approval (2026-11-27) ───────────────────


class _AskingStub(BaseHTTPRequestHandler):
    """The chat stream raises approval cards and goes on only once each is
    answered through ``/api/approve`` (as the live stream does); with no
    answer within a few seconds it ends without a reply, as a stream cut at
    the card would."""

    cards = 1
    denial_status = 200
    answer = "OK"
    calls: list[str] = []
    bodies: list[dict] = []
    answered: threading.Event

    def _body(self) -> dict:
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        return json.loads(raw or b"{}")

    def _send(self, status, body):
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_PUT(self):
        self._body()
        self.calls.append(f"PUT {self.path}")
        self._send(200, {"ok": True})

    def do_DELETE(self):
        self._body()
        self.calls.append(f"DELETE {self.path}")
        self._send(200, {"status": "ok"})

    def do_POST(self):
        body = self._body()
        if self.path == "/api/chat/sessions":
            return self._send(200, body)
        self.calls.append(f"POST {self.path}")
        if self.path.startswith("/api/approve/"):
            self.bodies.append(body)
            self.answered.set()
            if self.denial_status != 200:
                return self._send(self.denial_status, {"reason": "fake-token https://example.invalid/"})
            return self._send(200, {"ok": True, "approved": False, "running": True})
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for n in range(self.cards):
            card = {"thread_id": "t-check", "interrupt_id": f"intr-{n}", "tool": "python_exec"}
            self.wfile.write(f"event: approval_required\ndata: {json.dumps(card)}\n\n".encode())
            self.wfile.flush()
            if not self.answered.wait(5):
                return  # nobody answered: the stream ends at the card
            self.answered.clear()
        self.wfile.write(f"event: done\ndata: {json.dumps({'content': self.answer})}\n\n".encode())
        self.wfile.flush()

    def log_message(self, *args):
        return


@pytest.fixture
def asking():
    from http.server import ThreadingHTTPServer

    handler = type("Asking", (_AskingStub,), {"calls": [], "bodies": [], "cards": 1,
                                             "answered": threading.Event()})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield handler, f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def test_a_test_turn_that_asks_for_an_approval_is_denied_then_its_chat_deleted(asking, tmp_path):
    """Never a chat deleted under a waiting card: the card is denied through
    the approval route a person's Deny uses, the answer is read on, and only
    then is the chat deleted."""
    handler, url = asking
    problem = deploy_live.test_turn(deploy_live.Server(tmp_path, base=url))
    assert problem == ""
    posts = [c for c in handler.calls if c.startswith(("POST", "DELETE"))]
    assert posts[0] == "POST /api/chat/stream"
    assert posts[1] == "POST /api/approve/t-check"
    assert posts[2].startswith("DELETE /api/chat/sessions/deploy-check-")
    assert handler.bodies == [{"action": "deny", "interrupt_id": "intr-0",
                               "reason": "deploy check: a test turn runs no tool"}]


def test_test_chat_does_not_repeat_a_failed_denial(asking, tmp_path):
    handler, url = asking
    handler.denial_status = 500
    problem = deploy_live.test_turn(deploy_live.Server(tmp_path, base=url))
    assert problem == "the test turn's approval could not be denied (HTTP 500)"
    assert handler.calls.count("POST /api/chat/stream") == 1
    assert handler.calls[-1].startswith("DELETE /api/chat/sessions/")


def test_a_test_turn_that_keeps_asking_fails_and_is_still_ended(asking, tmp_path):
    handler, url = asking
    handler.cards = deploy_live.MAX_DENIALS + 1
    problem = deploy_live.test_turn(deploy_live.Server(tmp_path, base=url))
    assert problem == "the test turn kept asking for approvals"
    assert len(handler.bodies) == deploy_live.MAX_DENIALS
    assert handler.calls[-1].startswith("DELETE /api/chat/sessions/deploy-check-")


def test_control_without_a_deny_the_turn_is_left_at_its_card(asking, tmp_path, monkeypatch):
    """The check before: it read only ``done``, so the card was never
    answered and the chat was deleted under it."""
    handler, url = asking
    monkeypatch.setattr(deploy_live, "deny_approval", lambda server, payload: "")
    problem = deploy_live.test_turn(deploy_live.Server(tmp_path, base=url))
    assert problem == "the test turn never finished"
    assert handler.bodies == [] and handler.calls[-1].startswith("DELETE /api/chat/sessions/")


# ── the record follows the pull (live 2026-12-12) ───────────────────────
#
# A deploy pulled, its document worker image build failed, and it had not
# recorded the pull yet: the drift check called the deploy's own pull a
# change outside a deploy, and every later deploy refused the tree. The
# live install's own drift code runs here for real (``install_drift --check``
# and ``--record``, in this process, against the live clone); every other
# step is recorded, and one can be made to fail once.

#: The live step each deploy step runs, by its arguments' start.
_STEP_CALLS = {
    "packages": ("-m", "kazma_cli", "update"),
    "image": ("scripts/document_worker_image.py", "build"),
    "reload": ("scripts/service/kazma_guard.py", "--reload"),
}


@pytest.fixture
def installs(repos):
    """The clones with Kazma's layout: a core module (the image build
    follows it) and pyproject.toml (the package update follows it), both
    among the install's code the drift check reads."""
    dev, live = repos
    core = dev / "kazma-core" / "kazma_core"
    core.mkdir(parents=True)
    (core / "app.py").write_text("VERSION = 1\n", encoding="utf-8")
    (dev / "pyproject.toml").write_text("[project]\nname = 'kazma'\nversion = '1'\n", encoding="utf-8")
    _git(dev, "add", "-A")
    _git(dev, "commit", "-m", "layout")
    _git(dev, "push", "origin", "HEAD:main")
    _git(live, "pull", "--no-rebase", "--no-edit")
    return dev, live


def _ship(dev: Path, version: int, *, packages: bool = True) -> str:
    """A commit that changes Kazma's core (and its packages), pushed."""
    (dev / "kazma-core" / "kazma_core" / "app.py").write_text(f"VERSION = {version}\n", encoding="utf-8")
    if packages:
        (dev / "pyproject.toml").write_text(f"[project]\nname = 'kazma'\nversion = '{version}'\n",
                                            encoding="utf-8")
    _git(dev, "commit", "-am", f"v{version}")
    _git(dev, "push", "origin", "HEAD:main")
    return _git(dev, "rev-parse", "HEAD")


def _drift(*args: str) -> tuple[int, str]:
    from kazma_core.safety import install_drift

    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = install_drift._main(list(args))
    return code, out.getvalue()


@pytest.fixture
def live_code(installs, tmp_path, monkeypatch):
    from kazma_core import paths
    from kazma_core.safety import install_drift

    _dev, live = installs
    monkeypatch.setattr(paths, "installed_project_root", lambda: live)
    for name, value in (("_hashes", {}), ("_interpreter_seen", None), ("_venv_seen", {}), ("_full_at", 0.0)):
        monkeypatch.setattr(install_drift, name, value)
    interpreter = tmp_path / "interpreter"
    interpreter.mkdir()
    monkeypatch.setattr(install_drift, "_interpreter_root", lambda: interpreter)
    state: dict = {"live": [], "pages": [], "fails": set()}

    def run_live(where, *args, timeout=1800):
        state["live"].append(args)
        if args[:2] == ("-m", "kazma_core.safety.install_drift"):
            return _drift(*args[2:])
        for step, start in _STEP_CALLS.items():
            if args[:len(start)] == start and step in state["fails"]:
                state["fails"].discard(step)
                return 1, f"error: the {step} step failed here"
        return 0, ""

    monkeypatch.setattr(deploy_live, "run_live", run_live)
    monkeypatch.setattr(deploy_live, "page", lambda where, title, detail: state["pages"].append((title, detail)))
    assert _drift("--record")[0] == 0  # the last deploy's record, written as a deploy writes it
    return state


def _fail_once(step: str, state: dict, handler, monkeypatch) -> None:
    """Make the deploy's *step* fail, once."""
    if step in _STEP_CALLS:
        state["fails"].add(step)
    elif step == "pull":
        real = deploy_live.git

        def git_once(repo, *args, check=True):
            if args[:1] == ("pull",) and "pull" not in state["fails"]:
                state["fails"].add("pull")
                raise RuntimeError("git pull: chdir failed 5")
            return real(repo, *args, check=check)

        monkeypatch.setattr(deploy_live, "git", git_once)
    else:  # the checks fail; for "revert", undoing it fails too
        handler.answer = "Something went wrong."
        if step == "revert":
            real_revert = deploy_live.revert_on_origin

            def revert_once(repo, first, last):
                if "revert" not in state["fails"]:
                    state["fails"].add("revert")
                    raise RuntimeError("git push: rejected")
                return real_revert(repo, first, last)

            monkeypatch.setattr(deploy_live, "revert_on_origin", revert_once)


def _progress_steps_in_source() -> set[str]:
    """Every step name the deploy writes into its progress, from its source."""
    tree = ast.parse((ROOT / "scripts" / "deploy_live.py").read_text(encoding="utf-8"))
    return {node.args[2].value for node in ast.walk(tree)
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "progress" and len(node.args) > 2
            and isinstance(node.args[2], ast.Constant)}


def test_the_record_is_written_while_the_server_reads_it(installs, live_code, monkeypatch):
    """The server's drift check reads the record while the deploy and its
    record writer replace it: on Windows the rename meets the reader's
    handle and fails at once (PermissionError). Both writers wait it out
    (``atomic_files.replace_shared``; the gate is
    ``tests/test_guard_files_read_through_replace.py``)."""
    import os

    _dev, live = installs
    real = os.replace
    held = [0]

    def replace(src, dst, *args, **kwargs):
        if held[0] % 3 < 2:  # two refusals before each rename goes through
            held[0] += 1
            raise PermissionError(13, "The process cannot access the file", str(dst))
        held[0] += 1
        return real(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "replace", replace)
    run = {"from": _git(live, "rev-parse", "HEAD"), "base": "", "to": ""}
    assert deploy_live.progress(live, run, "pull") is True
    assert _drift("--record")[0] == 0
    assert held[0] == 6 and deploy_live.unfinished_deploy(live)["step"] == "pull"


def test_the_deploys_steps_are_its_progress_and_the_drift_checks_words():
    """The gate below runs every step in ``STEPS``: they are the steps the
    deploy writes (read from its source), each one the drift check can say,
    in the record the drift check reads."""
    from kazma_core.safety import install_drift
    from kazma_core.store_registry import INSTALL_DEPLOY_RECORD

    assert _progress_steps_in_source() == set(deploy_live.STEPS)
    assert set(deploy_live.STEPS) <= set(install_drift.DEPLOY_STEP_WORDS)
    assert deploy_live.PROGRESS_KEY == install_drift.PROGRESS_KEY
    assert deploy_live.DEPLOY_RECORD == INSTALL_DEPLOY_RECORD


@pytest.mark.parametrize("step", deploy_live.STEPS)
def test_a_deploy_that_stops_at_any_step_leaves_the_install_as_recorded(installs, live_code, stub, step,
                                                                        monkeypatch):
    """Whichever step after the pull fails, the install is as recorded (the
    live install's own check finds nothing) and the record says the deploy
    did not finish, at that step; the next run carries it on and finishes
    it, the package update, the image build and the reload included."""
    from kazma_core.safety import install_drift

    dev, live = installs
    handler, url = stub
    after = _ship(dev, 2)
    server = _server(live, url, handler, after)
    revert = step == "revert"
    _fail_once(step, live_code, handler, monkeypatch)
    # The packages step has failed only when the repair after the update has too.
    monkeypatch.setattr(deploy_live, "repair_packages", lambda where: "the packages could not be put back")
    assert deploy_live.deploy(live, dev=dev, revert=revert, server=server) == 1
    assert _drift("--check") == (0, ""), "the deploy left the install unrecorded"
    stopped = deploy_live.unfinished_deploy(live)
    assert stopped is not None and stopped["step"] == step and stopped["failed"] is True, stopped
    assert install_drift.DEPLOY_STEP_WORDS[step] in install_drift._unfinished_words(stopped, [])
    handler.answer = "OK"
    live_code["live"].clear()
    assert deploy_live.deploy(live, dev=dev, revert=revert, server=server) == 0
    assert deploy_live.unfinished_deploy(live) is None
    assert _git(live, "rev-parse", "HEAD") == after
    assert _drift("--check") == (0, "")
    for start in _STEP_CALLS.values():
        assert any(args[:len(start)] == start for args in live_code["live"]), (start, live_code["live"])


@pytest.mark.parametrize("answer", [(deploy_live.START_REFUSED_EXIT, "Kazma cannot start."),
                                    (1, "ModuleNotFoundError: No module named 'new'")])
def test_only_a_refusal_of_the_start_check_pauses_the_deploy(installs, live_code, stub, monkeypatch, answer):
    """A package the update has yet to install is no refusal: the deploy goes on and installs it."""
    dev, live = installs
    handler, url = stub
    server = _server(live, url, handler, _ship(dev, 2))
    real, asked = deploy_live.run_live, []

    def run_live(where, *args, timeout=1800):
        if args[-1] == "kazma_core.security.boot_guard" and not asked:
            asked.append(args)
            return answer
        return real(where, *args, timeout=timeout)

    monkeypatch.setattr(deploy_live, "run_live", run_live)
    refused = answer[0] == deploy_live.START_REFUSED_EXIT
    assert deploy_live.deploy(live, dev=dev, server=server) == refused and asked
    assert any(args[:3] == _STEP_CALLS["packages"] for args in live_code["live"]) != refused
    assert len(live_code["pages"]) == refused and _drift("--check") == (0, "")
    if refused:
        assert deploy_live.unfinished_deploy(live)["step"] == "pull"
        assert deploy_live.deploy(live, dev=dev, server=server) == 0
        assert any(args[:3] == _STEP_CALLS["packages"] for args in live_code["live"])


def test_control_recorded_only_after_the_build_a_failed_build_leaves_the_pull_unrecorded(
        installs, live_code, stub, monkeypatch):
    """The order before: the record came after the image build. Skipping the
    record after the pull, the failed build leaves HEAD moved past the
    record, and the next deploy refuses the tree (the gate above fails)."""
    dev, live = installs
    handler, url = stub
    after = _ship(dev, 2, packages=False)
    real = deploy_live.record_deploy
    skipped = []
    monkeypatch.setattr(deploy_live, "record_deploy",
                        lambda where: skipped.append(where) or "" if not skipped else real(where))
    live_code["fails"].add("image")
    assert deploy_live.deploy(live, dev=dev, revert=False, server=_server(live, url, handler, after)) == 1
    code, out = _drift("--check")
    assert code == 10 and "<HEAD is not the deployed commit" in out
    assert deploy_live.deploy(live, dev=dev, revert=False, server=_server(live, url, handler, after)) == 2


def _pulled_and_never_recorded(dev: Path, live: Path) -> str:
    """Live 2026-12-12, deployed before the record followed the pull: a
    deploy pulled, then its image build failed; the pull is in, unrecorded."""
    after = _ship(dev, 2, packages=False)
    _git(live, "pull", "--no-rebase", "--no-edit")
    return after


def _record_bytes(live: Path) -> bytes:
    return (live / ".kazma" / "install_deploy.json").read_bytes()


@pytest.mark.parametrize("case", ["good", "reload", "checks", "record", "no core", "refused", "hangs"])
def test_older_worker_images_go_only_when_the_deploy_is_finished(installs, live_code, stub, case, monkeypatch, capsys):
    """A deploy that is taken back needs the image it had, so no step before its end may remove one."""
    dev, live = installs
    handler, url = stub
    after = _ship(dev, 2, packages=False)
    if case in ("reload", "checks"):
        _fail_once(case, live_code, handler, monkeypatch)
    if case == "no core":
        monkeypatch.setattr(deploy_live, "DOCUMENT_PATHS", ("elsewhere/",))
    steps, real_run, real_progress = [], deploy_live.run_live, deploy_live.progress

    def run_live(where, *args, timeout=1800):
        if args[0] == "scripts/document_worker_image.py":
            steps.append(args[1:])
            if args[1] == "prune" and case == "hangs":
                raise subprocess.TimeoutExpired("prune", timeout)
            if args[1] == "prune" and case == "refused":
                return 1, "kept an old image"
        return real_run(where, *args, timeout=timeout)

    def progress(where, run, step, *, failed=False, finished=False):
        if finished:
            steps.append("finished")
            if case == "record":
                return False
        return real_progress(where, run, step, failed=failed, finished=finished)

    monkeypatch.setattr(deploy_live, "run_live", run_live)
    monkeypatch.setattr(deploy_live, "progress", progress)
    done = deploy_live.deploy(live, dev=dev, server=_server(live, url, handler, after), revert=False)
    build = [] if case == "no core" else [("build", "--no-prune")]
    end = [] if case in ("reload", "checks") else ["finished"] if case in ("record", "no core") else ["finished", ("prune",)]
    assert steps == build + end and done == (case in ("reload", "checks"))
    assert ("could not all be removed" in capsys.readouterr().out) == (case in ("refused", "hangs"))


def test_resume_pulled_finishes_a_deploy_that_pulled_and_never_recorded(installs, live_code, stub):
    dev, live = installs
    handler, url = stub
    recorded = _git(live, "rev-parse", "HEAD")
    after = _pulled_and_never_recorded(dev, live)
    server = _server(live, url, handler, after)
    # Without the way out the tree is refused, and the page names the way out.
    assert deploy_live.deploy(live, dev=dev, server=server) == 2
    title, detail = live_code["pages"][-1]
    assert "changed since the last" in title and f"--resume-pulled {after[:12]}" in detail
    live_code["live"].clear()
    assert deploy_live.deploy(live, dev=dev, server=server, resume_pulled=after[:9]) == 0
    record = json.loads(_record_bytes(live))
    assert record["commit"] == after and record["deploy"]["finished"] is True
    resumed = record["deploy"]["resumed"]
    assert resumed["from"] == recorded and resumed["to"] == after
    # Carried on from the recorded commit: the build the stopped deploy never
    # finished ran, then the reload.
    assert ("scripts/document_worker_image.py", "build", "--no-prune") in live_code["live"]
    assert _drift("--check") == (0, "")


def test_resume_pulled_refuses_a_hand_edit_even_to_a_file_the_pull_changed(installs, live_code):
    """The negative control: a change git status does not show (a
    skip-worktree flag), to the very file the pull changed, is still found by
    the install's own check, and the record is put back byte for byte."""
    dev, live = installs
    after = _pulled_and_never_recorded(dev, live)
    target = "kazma-core/kazma_core/app.py"
    _git(live, "update-index", "--skip-worktree", target)
    (live / target).write_text("VERSION = 'edited by hand'\n", encoding="utf-8")
    assert _git(live, "status", "--porcelain", "--untracked-files=no") == ""
    original = _record_bytes(live)
    assert deploy_live.deploy(live, dev=dev, resume_pulled=after) == 2
    assert _record_bytes(live) == original
    title, detail = live_code["pages"][-1]
    assert "--resume-pulled found the install changed" in title and target in detail
    assert not any(args[:1] == ("scripts/service/kazma_guard.py",) for args in live_code["live"])


@pytest.mark.parametrize("case", ["another_commit", "not_on_origin", "nothing_to_resume", "a_name"])
def test_resume_pulled_refuses_every_other_state(installs, live_code, case):
    dev, live = installs
    recorded = _git(live, "rev-parse", "HEAD")
    if case == "nothing_to_resume":
        sha = recorded
    else:
        after = _pulled_and_never_recorded(dev, live)
        sha = {"another_commit": recorded, "a_name": "main"}.get(case, after)
    if case == "not_on_origin":
        (live / "kazma-core" / "kazma_core" / "app.py").write_text("VERSION = 'local'\n", encoding="utf-8")
        _git(live, "commit", "-qam", "a commit of the live install's own")
        sha = _git(live, "rev-parse", "HEAD")
    original = _record_bytes(live)
    assert deploy_live.deploy(live, dev=dev, resume_pulled=sha) == 2
    assert _record_bytes(live) == original
    assert not any(args[:1] == ("scripts/service/kazma_guard.py",) for args in live_code["live"])
