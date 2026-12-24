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
_TESTED = prepush.tested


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


@pytest.fixture(scope="module")
def clones(tmp_path_factory) -> Path:
    """``one``: a clone whose ``feature`` is one commit past its ``origin/main``; ``two``: the same with a worktree
    beside it. Made once: some 130 tests need one, and a start of git took a busy PC a quarter of a second."""
    made = tmp_path_factory.mktemp("clones")
    root = made / "one"
    root.mkdir()
    repo, origin = _repo(root), root / "origin.git"
    git = _git_in(repo)
    git("init", "-q", "--bare", str(origin))
    (repo / ".gitignore").write_text("secret.env\n.pytest-tmp/\n__pycache__/\n")
    (repo / "scripts").mkdir()
    for name in ("prepush.py", "gate_scan.py", "wt_pytest.py"):
        (repo / "scripts" / name).write_bytes((REPO / "scripts" / name).read_bytes())
    git("add", "-A")
    git("commit", "-qm", "three")
    git("remote", "add", "origin", str(origin))
    git("push", "-q", "origin", "main")
    git("checkout", "-qb", "feature")
    (repo / "kept.py").write_text("x = 3\n")
    git("commit", "-qam", "feature")
    _clone(root, made / "two")
    _git_in(made / "two/repo")("worktree", "add", "-q", "--detach", str(made / "two/other"), "HEAD")
    return made


def _git_in(folder: Path) -> Callable[..., str]:
    def git(*args, cwd=folder):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@localhost", *args], cwd=cwd, check=True,
                              capture_output=True, text=True, encoding="utf-8", errors="replace").stdout.strip()
    return git


def _clone(made: Path, here: Path) -> None:
    """A copy of *made* with its own paths: git keeps those of a remote and of a worktree whole."""
    shutil.copytree(made, here, dirs_exist_ok=True)
    for file in ("repo/.git/config", "repo/.git/worktrees/other/gitdir", "other/.git"):
        if (here / file).is_file():
            text = (here / file).read_text(encoding="utf-8")
            for old, new in ((str(made), str(here)), (made.as_posix(), here.as_posix())):
                text = text.replace(old.replace("\\", "\\\\"), new.replace("\\", "\\\\")).replace(old, new)
            (here / file).unlink()  # git hides a worktree's .git on Windows, which refuses to write over a hidden file
            (here / file).write_text(text, encoding="utf-8", newline="\n")


@pytest.fixture
def pushed(request, clones, tmp_path, monkeypatch):
    """The clone, and a way to leave the report a handoff would."""
    repo = tmp_path / "repo"
    _clone(clones / ("two" if "two" in request.fixturenames else "one"), tmp_path)
    monkeypatch.setattr(prepush, "REPO", repo)
    monkeypatch.setattr(prepush, "LOG_DIR", repo / ".pytest-tmp" / "prepush")

    def report(folder=None, **change):
        body = {"candidate": prepush.candidate("origin/main"), "result": "ready for CI", "unaccounted": [],
                "parts": {name: {"ok": True} for name in prepush.DEFAULT_PARTS}, **change}
        folder = folder or prepush.LOG_DIR
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "report.json").write_text(json.dumps(body))
    return _git_in(repo), repo, report


def _pushing(*refs, remote="origin", address=None):
    """What git gives the hook for *refs*: (commit, remote ref) each."""
    return prepush.verify_push("origin/main", remote, [f"refs/heads/x {commit} {ref} {'0' * 40}\n" for commit, ref in refs], address)


A, B = "tests/e2e/test_a.py", "tests/e2e/test_b.py"
U, V = "tests/test_u.py", "tests/test_v.py"


@pytest.fixture
def two(pushed, tmp_path, monkeypatch):
    """The clone's checkout (A, with a passed handoff) and a worktree at the same commit (B)."""
    import ci_shards

    monkeypatch.setattr(ci_shards, "e2e_files", lambda: [A, B])
    monkeypatch.setattr(ci_shards, "unit_files", lambda: [U, V])
    git, repo, report = pushed
    other = tmp_path / "other"

    def stand(tree):
        monkeypatch.setattr(prepush, "REPO", tree)
        monkeypatch.setattr(prepush, "LOG_DIR", tree / ".pytest-tmp" / "prepush")
        prepush.LOG_DIR.mkdir(parents=True, exist_ok=True)

    def cleared(tree) -> bool:
        """The hook's answer from *tree*. That --verify-report gives the same has its own tests: asked here
        as well, a file of 256 tests started so many gits that a busy PC ended it at the runner's 900 s."""
        stand(tree)
        return _pushing((git("rev-parse", "HEAD", cwd=tree), "refs/heads/feature")) == 0

    report()
    return SimpleNamespace(git=git, a=repo, b=other, stand=stand, cleared=cleared, report=report)


def _run(name, scope, passed):
    """A part in the checkout stood in. None: still under way."""
    part = prepush.Part(name)
    prepush.start_check(part, scope)
    if passed is not None:
        prepush.finish_check(part, passed=passed)
    return part


#: Whose a planted mark is: a process nobody has.
_GONE = "2147483646-1.000"


def _killed(name, scope):
    """A part whose process ended on the way."""
    path = prepush.failure_file(_run(name, scope, None).mark)
    path.rename(path.with_name(prepush._OWNER.sub(f".{_GONE}.failed.json", path.name)))


def _locked(monkeypatch, path):
    """Another process holds *path*, as Windows lets it, and does not let go."""
    monkeypatch.setattr(prepush.time, "sleep", lambda seconds: None)
    for name in ("read_text", "unlink", "replace"):
        real = getattr(Path, name)

        def call(self, *args, _real=real, **kw):
            if self == path or path in args:
                raise PermissionError(13, "in use", str(self))
            return _real(self, *args, **kw)

        monkeypatch.setattr(Path, name, call)


def _prepush(monkeypatch, *flags: str, fails: tuple[str, ...] = (), near: tuple[str, ...] = (), idle: tuple[str, ...] = (),
             does: Callable[..., None] | None = None) -> int:
    """run_parts for *flags* on this checkout. Every part passes but those in *fails*, and those in *idle*, where
    nothing ran; *near* are the browser files near the change."""
    import fast_test

    monkeypatch.setattr(fast_test, "read_schedule", lambda: None)
    monkeypatch.setattr(prepush, "lower_priority", lambda: None)
    monkeypatch.setattr(prepush, "check_changelog", lambda source: None)
    monkeypatch.setattr(prepush, "MANDATORY", set())
    monkeypatch.setattr(prepush, "plan_files", lambda *args, **kw: {
        "changed": [], "near": [], "left": [], "gates": [], "here": ["tests/test_a.py"], "named": {}, "browser": [A, B], "browser near": list(near)})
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


def _passing_handoff(monkeypatch) -> int:
    """A handoff of the default parts, each part passing."""
    return _prepush(monkeypatch)


def _hook(git, tmp_path, monkeypatch, python: str, *, on_path=()):
    """Install a hook that names *python*, with no Python on PATH but *on_path*'s, and give a push."""
    import shutil

    monkeypatch.delenv("GIT_DIR", raising=False)
    prepush.hook_path().parent.mkdir(exist_ok=True)
    prepush.hook_path().write_text(prepush.hook_text(python), encoding="utf-8", newline="\n")
    prepush.hook_path().chmod(0o755)
    program, tools = shutil.which("git"), tmp_path / "tools"
    assert program
    for name in ("git", "sed", "grep"):
        # On Linux they are beside a python this test must not find.
        if found := shutil.which(name):
            _program(tools / name, f'exec "{Path(found).as_posix()}" "$@"')
    without = [folder for folder in os.environ["PATH"].split(os.pathsep) if folder and not any(
        (Path(folder) / name).exists() for name in ("python", "python3", "python.exe", "python3.exe"))]
    path = os.pathsep.join(map(str, [*on_path, *without, tools]))

    def push(*refs, cwd):
        done = subprocess.run([program, "push", "origin", *refs], cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              env={**os.environ, "PATH": path})
        return done.returncode, done.stdout + done.stderr

    return push


def _program(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8", newline="\n")
    path.chmod(0o755)
    return path


def _run_main(monkeypatch, tmp_path, *, cores: int | None = None, schedule: dict | None = None,
              held: list[int] | None = None, changed: tuple[str, ...] = ("kazma-ui/kazma_ui/a.py",),
              near: bool = False, all_browsers: bool = False, quick: bool = False,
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
    monkeypatch.setattr(prepush, "plan_files", lambda base, minutes, *, gates, quick: {
        "changed": list(changed), "near": ["tests/test_a.py"], "left": [], "gates": ["tests/test_b.py"], "named": {},
        "here": ["tests/test_a.py", *([] if quick else ["tests/test_b.py"])],
        "browser": ["tests/e2e/test_c.py", "tests/e2e/test_d.py"], "browser near": ["tests/e2e/test_d.py"]})
    # These invented paths model a small run. The real planner treats a missing module as a deletion.
    monkeypatch.setattr(prepush, "pr_plan", lambda changed, *, scan: {"unit": ["tests/test_a.py", "tests/test_b.py"]})
    monkeypatch.setattr(prepush, "untracked_files", list)
    if prepush.tested is _TESTED:  # not this checkout's: while it is edited, git reads every file of it for each part
        monkeypatch.setattr(prepush, "tested", lambda: {"commit": "c" * 40, "tree": "d" * 40, "clean": True})
    for name, run in parts.items():
        monkeypatch.setattr(prepush, f"run_{name}", run)
    import argparse

    args = argparse.Namespace(base="x", near=near, all_browsers=all_browsers, commit=False, near_minutes=1.0,
                              whole=False, quick=quick, list=False, processes=None, browsers=None, cores=cores)
    return prepush.run_parts(args, chosen or [p for p in prepush.PARTS if p in parts])
