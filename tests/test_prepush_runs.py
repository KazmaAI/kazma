"""scripts/prepush.py: whole runs, a handoff or a part, against what earlier runs and runs beside them left.

``tests/test_prepush.py`` says what the other files over that script hold.
"""
from __future__ import annotations

import os
import re

import pytest

from tests._prepush import (
    _GONE,
    A,
    B,
    U,
    V,
    _killed,
    _locked,
    _passing_handoff,
    _prepush,
    _pushing,
    _run,
    clones,
    prepush,
    pushed,
    two,
)


def _command_in(said: str) -> list[str]:
    """The flags of the one command a refusal names, as somebody copies it."""
    named = re.findall(r"[Rr]un python scripts/prepush\.py((?: --[\w-]+(?: [a-z,]+)?)*)", said)
    assert len(named) == 1, said
    return named[0].replace(" on", "").split()


@pytest.mark.parametrize("moment", ["before the plan", "while it runs", "before the report", "between the two writes", "after the answer"])
def test_a_handoff_answers_what_had_failed_when_it_was_planned_and_nothing_newer(two, monkeypatch, capsys, moment):
    """An older handoff published its report, and that deleted the failure a quick run had left meanwhile."""
    two.stand(two.a)
    push = (two.git("rev-parse", "HEAD"), "refs/heads/feature")
    write, answer = prepush.write_report, prepush.push_answer
    failed = []

    def quick_fails(now):
        if now == moment and not failed:
            failed.append(_run("quick-tests", ["tests/test_u.py"], False))

    def written(report, **kw):
        quick_fails("before the report")
        write(report, **kw)

    def answered(*asked):
        quick_fails("between the two writes")
        said = answer(*asked)
        quick_fails("after the answer")
        return said

    monkeypatch.setattr(prepush, "write_report", written)
    monkeypatch.setattr(prepush, "push_answer", answered)
    quick_fails("before the plan")
    monkeypatch.setattr(prepush, "base_notes", lambda *args: quick_fails("while it runs") or [])
    capsys.readouterr()
    code = _passing_handoff(monkeypatch)
    last = capsys.readouterr().out.strip().splitlines()[-1]
    assert failed
    if moment == "before the plan":  # control: planned with it, it ran that test again, and it passed
        assert code == 0 and "all ok" in last and _pushing(push) == 0
        return
    assert _pushing(push) == prepush.verify_report("origin/main") == 1
    if moment != "after the answer":  # what it then said was so: the push is refused by what came later
        assert code == 1 and "NOT READY" in last and "tests failed or was interrupted" in last, last
    if moment != "between the two writes":
        return
    # A handoff planned after it ends it.
    monkeypatch.setattr(prepush, "write_report", write)
    monkeypatch.setattr(prepush, "push_answer", answer)
    assert _passing_handoff(monkeypatch) == 0 and _pushing(push) == 0


def test_a_failure_on_other_files_blocks_nothing_and_asks_for_nothing(two, monkeypatch, capsys):
    """The mark of a part's latest start named no files anyone compared: a repaired commit, or another branch
    in the same worktree, was blocked by it, and the command it named was refused."""
    two.stand(two.b)
    assert _prepush(monkeypatch, "--only", "browser", fails=("browser",), near=(A,)) == 1
    assert _prepush(monkeypatch, "--only", "linux", "--whole", fails=("linux",)) == 1
    first = two.git("rev-parse", "HEAD")
    (two.b / "kept.py").write_text("x = 'repaired'\n")
    two.git("commit", "-qam", "repair", cwd=two.b)
    capsys.readouterr()
    assert _prepush(monkeypatch) == 0, capsys.readouterr().out
    assert _prepush(monkeypatch, "--only", "browser") == 0 and two.cleared(two.b)
    # Control: on the files that failed it does block, a handoff too.
    two.git("checkout", "-q", first, cwd=two.b)
    capsys.readouterr()
    assert _prepush(monkeypatch) == 1 and "blocked" in capsys.readouterr().out
    assert not two.cleared(two.b)


@pytest.mark.parametrize("how", ["another base", "whole", "unreadable browser", "unreadable linux", "unreadable tests", "ruff", "killed"])
def test_every_refusal_names_a_command_that_answers_it(two, monkeypatch, capsys, how):
    """Followed word for word, and again as long as it refuses."""
    two.stand(two.b)
    tree = two.git("rev-parse", "HEAD^{tree}")
    if how == "another base":  # near the change against that base, and not against origin/main
        assert _prepush(monkeypatch, "--base", "HEAD~1", "--only", "browser", fails=("browser",), near=(A,)) == 1
    elif how == "whole":
        assert _prepush(monkeypatch, "--only", "linux", "--whole", fails=("linux",)) == 1
        assert _prepush(monkeypatch, "--only", "linux,browser", fails=("browser",), near=(B,)) == 1
    elif how == "ruff":
        assert _prepush(monkeypatch, "--quick", fails=("quick-ruff", "quick-tests")) == 1
    elif how == "killed":
        for name in ("browser", "tests"):
            _killed(name, [A] if name == "browser" else [U])
    else:
        (prepush.LOG_DIR / f"{how.split()[1]}.{tree}.0.{_GONE}.failed.json").write_text("{")
    followed = []
    capsys.readouterr()
    while not two.cleared(two.b):
        said = capsys.readouterr().out.splitlines()[0]
        followed.append(_command_in(said))
        assert len(followed) < 4, followed
        two.stand(two.b)
        assert _prepush(monkeypatch, *followed[-1]) == 0, capsys.readouterr().out
        capsys.readouterr()
    assert followed
    # A handoff that is blocked by it names the same command.
    if how == "another base":
        two.stand(two.b)
        assert _prepush(monkeypatch, "--base", "HEAD~1", "--only", "browser", fails=("browser",), near=(A,)) == 1
        capsys.readouterr()
        assert _prepush(monkeypatch) == 1
        assert _prepush(monkeypatch, *_command_in(capsys.readouterr().out)) == 0 and _prepush(monkeypatch) == 0


@pytest.mark.parametrize("how", ["edited", "staged", "not in git"])
def test_a_run_on_other_files_says_it_does_not_answer_the_commits_failure(two, monkeypatch, capsys, how):
    """The remedy, copied word for word beside an edit: nothing ran, "all ok", and the push was refused as before."""
    two.stand(two.b)
    _run("browser", [A], False)
    commit = two.git("rev-parse", "HEAD")
    assert not two.cleared(two.b)
    file = "notes one.txt" if how == "not in git" else "kept.py"
    (two.b / file).write_text("x = 'edited'\n")
    if how == "staged":
        two.git("add", "-A", cwd=two.b)
    ran = []

    def works(part, files, *_):
        ran.append((files, capsys.readouterr().out))
        part.ok = True

    two.stand(two.b)
    capsys.readouterr()
    assert _prepush(monkeypatch, "--only", "browser", does=works) == 1
    ((files, before),), last = ran, capsys.readouterr().out.strip().splitlines()[-1]
    # Said before anything runs, with what differs; and what failed on the commit runs again on the edit.
    assert f"browser failed on {commit[:9]}, and these files are not that commit's: {file}" in before and files == [A]
    assert "NOT ANSWERED" in last and "all ok" not in last and file in last
    assert _pushing((commit, "refs/heads/feature")) == 1
    # Control: without it, the same command answers.
    two.git("reset", "-q", "--hard", cwd=two.b)
    (two.b / "notes one.txt").unlink(missing_ok=True)
    capsys.readouterr()
    assert _prepush(monkeypatch, "--only", "browser") == 0
    assert "all ok" in capsys.readouterr().out and two.cleared(two.b)
    # Nor is anything said where nothing failed.
    two.stand(two.b)
    (two.b / "kept.py").write_text("x = 'edited'\n")
    assert _prepush(monkeypatch, "--only", "browser") == 0 and "all ok" in capsys.readouterr().out


def test_a_unit_test_that_failed_on_the_commit_runs_again_on_the_edit(two, monkeypatch):
    two.stand(two.b)
    _run("quick-tests", [V], False)
    (two.b / "kept.py").write_text("x = 'edited'\n")
    ran = []

    def works(part, files, *_):
        ran.append(files)
        part.ok, part.ran_nothing = True, {}

    assert _prepush(monkeypatch, "--only", "tests", does=works) == 1
    assert V in ran[0]


def test_a_quick_run_that_ran_nothing_found_no_failure_and_is_no_pass(two, monkeypatch, capsys):
    """A quick run of a test that needs a database, and nothing else, left a mark that stopped the push."""
    flags, name = ("--quick",), "quick-tests"
    assert two.cleared(two.a)
    capsys.readouterr()
    assert _prepush(monkeypatch, *flags, idle=(name,), near=(A,)) != 0
    last = capsys.readouterr().out.strip().splitlines()[-1]
    assert f"NOTHING CHECKED: {name}" in last and "FAILED" not in last and "all ok" not in last
    assert two.cleared(two.a) and not list(prepush.LOG_DIR.glob("*.failed.json"))
    # What had failed there still has: nothing ran, so nothing passed.
    _run(name, ["tests/test_a.py"], False)
    assert _prepush(monkeypatch, *flags, idle=(name,), near=(A,)) != 0
    two.stand(two.a)
    two.report()
    assert not two.cleared(two.a)


@pytest.mark.parametrize(("flags", "name"), [(("--only", "browser"), "browser"), (("--only", "linux", "--whole"), "linux"),
                                             (("--only", "tests"), "tests"), (("--only", "ruff"), "ruff"), (("--quick",), "quick-ruff")])
def test_what_ci_fails_leaves_a_mark_here(two, monkeypatch, capsys, flags, name):
    assert two.cleared(two.a)
    assert _prepush(monkeypatch, *flags, fails=(name,), near=(A,)) == 1
    assert f"FAILED: {name}" in capsys.readouterr().out and not two.cleared(two.a)


def test_a_handoff_whose_tests_ran_nothing_is_not_ready(two, monkeypatch, capsys):
    two.stand(two.a)
    assert _prepush(monkeypatch, idle=("tests",)) == 1
    assert "ready for CI" not in capsys.readouterr().out and not two.cleared(two.a)
    # It cannot come to that: every handoff holds the mandatory files, which run anywhere.
    monkeypatch.undo()
    assert prepush.MANDATORY <= set(prepush.plan_files("HEAD", 1.5, gates=True)["here"])


@pytest.mark.parametrize("flags", [(), ("--quick",), ("--only", "browser"), ("--only", "linux", "--whole"), ("--quick", "--only", "browser", "--near")])
def test_every_kind_of_run_has_its_mark_on_disk_before_any_work(two, monkeypatch, flags):
    """And where the mark cannot be written, no work starts."""
    two.stand(two.b)
    worked = []

    def works(part, *_):
        worked.append(part.name)
        marks = prepush.failed_marks(prepush.LOG_DIR, part.name.removeprefix("quick-"), two.git("rev-parse", "HEAD^{tree}"))
        assert marks, f"{part.name} works without a mark"
        assert not two.cleared(two.b)
        two.stand(two.b)
        part.ok, part.ran_nothing = True, {}

    assert _prepush(monkeypatch, *flags, near=(A,) if flags else (), does=works) == 0
    assert worked and not list(prepush.LOG_DIR.glob("*.failed.json"))
    del worked[:]
    monkeypatch.setattr(prepush, "write_whole", lambda *args: (_ for _ in ()).throw(PermissionError(13, "in use")))
    assert _prepush(monkeypatch, *flags, near=(A,) if flags else (), does=works) == 1 and not worked


def test_a_pass_ends_no_mark_of_a_run_still_under_way(two, monkeypatch, capsys):
    """That run may fail yet, and be killed before it can say so."""
    two.stand(two.a)
    quick = _run("quick-tests", ["tests/test_u.py"], None)
    capsys.readouterr()
    assert _prepush(monkeypatch) == 1
    last = capsys.readouterr().out.strip().splitlines()[-1]
    assert "NOT READY" in last and f"tests still runs on" in last and f"process {os.getpid()}" in last, last
    assert not two.cleared(two.a)
    # It passes: the handoff has nothing to run again.
    two.stand(two.a)
    prepush.finish_check(quick, passed=True)
    assert two.cleared(two.a)
    # Control: one whose process is gone is ended by what covers it.
    two.stand(two.a)
    _killed("quick-tests", ["tests/test_u.py"])
    assert not two.cleared(two.a)
    two.stand(two.a)
    assert _prepush(monkeypatch) == 0 and two.cleared(two.a)


@pytest.mark.parametrize("how", ["in use", "half written", "another shape"])
def test_a_mark_that_cannot_be_read_is_never_a_run_that_is_over(two, monkeypatch, capsys, how):
    """A read that failed made another handoff take the mark of a run still under way for one nobody can
    read, and remove it. The run then failed, and was killed before it could say so."""
    two.stand(two.a)
    path = prepush.failure_file(_run("quick-tests", ["tests/test_u.py"], None).mark)
    whole, real, given = path.read_text(encoding="utf-8"), prepush.read_mark, []

    def read(mark):
        if mark == path and how == "in use":
            given.append(mark)
            with monkeypatch.context() as held:
                _locked(held, path)
                return real(mark)
        return real(mark)

    monkeypatch.setattr(prepush, "read_mark", read)
    if how != "in use":
        path.write_text(whole[:20] if how == "half written" else "[]", encoding="utf-8")
    assert _prepush(monkeypatch) == 1
    assert "tests still runs on" in capsys.readouterr().out.strip().splitlines()[-1]
    assert path.is_file() and (given or how != "in use")
    assert not two.cleared(two.a) and "tests still runs on" in capsys.readouterr().out
    # Its process is gone: what can be opened a handoff ends, readable or not, and what cannot stands.
    two.stand(two.a)
    path = path.rename(path.with_name(prepush._OWNER.sub(f".{_GONE}.failed.json", path.name)))
    assert _prepush(monkeypatch) == (how == "in use") and path.is_file() is (how == "in use")
    assert ("could not open" in capsys.readouterr().out) is (how == "in use")
    monkeypatch.setattr(prepush, "read_mark", real)
    two.stand(two.a)
    assert _prepush(monkeypatch) == 0 and two.cleared(two.a) and not path.exists()


def test_a_mark_of_nobody_it_can_ask_stands_until_a_person_removes_it(two, monkeypatch, capsys):
    two.stand(two.a)
    path = prepush.LOG_DIR / f"tests.{two.git('rev-parse', 'HEAD^{tree}')}.0.failed.json"
    path.write_text("{")
    assert _prepush(monkeypatch) == 1 and path.is_file()
    last = capsys.readouterr().out.strip().splitlines()[-1]
    assert "not known whether tests still runs" in last and str(path) in last and "remove that file" in last
    path.unlink()  # as it says
    assert two.cleared(two.a)


def test_what_a_handoff_did_not_run_it_does_not_end(two, monkeypatch):
    """The scope could not be read when it was planned, and could when it had passed: it had not run that."""
    two.stand(two.a)
    _killed("quick-tests", ["tests/test_u.py"])
    monkeypatch.setattr(prepush, "previous_failures", lambda *_, **__: set())
    assert _prepush(monkeypatch) == 1 and not two.cleared(two.a)
