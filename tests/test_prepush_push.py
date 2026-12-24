"""scripts/prepush.py: the push hook, the report it asks for, and the remote it is asked about.

``tests/test_prepush.py`` says what the other files over that script hold.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests._prepush import (
    _GONE,
    _hook,
    _passing_handoff,
    _prepush,
    _program,
    _pushing,
    _repo,
    clones,
    prepush,
    pushed,
)


def test_an_address_is_shown_without_what_signs_in_with_it():
    for address, shown in {
        "https://alice:demo-pw@git.example.org/team/x.git": "https://git.example.org/team/x.git",
        "https://demo-token@git.example.org/x?token=demo": "https://git.example.org/x",
        "https://bob:p@ss/demo@git.example.org/x": "https://git.example.org/x",
        "ssh://git@github.com/team/x": "ssh://github.com/team/x", "git@github.com:team/x.git": "git@github.com:team/x.git",
        "C:/repos/x.git": "C:/repos/x.git"}.items():
        assert prepush.without_secret(address) == shown


def test_a_push_needs_a_passing_report_of_that_very_commit(pushed, capsys):
    git, repo, report = pushed
    commit = git("rev-parse", "HEAD")

    def push(said=""):
        code = _pushing((commit, "refs/heads/feature"))
        out = capsys.readouterr().out
        assert (code == 1) == bool(said) and said in out and out.count("\n") == code, out
        assert not said or ("push of feature refused" in out and "run python scripts/prepush.py" in out.lower())

    push("no handoff has passed")
    report(result="failed")
    push("did not pass")
    report(parts={"tests": {"ok": True}, "ruff": {"ok": True}})
    push("no report this version can read")  # an older handoff, without bandit and the README checks
    report()
    push()
    # Edits after the commit was tested are not pushed, and do not matter.
    (repo / "kept.py").write_text("x = 4\n")
    push()
    mark = prepush.LOG_DIR / f"browser.{git('rev-parse', commit + '^{tree}')}.0.{_GONE}.failed.json"
    mark.write_text("[]")
    push("failed or was interrupted")
    mark.unlink()
    git("commit", "-qam", "later")
    push()  # git names the commit pushed, wherever HEAD is
    commit = git("rev-parse", "HEAD")
    push("the last handoff tested")
    (repo / "kept.py").write_text("x = 5\n")
    report()
    push("changes that are not in the commit")


def test_every_branch_of_one_push_is_checked_and_a_tag_or_a_deletion_is_not(pushed, capsys):
    """pre-commit's push stage reads git's list and hands on the first ref alone: a second branch went unchecked."""
    git, repo, report = pushed
    report()
    good = git("rev-parse", "HEAD")
    (repo / "kept.py").write_text("x = 7\n")
    git("commit", "-qam", "untested")
    bad = git("rev-parse", "HEAD")
    assert _pushing((good, "refs/heads/a")) == 0
    assert _pushing((good, "refs/heads/a"), (bad, "refs/heads/b"), (bad, "refs/heads/c")) == 1
    out = capsys.readouterr().out
    assert "push of b refused" in out and "push of c refused" in out and "push of a" not in out
    assert _pushing((bad, "refs/tags/v1"), ("0" * 40, "refs/heads/gone")) == 0
    assert _pushing((git("rev-parse", "origin/main"), "refs/heads/new")) == 0  # main has it
    git("push", "-q", "--no-verify", "origin", "HEAD:refs/heads/already")
    assert _pushing((bad, "refs/heads/again")) == 0  # the remote has it: only the name is new
    assert _pushing((bad, "refs/heads/again"), remote="other") == 1


def test_a_branch_older_than_the_check_is_told_and_let_through(pushed, capsys):
    """Older by its history: main's own commit before the check, and a branch cut there that went on."""
    git, repo, _report = pushed
    git("checkout", "-qb", "old", "origin/main~1")
    for text in ("x = 1\n", "x = 2\n"):
        (repo / "scripts").mkdir(exist_ok=True)
        (repo / "scripts/prepush.py").write_text(text)
        git("add", "scripts")
        git("commit", "-qm", "as it was")
        assert _pushing((git("rev-parse", "HEAD"), "refs/heads/old")) == 0
        assert "older than the push check" in capsys.readouterr().out
    # Once it takes main in, it has the check, whichever side's file it keeps.
    git("merge", "-q", "-s", "ours", "--no-edit", "origin/main")
    assert (repo / "scripts/prepush.py").read_text() == "x = 2\n"
    assert _pushing((git("rev-parse", "HEAD"), "refs/heads/old")) == 1
    assert "no handoff has passed" in capsys.readouterr().out


@pytest.mark.parametrize("how", ["renamed flag", "removed file", "moved file"])
def test_a_commit_that_drops_the_check_does_not_exempt_itself(pushed, capsys, how):
    git, repo, report = pushed
    script = repo / "scripts/prepush.py"
    if how == "renamed flag":
        script.write_text(script.read_text(encoding="utf-8").replace("--verify-push", "--judge"), encoding="utf-8")
    elif how == "removed file":
        script.unlink()
    else:
        git("mv", "scripts/prepush.py", "scripts/handoff.py")
    git("commit", "-qam", how)
    push = (git("rev-parse", "HEAD"), "refs/heads/feature")
    assert _pushing(push) == 1
    assert "no handoff has passed" in capsys.readouterr().out
    report()
    assert _pushing(push) == 0


def test_what_git_cannot_say_about_a_commits_age_refuses_and_tells_the_way_on(pushed, tmp_path, monkeypatch, capsys):
    git, repo, _report = pushed
    git("checkout", "-qb", "old", "origin/main~1")
    (repo / "kept.py").write_text("x = 5\n")
    git("commit", "-qam", "old work")
    push = (git("rev-parse", "HEAD"), "refs/heads/old")
    assert _pushing(push) == 0  # control: git can say
    capsys.readouterr()
    real = prepush.subprocess.run

    def broken(cmd, *args, **kw):
        if cmd[:2] in (["git", "log"], ["git", "grep"]):
            return subprocess.CompletedProcess(cmd, 128, b"", b"fatal: unable to read tree")
        return real(cmd, *args, **kw)

    with monkeypatch.context() as patch:
        patch.setattr(prepush.subprocess, "run", broken)
        assert _pushing(push) == 1
    said = capsys.readouterr().out
    assert "could not tell whether" in said and "unable to read tree" in said and "git fetch" in said
    # A shallow clone holds no history to prove it by.
    shallow = tmp_path / "shallow"
    git("push", "-q", "--no-verify", "origin", "old")
    git("clone", "-q", "--depth", "2", "--no-single-branch", (tmp_path / "origin.git").as_uri(), str(shallow))
    git("checkout", "-q", "old", cwd=shallow)
    git("commit", "-q", "--allow-empty", "-m", "more", cwd=shallow)
    monkeypatch.setattr(prepush, "REPO", shallow)
    assert prepush.push_problem("origin/old~1", git("rev-parse", "HEAD", cwd=shallow), "origin").endswith(
        "run git fetch --unshallow, then push again")


def test_a_base_git_does_not_know_refuses_and_says_what_to_run(pushed, capsys):
    git, _repo, report = pushed
    report()
    git("update-ref", "-d", "refs/remotes/origin/main")
    assert _pushing((git("rev-parse", "HEAD"), "refs/heads/feature")) == 1
    assert "git fetch" in capsys.readouterr().out


def test_a_refusal_says_one_thing_to_do(pushed, monkeypatch, capsys):
    """After "run it again (--only browser)" stood "Run python scripts/prepush.py", which refuses to start then."""
    git, _repo, _report = pushed
    push = (git("rev-parse", "HEAD"), "refs/heads/feature")
    part = prepush.Part("browser")
    prepush.LOG_DIR.mkdir(parents=True, exist_ok=True)
    prepush.start_check(part, ["tests/e2e/test_a.py"])
    prepush.finish_check(part, passed=False)
    for refused in (lambda: _pushing(push), lambda: prepush.verify_report("origin/main")):
        capsys.readouterr()
        assert refused() == 1
        said = capsys.readouterr().out
        assert "--only browser" in said and said.lower().count("run python scripts/prepush.py") == 1, said
        assert said.rstrip().endswith("run python scripts/prepush.py --only browser"), said
    monkeypatch.setattr(prepush, "has_push_check", lambda commit: (_ for _ in ()).throw(RuntimeError("cut short; run git fetch --unshallow")))
    assert _pushing(push) == 1 and "prepush.py" not in capsys.readouterr().out
    # Control: a reason that names nothing to run gets the one remedy.
    assert prepush.with_remedy("no handoff has passed for abc") == (
        "no handoff has passed for abc. Run python scripts/prepush.py on the commit you push")


def test_every_way_to_name_the_remote_gets_one_answer(pushed, tmp_path, monkeypatch, capsys):
    """HEAD was on origin, and nothing had passed: by the remote's name it was let through, by its address refused."""
    git, _repo, _report = pushed
    commit = git("rev-parse", "HEAD")
    fork = tmp_path / "fork.git"
    git("init", "-q", "--bare", str(fork))
    git("remote", "add", "fork", str(fork))
    address = git("remote", "get-url", "origin")

    def answers(remote):
        capsys.readouterr()
        hook = _pushing((commit, "refs/heads/new"), remote=remote)
        refused = capsys.readouterr().out
        assert prepush.verify_report("origin/main", remote) == hook, remote
        return hook, refused

    git("push", "-q", "origin", "HEAD:refs/heads/feature")
    for remote in ("origin", address):
        assert answers(remote)[0] == 0, remote
    # In other words it may be another place: nothing here shows it is the same.
    for remote in (address + "/", address.removesuffix(".git")):
        code, said = answers(remote)
        assert code == 1 and "is not known here" in said, remote
    # Another remote does not have it, by name or by address.
    for remote in ("fork", str(fork)):
        code, said = answers(remote)
        assert code == 1 and "no handoff has passed" in said and "is not known here" not in said
    git("push", "-q", "fork", "HEAD:refs/heads/feature")
    git("fetch", "-q", "fork")
    assert answers("fork")[0] == answers(str(fork))[0] == 0
    # An address nobody here knows: what it has is not known, and that is said.
    code, said = answers("https://somebody:hidden@example.test/other.git")
    assert code == 1 and "what https://example.test/other.git has already is not known here" in said and "hidden" not in said
    # The handoff's last line says for which remote it speaks.
    capsys.readouterr()
    assert _prepush(monkeypatch) == 0
    assert capsys.readouterr().out.strip().endswith(f"a push of {commit[:9]} to origin is clear")
    assert prepush.parser().parse_args(["--verify-report"]).verify_report == ""
    assert prepush.parser().parse_args(["--verify-report", "fork"]).verify_report == "fork"


def test_git_gives_the_hook_the_address_it_pushes_to(pushed, tmp_path):
    """The hook as git runs it: the remote's name is not all of it."""
    git, repo, _report = pushed
    seen = tmp_path / "seen.txt"
    text = prepush.hook_text(sys.executable)
    assert text.rstrip().endswith('--verify-push "$1" "$2"')
    prepush.hook_path().parent.mkdir(exist_ok=True)
    prepush.hook_path().write_text(f'#!/bin/sh\nprintf "%s|%s" "$1" "$2" > {seen.as_posix()!r}\n', newline="\n")
    prepush.hook_path().chmod(0o755)
    other = tmp_path / "other.git"
    git("init", "-q", "--bare", str(other))
    git("remote", "set-url", "--push", "origin", str(other))
    git("push", "-q", "origin", "HEAD:refs/heads/x")
    assert seen.read_text() == f"origin|{other}"
    assert prepush.parser().parse_args(["--verify-push", "origin", "there"]).verify_push == ["origin", "there"]


def test_verify_report_and_the_hook_give_one_answer_about_every_commit(pushed, monkeypatch, capsys):
    """HEAD already on the base: the hook had nothing to ask, and --verify-report said no handoff had passed."""
    git, repo, report = pushed

    def both(base):
        commit = git("rev-parse", "HEAD")
        hook = prepush.verify_push(base, "origin", [f"refs/heads/x {commit} refs/heads/feature {'0' * 40}\n"])
        assert prepush.verify_report(base, "origin") == hook, capsys.readouterr().out
        return hook

    assert both("HEAD") == both("origin/main") == 1  # a commit nobody tested, and a base of one's own is no place that has it
    report()
    assert both("origin/main") == 0
    report(candidate=prepush.candidate("HEAD"))
    assert both("origin/main") == 1  # measured from another base
    with monkeypatch.context() as older:
        older.setattr(prepush, "has_push_check", lambda commit: False)
        assert both("origin/main") == 0
    git("push", "-q", "origin", "HEAD:refs/heads/main")
    assert both("origin/main") == 0  # on the base already
    # The clean worktree is --verify-report's own question, whatever the hook says of the commit.
    (repo / "kept.py").write_text("x = 17\n")
    capsys.readouterr()
    assert prepush.verify_report("origin/main") == 1 and "uncommitted changes" in capsys.readouterr().out


def test_a_line_of_gits_list_is_read_whatever_was_typed_and_never_skipped(pushed, capsys):
    """git hands the hook the source as it was typed: ``HEAD@{1 day ago}`` has spaces, and went unchecked."""
    git, _repo, report = pushed
    commit = git("rev-parse", "HEAD")
    line = f"HEAD@{{1 day ago}} {commit} refs/heads/feature {'0' * 40}\n"
    assert prepush.verify_push("origin/main", "origin", [line]) == 1
    assert "push of feature refused" in capsys.readouterr().out
    assert prepush.verify_push("origin/main", "origin", ["something new\n"]) == 1
    assert "something new" in capsys.readouterr().out
    report()
    assert prepush.verify_push("origin/main", "origin", [line, "\n"]) == 0


def test_main_moving_keeps_a_report_and_another_base_does_not(pushed):
    """Every worktree shares origin/main: bound to its commit, one agent's fetch
    ended every other's result, though the change and its tests were the same."""
    git, repo, report = pushed
    push = (git("rev-parse", "HEAD"), "refs/heads/feature")
    report()
    before = prepush.candidate("origin/main")
    moved = git("commit-tree", "origin/main^{tree}", "-p", "origin/main", "-m", "someone else's")
    git("update-ref", "refs/remotes/origin/main", moved)
    after = prepush.candidate("origin/main")
    assert before["base"] != after["base"] and prepush.same_candidate(before, after)
    assert _pushing(push) == prepush.verify_report("origin/main") == 0
    report(candidate=prepush.candidate("HEAD"))
    assert _pushing(push) == prepush.verify_report("origin/main") == 1
    (repo / "kept.py").write_text("x = 9\n")
    assert not prepush.same_candidate(before, prepush.candidate("origin/main"))


def test_a_report_of_another_worktree_of_the_clone_counts(pushed, tmp_path):
    git, repo, report = pushed
    other = tmp_path / "other"
    git("worktree", "add", "-q", "--detach", str(other), "HEAD")
    push = (git("rev-parse", "HEAD"), "refs/heads/feature")
    assert _pushing(push) == 1
    report(folder=other / ".pytest-tmp" / "prepush")
    assert _pushing(push) == 0
    assert prepush.verify_report("origin/main") == 0  # the hook's own answer


def test_the_handoffs_last_line_is_what_the_push_hook_would_answer(pushed, monkeypatch, capsys):
    """It said "ready for CI", and the push that followed was refused."""
    git, repo, _report = pushed
    push = (git("rev-parse", "HEAD"), "refs/heads/feature")

    def handoff() -> tuple[int, str, str]:
        capsys.readouterr()
        code = _passing_handoff(monkeypatch)
        said = capsys.readouterr().out
        return code, said, said.strip().splitlines()[-1]

    code, said, last = handoff()
    assert code == 0 and "[prepush] ready for CI." in said and last.startswith("[prepush] all ok")
    assert _pushing(push) == 0
    # The hook refuses these files whatever passed: they are not what the commit holds.
    (repo / "kept.py").write_text("x = 16\n")
    code, said, last = handoff()
    assert code == 1 and "ready for CI" not in said and "all ok" not in said and "FAILED" not in said, said
    assert last.startswith("[prepush] NOT READY") and prepush.push_problem("origin/main", push[0], "") in last, last
    assert _pushing(push) == 1
    # Whatever it is that the hook asks, the handoff asks the same: nothing here knows its reasons.
    git("checkout", "-q", "kept.py")
    with monkeypatch.context() as hook:
        hook.setattr(prepush, "push_problem", lambda base, commit, *_: f"browser failed on {commit[:9]}; run --only browser")
        code, said, last = handoff()
        assert code == 1 and last.endswith(f"browser failed on {push[0][:9]}; run --only browser"), last
        assert _pushing(push) == 1
    # What passed stays passed: once the hook has no more to say, nothing runs again.
    assert _pushing(push) == 0


def test_git_runs_the_installed_hook_for_every_ref_from_any_worktree(pushed, tmp_path, monkeypatch):
    """The hook file itself, through git push to a local folder."""
    git, repo, report = pushed
    monkeypatch.delenv("GIT_DIR", raising=False)

    def push(*refs, cwd=repo):
        done = subprocess.run(["git", "push", "origin", *refs], cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        return done.returncode, done.stdout + done.stderr

    assert prepush.install_hook() == 0 and prepush.install_hook() == 0  # and again, over its own
    code, said = push("feature")
    assert code and "push of feature refused: no handoff has passed" in said, said
    report()
    git("branch", "bad", git("commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", "untested"))
    code, said = push("feature", "bad")
    assert code and "push of bad refused" in said and "push of feature" not in said, said
    # From a worktree whose own prepush.py is older: another checkout's judges.
    old = tmp_path / "old tree"
    git("worktree", "add", "-q", "-b", "older", str(old), "origin/main~1")
    assert not (old / "scripts").exists()
    code, said = push("bad", cwd=old)
    assert code and "push of bad refused" in said, said
    assert push("older", cwd=old)[0] == 0
    assert push("feature")[0] == 0
    assert push("--delete", "feature")[0] == 0
    # Control: another tool's hook is not overwritten.
    prepush.hook_path().write_text("#!/bin/sh\nexit 0\n")
    prepush.hook_path().chmod(0o755)
    assert prepush.install_hook() == 1 and "exit 0" in prepush.hook_path().read_text()


def _python(path: Path, said: Path) -> Path:
    """A python at *path* that notes it was used."""
    return _program(path, f'printf x >> "{said.as_posix()}"\nexec "{Path(sys.executable).as_posix()}" "$@"')


@pytest.mark.parametrize("where", [".venv/Scripts/python.exe", ".venv/bin/python"])
def test_the_hook_takes_the_checkouts_own_python_when_the_installed_one_is_gone(pushed, tmp_path, monkeypatch, where):
    git, repo, report = pushed
    used, wrong = tmp_path / "used", tmp_path / "wrong"
    (repo / ".git/info/exclude").write_text(".venv/\n")
    _python(repo / where, used)
    _python(tmp_path / "path/python3", wrong)
    push = _hook(git, tmp_path, monkeypatch, (tmp_path / "gone/python.exe").as_posix(), on_path=[tmp_path / "path"])
    code, said = push("feature", cwd=repo)
    assert code and "no handoff has passed" in said, said
    report()
    # A worktree has no environment of its own: the clone's serves it.
    other = tmp_path / "other tree"
    git("worktree", "add", "-q", "--detach", str(other), "HEAD")
    code, said = push("HEAD:refs/heads/feature", cwd=other)
    assert code == 0, said
    assert used.exists() and not wrong.exists()


def test_the_hook_passes_over_a_python_that_does_not_run(pushed, tmp_path, monkeypatch):
    """The Microsoft Store's stand-in is first on PATH under Git Bash, and an environment outlives its python."""
    git, repo, report = pushed
    report()
    used = tmp_path / "used"
    stub = _program(tmp_path / "store/python3", "echo Python was not found >&2\nexit 49")
    _program(tmp_path / "store/python", "exit 49")
    _program(repo / ".venv/bin/python", "exit 103")
    (repo / ".git/info/exclude").write_text(".venv/\n")
    _python(tmp_path / "real one/python3", used)
    push = _hook(git, tmp_path, monkeypatch, stub.as_posix(), on_path=[stub.parent, tmp_path / "real one"])
    code, said = push("feature", cwd=repo)
    assert code == 0 and used.exists(), said


def test_the_hook_runs_nothing_from_the_folder_pushed_from_or_pythonpath(pushed, tmp_path, monkeypatch):
    git, repo, report = pushed
    report()
    planted, ran = tmp_path / "planted", tmp_path / "ran"
    planted.mkdir()
    for name in ("sitecustomize.py", "argparse.py"):
        for folder in (planted, repo):
            (folder / name).write_text(f"open({str(ran)!r}, 'a').write({name!r})\n")
    _python(repo / "bin here/python3", ran)
    (repo / ".git/info/exclude").write_text("bin here/\n*.py\n")
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([str(planted), "."]))
    _python(tmp_path / "real/python3", tmp_path / "used")
    push = _hook(git, tmp_path, monkeypatch, "/gone/python", on_path=["bin here", "", tmp_path / "real"])
    hook = prepush.hook_path()
    hook.write_text(hook.read_text().replace("#!/bin/sh\n", "#!/bin/sh -x\n", 1), newline="\n")
    code, said = push("feature", cwd=repo)
    assert code == 0 and (tmp_path / "used").exists(), said
    assert not ran.exists() and "+ take /python3" not in said, said


def test_the_hook_refuses_and_names_the_repair_when_no_python_runs(pushed, tmp_path, monkeypatch):
    git, repo, report = pushed
    report()
    stub = _program(tmp_path / "store/python3", "exit 49")
    push = _hook(git, tmp_path, monkeypatch, "/gone/python", on_path=[stub.parent])
    code, said = push("feature", cwd=repo)
    assert code and "no Python here runs" in said and "--install-hook" in said, said


def test_the_hook_refuses_when_no_checkout_has_the_check(pushed, tmp_path, monkeypatch):
    git, repo, _report = pushed
    push = _hook(git, tmp_path, monkeypatch, Path(sys.executable).as_posix())
    script = repo / "scripts/prepush.py"
    script.write_text(script.read_text(encoding="utf-8").replace("--verify-push", "--judge"), encoding="utf-8")
    git("commit", "-qam", "without it")
    code, said = push("feature", cwd=repo)
    assert code and "no checkout of this clone has the push check" in said and "git worktree add" in said, said


def test_the_handoff_says_what_ci_will_test_that_it_did_not(pushed, tmp_path):
    git, repo, _report = pushed
    source = prepush.candidate("origin/main")
    assert prepush.base_notes("origin/main", source) == []
    other = tmp_path / "other"
    git("worktree", "add", "-q", "--detach", str(other), "origin/main")
    (other / "kept.py").write_text("x = 8\n")
    git("commit", "-qam", "theirs", cwd=other)
    git("push", "-q", str(tmp_path / "origin.git"), "HEAD:main", cwd=other)  # by path: origin/main here stays
    assert prepush.base_notes("origin/main", source) == ["origin/main here is not origin's newest; git fetch origin"]
    git("fetch", "-q", "origin")
    behind, conflict = prepush.base_notes("origin/main", prepush.candidate("origin/main"))
    assert "1 commits this branch lacks" in behind and "conflicts" in conflict
    git("remote", "set-url", "origin", str(tmp_path / "gone"))
    assert any("could not ask" in note for note in prepush.base_notes("origin/main", source))


def test_the_branch_a_base_follows_is_the_one_git_names(pushed):
    git, repo, _report = pushed
    assert prepush.tracked_branch("origin/main") == ("origin", "main")
    # A local branch of a remote's name, a commit and a branch here follow none.
    git("branch", "origin/here")
    assert [prepush.tracked_branch(base) for base in ("origin/here", "HEAD~1", "feature")] == [("", "")] * 3
