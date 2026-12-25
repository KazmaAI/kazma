"""scripts/prepush.py: the marks and the report a run leaves behind, what reads them, and what ends them.

``tests/test_prepush.py`` says what the other files over that script hold.
"""
from __future__ import annotations

import itertools
import json
import os
import subprocess
import sys
import threading
from collections.abc import Callable
from pathlib import Path

import pytest

from tests._prepush import (
    _GONE,
    A,
    B,
    U,
    V,
    _hook,
    _killed,
    _locked,
    _prepush,
    _pushing,
    _repo,
    _run,
    _run_main,
    clones,
    prepush,
    pushed,
    two,
)


def test_limited_checks_cannot_erase_a_browser_failure_or_clear_it_with_a_smaller_run(tmp_path, monkeypatch):
    import ci_shards

    monkeypatch.setattr(ci_shards, "e2e_files", lambda: ["tests/e2e/test_a.py", "tests/e2e/test_b.py"])
    monkeypatch.setattr(prepush, "LOG_DIR", tmp_path)
    failure = prepush.Part("browser")
    monkeypatch.setattr(prepush, "tested", lambda: {"commit": "c" * 40, "tree": "d" * 40})
    monkeypatch.setattr(prepush, "untracked_files", list)

    def left():
        return prepush.open_failure("d" * 40, "it", prepush.PARTS)

    _killed("browser", ["tests/e2e/test_a.py"])
    _run("ruff", [], True)
    assert left().startswith("browser failed")
    _run("browser", ["tests/e2e/test_b.py"], True)
    assert left().startswith("browser failed")
    _run("browser", ["tests/e2e/test_a.py", "tests/e2e/test_b.py"], True)
    assert not left()
    _killed("browser", ["tests/e2e/test_removed.py"])
    _run("browser", [], True)
    assert not left()


def test_a_failed_run_of_chosen_tests_is_owed_until_they_run_again_or_are_gone(tmp_path, monkeypatch):
    import ci_shards

    monkeypatch.setattr(prepush, "REPO", tmp_path)
    monkeypatch.setattr(prepush, "LOG_DIR", tmp_path)
    monkeypatch.setattr(ci_shards, "unit_files", lambda: ["tests/test_a.py"])
    monkeypatch.setattr(prepush, "tested", lambda: {"commit": "c" * 40, "tree": "d" * 40})
    monkeypatch.setattr(prepush, "untracked_files", list)
    test = tmp_path / "tests/test_a.py"
    test.parent.mkdir()
    test.write_text("def test_x():\n    pass\nclass TestB:\n    def test_y(self): pass\n")
    owed = ["tests/test_a.py::TestB::test_y", "tests/test_a.py::test_x"]
    _killed("tests", owed)
    assert prepush.previous_failures() == set(owed)
    _run("tests", owed[:1], True)  # less of it answers nothing
    assert prepush.previous_failures() == set(owed)
    _run("tests", ["tests/test_a.py"], True)  # the whole file holds both
    assert not prepush.previous_failures()
    _killed("tests", owed)
    test.write_text("def test_x():\n    pass\n")
    assert prepush.previous_failures() == set(owed[1:])
    _run("tests", owed[1:], True)  # a test that was removed is not demanded for ever
    assert not prepush.previous_failures()


def test_a_quick_run_repeats_what_failed_not_the_whole_of_a_failed_handoff(monkeypatch, tmp_path):
    import ci_shards

    monkeypatch.setattr(prepush, "LOG_DIR", tmp_path)
    monkeypatch.setattr(ci_shards, "unit_files", lambda: ["tests/test_a.py", "tests/test_b.py"])
    monkeypatch.setattr(prepush, "tested", lambda: {"commit": "c" * 40, "tree": "d" * 40})
    _killed("tests", ["tests/test_a.py", "tests/test_b.py"])
    (tmp_path / "tests.log").write_text("  FAILED tests/test_a.py::test_a\n")
    assert prepush.previous_failures() == {"tests/test_a.py", "tests/test_b.py"}
    assert prepush.previous_failures(scope=False) == {"tests/test_a.py"}


def test_the_last_line_the_hook_and_verify_report_measure_from_the_same_place(pushed, monkeypatch, capsys):
    """The last line asked with the handoff's own --base, and without the remote the hook is given."""
    git, _repo, _report = pushed
    commit = git("rev-parse", "HEAD")

    def answers(*flags):
        code = _prepush(monkeypatch, *flags)
        last = capsys.readouterr().out.strip().splitlines()[-1]
        assert ("NOT READY" in last) == (code == 1), last
        hook = _pushing((commit, "refs/heads/another-name"))
        assert prepush.verify_report("origin/main") == hook
        capsys.readouterr()
        return code, hook, last

    code, hook, last = answers("--base", "HEAD")  # the change is empty from there, and nothing of it ran
    assert code == hook == 1 and "measured from another base" in last
    assert answers()[:2] == (0, 0)
    # A commit the remote has under another name: only the name is new, whatever failed on its files here.
    git("push", "-q", "origin", "HEAD:refs/heads/alias")
    _run("browser", [A], False)
    assert answers()[:2] == (0, 0)
    # Control: one it does not have.
    git("commit", "-q", "--allow-empty", "-m", "same files")
    commit = git("rev-parse", "HEAD")
    assert _prepush(monkeypatch) == 1 and _pushing((commit, "refs/heads/feature")) == 1


@pytest.mark.parametrize("how", ["pushurl", "pushInsteadOf", "two addresses", "another remote pushes there", "a new address"])
def test_what_was_fetched_is_no_evidence_of_another_place(pushed, tmp_path, capsys, how):
    """origin's push address was another, empty repository. What origin's history had was taken for its content,
    and a commit with a recorded failure went there unasked."""
    git, _repo, _report = pushed
    commit = git("rev-parse", "HEAD")
    git("push", "-q", "origin", "HEAD:refs/heads/feature")
    fetched, empty = git("remote", "get-url", "origin"), tmp_path / "elsewhere/origin.git"
    empty.parent.mkdir()
    git("init", "-q", "--bare", str(empty))
    assert _pushing((commit, "refs/heads/new"), address=fetched) == 0
    _run("browser", [A], False)
    assert _pushing((commit, "refs/heads/new"), address=fetched) == 0  # it is there already, whatever failed
    addresses = [str(empty)]
    if how == "pushurl":
        git("remote", "set-url", "--push", "origin", str(empty))
    elif how == "pushInsteadOf":
        git("config", f"url.{empty}.pushInsteadOf", fetched)
    elif how == "two addresses":
        git("remote", "set-url", "--add", "--push", "origin", fetched)
        git("remote", "set-url", "--add", "--push", "origin", str(empty))
        addresses.append(fetched)
    elif how == "another remote pushes there":
        git("remote", "add", "mirror", str(empty))
        git("remote", "set-url", "--push", "mirror", fetched)
        addresses = [fetched]
    else:
        addresses = [str(empty)]  # git was told another as the hook was asked
    capsys.readouterr()
    for address in addresses:
        for remote in {"origin", address}:
            for main in (commit, git("rev-parse", "origin/main")):  # main's own commits are origin's as well
                assert _pushing((main, "refs/heads/new"), remote=remote, address=address) == 1, (remote, address)
        assert "is not known here" in capsys.readouterr().out
    if how != "a new address":
        assert prepush.verify_report("origin/main", "origin") == 1


#: A scope of each part, and a smaller one.
_SCOPES = {"browser": ([A, B], [A]), "tests": ([U, V], [U]), "linux": (None, [U, V])}


def _handoff():
    """What a handoff that passes leaves in the checkout stood in. Its tests part repeats what failed there."""
    owed = sorted(prepush.previous_failures())
    parts = [_run(name, owed if name == "tests" else [], True) for name in prepush.DEFAULT_PARTS]
    prepush.write_report({"candidate": prepush.candidate("origin/main"), "unaccounted": [],
                          "parts": {name: {"ok": True} for name in prepush.DEFAULT_PARTS}}, result="ready for CI")
    prepush.end_earlier(parts)


@pytest.mark.parametrize(("name", "ended"), [("browser", False), ("linux", False), ("tests", False), ("browser", None)],
                         ids=["browser failed", "linux failed", "tests failed", "browser killed"])
def test_a_part_that_failed_here_refuses_the_push_from_here_whoever_passed(two, capsys, name, ended):
    """B's browser part failed on the commit A's handoff passed: B could push it."""
    whole, less = _SCOPES[name]
    assert two.cleared(two.a) and two.cleared(two.b)  # one passing report serves both
    _run(name, whole, ended) if ended is not None else _killed(name, whole)
    capsys.readouterr()
    assert not two.cleared(two.b)
    said = capsys.readouterr().out
    assert said.count(f"{name} failed or was interrupted") == 1 and "python scripts/prepush.py" in said
    assert prepush.verify_report("origin/main") == 1
    # A's own handoff passed, and A is not stopped by what B saw.
    assert two.cleared(two.a)
    two.stand(two.b)
    _run("ruff", [], True)
    _run(name, less, True)
    assert not two.cleared(two.b)
    two.stand(two.b)
    _killed(f"quick-{name}", whole)
    assert not two.cleared(two.b)
    _run(name, whole, True)
    assert two.cleared(two.b) and two.cleared(two.a)


def test_what_only_another_checkout_has_never_stops_this_one(two):
    """The deadlock: B's failure on files that are not in the commit, or from another base, is not A's to clear."""
    two.stand(two.b)
    (two.b / "tests").mkdir()
    (two.b / U).write_text("def test_wip(): assert False\n")  # git does not hold it: what fails with it is not the commit's
    assert prepush.tested()["tree"] != two.git("rev-parse", "HEAD^{tree}")
    _run("tests", [U, V], False)
    _run("browser", [A, B], False)  # --base HEAD~5
    _run("quick-ruff", [], False)
    assert two.cleared(two.a)
    assert not two.git("ls-files", "--others", cwd=two.a) or not list((two.a / ".git").glob("kazma-*"))
    (two.b / U).unlink()
    two.stand(two.b)
    _run("browser", [A, B], True)
    _handoff()
    assert two.cleared(two.b)


def test_a_mark_of_other_files_neither_blocks_nor_speaks_and_theirs_stays(two, capsys):
    two.stand(two.b)
    _run("browser", [A, B], False)
    first = two.git("rev-parse", "HEAD")
    # It commits a repair, and is cleared for that.
    (two.b / "kept.py").write_text("x = 12\n")
    two.git("commit", "-qam", "repair", cwd=two.b)
    capsys.readouterr()
    two.report()
    assert two.cleared(two.b)
    assert "browser" not in capsys.readouterr().out
    _run("browser", [A, B], True)
    assert two.cleared(two.b)
    # The commit before is as it was: failed here, and nothing passed on it.
    two.git("checkout", "-q", first, cwd=two.b)
    assert not two.cleared(two.b)
    _run("browser", [A, B], True)
    assert two.cleared(two.b)


def test_a_failure_is_of_the_files_tested_not_of_the_commit_they_were_edited_from(two):
    two.stand(two.b)
    (two.b / "kept.py").write_text("x = broken\n")
    _run("browser", [A, B], False)
    _run("quick-tests", [U], False)
    push = (two.git("rev-parse", "HEAD"), "refs/heads/feature")
    assert _pushing(push) == 0  # an edit on top of it failed
    two.git("commit", "-qam", "broken", cwd=two.b)
    two.report()
    assert not two.cleared(two.b)  # committed as it failed
    two.git("commit", "-q", "--amend", "-m", "in other words", cwd=two.b)
    two.report()
    assert not two.cleared(two.b)
    # A pass whose files changed under it clears nothing.
    part = _run("browser", [A, B], None)
    (two.b / "kept.py").write_text("x = 13\n")
    prepush.finish_check(part, passed=True)
    two.git("checkout", "-q", "kept.py", cwd=two.b)
    assert not two.cleared(two.b)


def test_a_failed_quick_run_keeps_what_it_ran_until_all_of_it_passes_here(monkeypatch, tmp_path):
    import ci_shards

    def fails(part, *_):
        part.ok = False

    def passes(part, *_):
        part.ok = True

    tree = {"commit": "c" * 40, "tree": "d" * 40}
    monkeypatch.setattr(prepush, "tested", lambda: tree)
    monkeypatch.setattr(ci_shards, "unit_files", lambda: ["tests/test_a.py", "tests/test_b.py"])
    assert _run_main(monkeypatch, tmp_path, quick=True, chosen=["tests", "ruff"], tests=fails, commands=passes) == 1

    def left():
        return [prepush.read_mark(path)["scope"] for part in prepush.PARTS
                for path in prepush.failed_marks(prepush.LOG_DIR, part, tree["tree"])]

    assert left() == [["tests/test_a.py"]] and prepush.previous_failures() == {"tests/test_a.py"}
    for scope in ([], ["tests/test_b.py"], ["tests/test_a.py::test_one"]):
        _run("tests", scope, True)
        assert left() == [["tests/test_a.py"]], scope
    _run("tests", ["tests/test_a.py", "tests/test_b.py"], True)
    assert left() == []


#: What a mark or a report may hold after a crash, a bad disk or another tool.
_UNREADABLE = ["", "{", "null", "123", '"browser"', "[5]", "{}", '{"scope": 5, "tree": "../../x"}', "[" * 200_000, "\x00"]


def test_every_mark_nobody_can_read_refuses_and_raises_nothing(two, monkeypatch):
    two.stand(two.b)
    commit, tree = two.git("rev-parse", "HEAD"), two.git("rev-parse", "HEAD^{tree}")
    whole = {"browser": " --only browser --all-browsers", "linux": " --only linux --whole"}
    for name in ("tests", "browser", "linux", "ruff"):
        for mark in (prepush.LOG_DIR / f"{name}.{tree}.0.{_GONE}.failed.json", prepush.LOG_DIR / f"{name}.unknown.0.{_GONE}.failed.json"):
            for text in _UNREADABLE:
                mark.write_text(text, encoding="utf-8")
                assert prepush.unanswered(commit).endswith(f"run python scripts/prepush.py{whole.get(name, '')}"), (mark, text)
                assert prepush.read_mark(mark) == {"tree": "", "scope": None, "state": "", "held": False}
                prepush.previous_failures()
            with monkeypatch.context() as held:
                _locked(held, mark)
                assert prepush.unanswered(commit)
                prepush.finish_check(prepush.Part(name), passed=True)
                assert prepush.unanswered(commit)
            mark.unlink()
    assert prepush.unanswered(commit) == ""


@pytest.mark.parametrize("kind", ["unknown", "tree"])
def test_what_nobody_can_read_ends_only_with_all_of_the_part(two, kind):
    tree = two.git("rev-parse", "HEAD^{tree}")
    for name in ("tests", "browser", "linux"):
        two.stand(two.b)
        mark = prepush.LOG_DIR / f"{name}.{tree if kind == 'tree' else kind}.0.{_GONE}.failed.json"
        mark.write_text("{")
        _run(name, [], True)
        assert not two.cleared(two.b)
        assert two.cleared(two.a)
        two.stand(two.b)
        if name == "tests":
            _handoff()
        else:
            _run(name, None if name == "linux" else [A, B], True)
        assert two.cleared(two.b)


def test_a_report_nobody_can_read_clears_nothing_and_stops_no_other(two, monkeypatch):
    receipt = two.a / ".pytest-tmp" / "prepush" / "report.json"
    good, commit = receipt.read_text(), two.git("rev-parse", "HEAD")
    start = two.git("rev-parse", "origin/main")
    for text in [*_UNREADABLE, "[]", '{"candidate": 5}', '{"candidate": {"head": null}}']:
        receipt.write_text(text, encoding="utf-8")
        assert prepush.refusal(receipt.parent, commit, start) == "the last handoff left no report this version can read", text
    receipt.write_text(good)
    with monkeypatch.context() as held:
        _locked(held, receipt)
        assert not two.cleared(two.a) and not two.cleared(two.b)
        two.report()  # B's own
        assert two.cleared(two.b) and two.cleared(two.a)


def test_a_handoff_that_cannot_remove_the_last_report_does_not_start(monkeypatch, tmp_path, capsys):
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "report.json").write_text("{}")
    _locked(monkeypatch, logs / "report.json")
    monkeypatch.setattr(prepush, "candidate", lambda base: pytest.fail("it started"))
    assert _run_main(monkeypatch, tmp_path, chosen=list(prepush.DEFAULT_PARTS)) == 1
    assert "could not remove" in capsys.readouterr().out


def test_the_end_of_a_part_and_of_a_handoff_never_raises(two, monkeypatch, capsys):
    """finish_check and write_report run where nothing catches: what they cannot write is said, and clears nothing."""
    two.stand(two.b)
    parts = [_run(name, [], None) for name in ("ruff", "bandit")]
    two.report()

    def refuse(*args, **kw):
        raise PermissionError(13, "in use")

    unlink = Path.unlink
    monkeypatch.setattr(prepush.time, "sleep", lambda seconds: None)
    with monkeypatch.context() as held:
        held.setattr(prepush.os, "listdir", refuse)
        held.setattr(Path, "replace", refuse)
        held.setattr(Path, "unlink", lambda self, **kw: refuse() if self.name.endswith(".failed.json") else unlink(self, **kw))
        for part, passed in zip(parts, (True, False), strict=True):
            prepush.finish_check(part, passed=passed)
        prepush.write_report({"candidate": prepush.candidate("origin/main")}, result="ready for CI")
    assert capsys.readouterr().out.count("could not") == 3
    assert not list(prepush.LOG_DIR.glob("*.tmp")) and not two.cleared(two.b)


def test_a_file_held_for_a_moment_is_waited_for(monkeypatch, tmp_path):
    """Windows, with a scanner: a new file cannot be renamed while it is looked at."""
    real, refusals, waits = Path.replace, [1, 1, 1], []
    monkeypatch.setattr(prepush.time, "sleep", waits.append)

    def replace(self, target):
        if refusals:
            refusals.pop()
            raise PermissionError(13, "in use", str(self))
        return real(self, target)

    monkeypatch.setattr(Path, "replace", replace)
    folder = tmp_path / "marks"
    folder.mkdir()
    prepush.write_whole(folder / "mark.json", {"scope": []})
    assert len(waits) == 3 and [path.name for path in folder.iterdir()] == ["mark.json"]


def test_two_runs_at_once_in_one_checkout_and_the_later_result_stands(two):
    two.stand(two.b)
    first, second = _run("quick-tests", [U], None), _run("quick-tests", [V], None)
    ends = [threading.Thread(target=prepush.finish_check, args=(part,), kwargs={"passed": False}) for part in (first, second)]
    for end in ends:
        end.start()
    for end in ends:
        end.join()
    assert prepush.previous_failures() == {U, V}  # neither took the other's place
    _run("tests", [U], True)
    assert prepush.previous_failures() == {V} and not two.cleared(two.b)
    _run("tests", [U, V], True)
    assert two.cleared(two.b)
    # Two of the same scope side by side: neither knew of the other's failure, so it stands whoever ends last.
    for first_passed in (True, False):
        parts = _run("browser", [A, B], None), _run("browser", [A, B], None)
        for part, passed in zip(parts, (first_passed, not first_passed), strict=True):
            end = threading.Thread(target=prepush.finish_check, args=(part,), kwargs={"passed": passed})
            end.start()
            end.join()
        two.stand(two.b)
        two.report()
        assert not two.cleared(two.b)
        # A run that starts after it answers it.
        two.stand(two.b)
        _run("browser", [A, B], True)
        assert two.cleared(two.b)


def test_a_pass_ends_no_mark_of_a_run_that_started_after_it(two):
    """The sweep of a pass, and the one file that says which part is under way: both ended a newer run's."""
    two.stand(two.b)
    older = _run("browser", [A, B], None)
    newer = _run("browser", [A, B], None)
    prepush.finish_check(older, passed=True)
    assert not two.cleared(two.b)  # the newer one is under way, or was killed
    two.stand(two.b)
    prepush.finish_check(newer, passed=True)
    assert two.cleared(two.b)
    # A quick run that fails while a part runs, and the part passes then.
    two.stand(two.b)
    part = _run("tests", [U, V], None)
    _run("quick-tests", [U], False)
    prepush.finish_check(part, passed=True)
    assert not two.cleared(two.b)
    # Control: it failed before the part was planned.
    two.stand(two.b)
    _run("tests", [U, V], True)
    assert two.cleared(two.b)


def test_a_failure_in_a_file_git_does_not_hold_is_not_the_commits(two, monkeypatch, capsys):
    """It was recorded on the commit's files, with a test in its scope that no run without the file could answer."""
    two.stand(two.b)
    push = (two.git("rev-parse", "HEAD"), "refs/heads/feature")
    (two.b / "tests").mkdir()
    (two.b / U).write_text("def test_wip(): assert False\n")
    _run("tests", [U, V], False)
    _run("quick-tests", [U], False)
    assert _pushing(push) == 0
    # A pass beside it is no pass of the commit either, and says so.
    (two.b / U).unlink()
    two.stand(two.b)
    _run("browser", [A], False)
    (two.b / U).write_text("def test_wip(): pass\n")
    capsys.readouterr()
    _run("browser", [A], True)
    assert U in (said := capsys.readouterr().out) and "clears no commit" in said and _pushing(push) == 1
    # Committed as it was tested, it is of that commit.
    two.stand(two.b)
    (two.b / U).write_text("def test_wip(): assert False\n")
    two.git("add", "-A", cwd=two.b)
    two.git("commit", "-qm", "wip", cwd=two.b)
    two.report()
    capsys.readouterr()
    assert not two.cleared(two.b) and "tests failed" in capsys.readouterr().out


class _Kill(BaseException):
    """The process ends here: nothing after it runs."""


def _ended_at(monkeypatch, step: int, error: type[BaseException], end: Callable[[], object]) -> bool:
    """*end*, whose file operations go on until the one numbered *step*, which raises *error* before it is
    done, as every one after it does. Whether it came that far."""
    count = [0]

    def before(real):
        def operation(self, *args, **kw):
            if self.name == "report.json" or self.suffix in (".json", ".tmp"):
                count[0] += 1
                if count[0] > step:
                    raise error(13, "stopped", str(self))
            return real(self, *args, **kw)
        return operation

    with monkeypatch.context() as watched:
        for name in ("write_text", "replace", "unlink"):
            watched.setattr(Path, name, before(getattr(Path, name)))
        watched.setattr(prepush.time, "sleep", lambda seconds: None)
        try:
            end()
        except _Kill:
            pass
    return count[0] > step


@pytest.mark.parametrize("name", ["tests", "quick-tests", "browser", "linux", "quick-ruff"])
def test_no_moment_of_a_run_leaves_less_than_a_refusal(two, monkeypatch, name):
    """A quick run had no mark until it failed: killed at the rename of that one, or refused the write,
    it left nothing, and the push went through on a report that had passed."""
    scope = _SCOPES.get(name.removeprefix("quick-"), ([], []))[0]
    two.stand(two.b)
    marks, given = prepush.LOG_DIR, {}

    def refused(*left: Path) -> bool:
        """The hook's answer, asked once for each state of the folder: it knows nothing else of the run."""
        states = tuple(sorted(str(json.loads(path.read_text(encoding="utf-8"))["state"]) for path in left))
        if states not in given:
            given[states] = not two.cleared(two.b)
            two.stand(two.b)
        return given[states]

    now = prepush.tested()
    monkeypatch.setattr(prepush, "tested", lambda: now)  # nothing here changes a file
    assert not refused()
    for error, passed in itertools.product((_Kill, PermissionError), (False, True, None)):
        step, stopped = 0, True
        while stopped:
            part = _run(name, scope, None)
            assert refused(*marks.glob("*.failed.json")), "before any work"
            stopped = _ended_at(monkeypatch, step, error, lambda: prepush.finish_check(part, passed=passed))
            left = list(marks.glob("*.failed.json"))
            assert (left or not stopped) and refused(*left) == bool(left), (error, passed, step)
            assert left or passed is not False
            for path in left:
                path.unlink()
            step += 1
        assert step > 1  # some step of it was stopped


@pytest.mark.parametrize("error", [_Kill, PermissionError], ids=["killed", "cannot write"])
def test_a_pass_on_files_that_changed_under_it_waits_for_nothing_more(two, monkeypatch, error):
    """Its mark stays, and says of itself that this run is over: "still runs" would have sent its reader to wait."""
    step, stopped = 0, True
    while stopped:
        two.stand(two.b)
        part = _run("browser", [A], None)
        (two.b / "kept.py").write_text(f"x = {step + 20}\n")
        stopped = _ended_at(monkeypatch, step, error, lambda: prepush.finish_check(part, passed=True))
        two.git("checkout", "-q", "kept.py", cwd=two.b)
        (path,) = prepush.LOG_DIR.glob("*.failed.json")
        assert not two.cleared(two.b), step
        said = prepush.push_answer(two.git("rev-parse", "HEAD"))
        assert ("still runs" in said) is stopped, said
        step += 1
        two.stand(two.b)
        path.unlink()
    assert step > 1
    # What it says to run answers it.
    part = _run("browser", [A], None)
    (two.b / "kept.py").write_text("x = 99\n")
    prepush.finish_check(part, passed=True)
    two.git("checkout", "-q", "kept.py", cwd=two.b)
    _run("browser", [A], True)
    assert two.cleared(two.b)


def test_whose_mark_it_is_is_told_by_its_name(monkeypatch):
    """The number of an ended process is given again; where nobody can say, the run is not said to be over."""
    mark = prepush.new_mark("ruff", [], {"commit": "c" * 40, "tree": "d" * 40})
    path, unread = prepush.failure_file(mark), {"state": ""}
    assert prepush.under_way(path, mark) is True and prepush.under_way(path, unread) is True
    with subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE) as other:
        assert prepush.under_way(prepush.failure_file({**mark, "owner": [other.pid, 1.0]}), mark) is not True  # another has the number
        other.communicate(b"\n")
    assert prepush.under_way(prepush.failure_file({**mark, "owner": [2147483646, 1.0]}), unread) is False
    assert prepush.under_way(path, {**mark, "state": "failed"}) is False
    for name in ("ruff.x.0.failed.json", "ruff.x.0.-1.000.failed.json", "ruff.x.0.99999999999-1.000.failed.json"):
        assert prepush.under_way(Path(name), unread) is None, name
    # A Linux stamp stands in the name as well.
    stamped = prepush.failure_file({**mark, "owner": [7, 1.5, "linux:0a-1b:123"]}).name
    assert prepush._OWNER.search(stamped).groups() == ("7", "1.500", "linux:0a-1b:123")
    monkeypatch.setattr(prepush, "_process_start", lambda: None)
    assert prepush.under_way(path, mark) is None and prepush.new_mark("ruff", [], mark)["owner"] == [os.getpid(), None]


def test_a_report_that_cannot_be_opened_ends_with_a_failure_beside_it(two, monkeypatch):
    two.stand(two.a)
    receipt = prepush.LOG_DIR / "report.json"
    read = Path.read_text

    def held(self, *args, **kw):
        if self == receipt:
            raise PermissionError(13, "in use", str(self))
        return read(self, *args, **kw)

    monkeypatch.setattr(prepush.time, "sleep", lambda seconds: None)
    with monkeypatch.context() as watched:
        watched.setattr(Path, "read_text", held)
        assert prepush.refusal(prepush.LOG_DIR, two.git("rev-parse", "HEAD"), "") == "the last handoff left no report this version can read"
        _run("quick-ruff", [], False)
    assert not receipt.exists()


def test_a_report_is_dropped_only_by_a_failure_on_its_own_files(two):
    two.stand(two.a)
    receipt = prepush.LOG_DIR / "report.json"
    (two.a / "stray.py").write_text("x = 1\n")
    _run("quick-tests", [U], False)
    _run("quick-ruff", [], False)
    (two.a / "stray.py").unlink()
    assert receipt.is_file() and two.cleared(two.a)
    # Control: on its own files.
    two.stand(two.a)
    _run("quick-ruff", [], False)
    assert not receipt.exists() and not two.cleared(two.a)


def test_writing_a_report_ends_no_mark(two):
    two.stand(two.a)
    for name in prepush.DEFAULT_PARTS:
        _run(name, [], False)
    marks = sorted(prepush.LOG_DIR.glob("*.failed.json"))
    assert len(marks) == len(prepush.DEFAULT_PARTS)
    for result in ("ready for CI", "failed", "blocked"):
        prepush.write_report({"candidate": prepush.candidate("origin/main")}, result=result)
        assert sorted(prepush.LOG_DIR.glob("*.failed.json")) == marks


def test_a_mark_written_by_many_runs_at_once_is_always_one_of_them_whole(tmp_path):
    mark = tmp_path / "marks" / "tests.pending.json"
    mark.parent.mkdir()
    scopes = [[f"tests/test_{n}.py"] * 200 for n in range(8)]
    failed = []

    def write(scope):
        try:
            for _ in range(5):
                prepush.write_whole(mark, {"tree": "t", "scope": scope})
        except Exception as exc:  # noqa: BLE001 - a thread's failure is told below
            failed.append(exc)

    writers = [threading.Thread(target=write, args=(scope,)) for scope in scopes]
    for writer in writers:
        writer.start()
    for writer in writers:
        writer.join()
    assert not failed and prepush.read_mark(mark)["scope"] in scopes
    assert [path.name for path in mark.parent.iterdir()] == [mark.name]


def test_the_hook_asks_about_the_checkout_pushed_from_whoevers_check_it_runs(two, tmp_path, monkeypatch):
    """Through git: B has no check of its own, and A's judges for it."""
    push = _hook(two.git, tmp_path, monkeypatch, Path(sys.executable).as_posix())
    two.stand(two.b)
    two.git("rm", "-q", "scripts/prepush.py", cwd=two.b)
    two.git("commit", "-qm", "without it", cwd=two.b)
    two.report()
    _run("browser", [A, B], False)
    two.report()
    code, said = push("HEAD:refs/heads/feature", cwd=two.b)
    assert code and "browser failed or was interrupted" in said, said
    _run("browser", [A, B], True)
    code, said = push("HEAD:refs/heads/\u0641\u0631\u0639", cwd=two.b)
    assert code == 0, said
