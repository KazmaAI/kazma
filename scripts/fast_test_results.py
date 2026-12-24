"""Each test's outcome, on disk the moment the test ends.

pytest prints its tally and its failures when the whole run ends, so a process
that dies takes every result with it: one test over its 120 s limit cost a CI
shard the 500 s of 54 other files (2026-12-22). ``scripts/fast_test.py`` gives
each pytest process it starts :class:`ResultStream`, a pytest plugin that
writes one JSON line per event to a file of that process's own; what is in the
file when the process dies is what the process finished. :func:`read_results`
reads it back.

The lines, one key each beside its details:

* ``collecting``  a test file whose collection starts
* ``broken``      a file (or class) that could not be collected, with the error
* ``left_out``    a file skipped whole at collection
* ``deselected``  tests per file that ``-m`` left out
* ``missing``     a test that was chosen by name and that no file holds
* ``gathered``    every file is collected: what ends the process from here to
                  the first test is in none of them
* ``collected``   tests per file, once collection has ended
* ``start``       a test, its own time limit and when it started
* ``failed``      a test one phase of which failed (or a subtest of it), the
                  moment it did: what as, which phase, and the error. Its
                  teardown may end the process, and the failure stands
                  whatever comes after
* ``setup``       a test whose setup did not pass, the moment it ended: it was
                  skipped, or failed. It has no call: its teardown is next
* ``call``        a test whose call ran, the moment it ended: ``passed`` or
                  ``failed`` for what the call did, whatever its marks make of
                  it, or ``skipped`` when it skipped itself
* ``test``        a finished test (after its teardown): its other outcomes, seconds

One thing it cannot know. pytest tells of a teardown when the whole of it has
ended, so when one fixture's finalizer fails and the next one ends the process,
the failure is told to nobody: no hook is given a finalizer's exception before
(pytest 9.2, ``FixtureDef.finish``). What it can know is that a teardown was
under way (:attr:`Results.in_teardown`): from the test's ``call`` line, or the
``setup`` line of one that has no call, to its ``test`` line. The runner calls such a test unresolved, whatever a later run of
it shows, because a teardown that had found nothing looks the same.

It also holds a file to the tests chosen from it (:data:`SELECT_OPTION`).
pytest is given the file, not the ids: one id it cannot find ends its run
before the first test, every other file's with it, and thousands of ids do
not fit a Windows command line.

The plugin comes to pytest as an object and its file as an option, never
through the environment: a pytest that a test starts inherits neither.
"""
from __future__ import annotations

import json
import os
import time
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # CI's Plan job reads fast_test.py's file list, and has no pytest
    import pytest

OPTION = "--fast-test-results"
SELECT_OPTION = "--fast-test-select"

#: What is kept of one failure's text: a dead process prints no FAILURES section.
_ERROR_LIMIT = 4000

# A test may replace these; what is written between tests must not follow it.
_write, _now, _dumps = os.write, time.time, json.dumps


def file_of(nodeid: str) -> str:
    return nodeid.split("::", 1)[0]


def names_of(nodeid: str) -> list[str]:
    """Every id that chooses the test *nodeid*: its own, its function's when
    it is one case of it, and its classes'."""
    parts = nodeid.split("[", 1)[0].split("::")
    return [nodeid, *("::".join(parts[:n]) for n in range(len(parts), 1, -1))]


def _own_limit(item: pytest.Item) -> float | None:
    """The seconds pytest-timeout gives *item*: its own mark, else the option."""
    mark = item.get_closest_marker("timeout")
    value = (mark.args[0] if mark.args else mark.kwargs.get("timeout")) if mark else None
    if value is None:
        value = item.config.getoption("timeout", None)
    return float(value) if value else None


class ResultStream:
    """The pytest plugin: writes the lines, when it is given a file to write."""

    def __init__(self) -> None:
        self._fd: int | None = None
        self._phases: dict[str, dict] = {}
        #: The ids chosen, per file that does not run whole.
        self._chosen: dict[str, list[str]] = {}
        #: Files and classes skipped or broken at collection: told as that.
        self._not_collected: set[str] = set()

    def _line(self, **fields: object) -> None:
        # One unbuffered write: it is in the file whatever ends the process next.
        if self._fd is not None:
            _write(self._fd, (_dumps(fields) + "\n").encode("ascii"))

    def pytest_addoption(self, parser: pytest.Parser) -> None:
        parser.addoption(OPTION, default=None, metavar="FILE", help="write each test's outcome to FILE as it ends")
        parser.addoption(SELECT_OPTION, default=None, metavar="FILE",
                         help="FILE names, as JSON, the tests to run of each file that does not run whole")

    def pytest_configure(self, config: pytest.Config) -> None:
        path = config.getoption(OPTION)
        if path:
            flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_BINARY", 0)
            self._fd = os.open(path, flags, 0o600)
        chosen = config.getoption(SELECT_OPTION)
        if chosen:
            self._chosen = json.loads(Path(chosen).read_text(encoding="utf-8"))

    def pytest_collectstart(self, collector: pytest.Collector) -> None:
        if collector.nodeid.endswith(".py"):
            self._line(collecting=collector.nodeid)

    def pytest_collectreport(self, report: pytest.CollectReport) -> None:
        if not report.passed:
            self._not_collected.add(report.nodeid)
        if report.failed:
            self._line(broken=report.nodeid, error=report.longreprtext[-_ERROR_LIMIT:])
        elif report.skipped:
            self._line(left_out=report.nodeid)

    def pytest_collection_modifyitems(self, items: list[pytest.Item]) -> None:
        # Asked before pytest's own ``-m`` (see pytest_runtest_protocol), so a
        # chosen test that is marked slow is left out by that, not missing.
        self._line(gathered=len(items))
        if not self._chosen:
            return
        wanted = {name: set(ids) for name, ids in self._chosen.items()}
        found: set[str] = set()
        kept = []
        for item in items:
            ids = wanted.get(file_of(item.nodeid))
            by = ids.intersection(names_of(item.nodeid)) if ids is not None else ()
            found.update(by)
            if ids is None or by:
                kept.append(item)
        items[:] = kept
        for name, ids in self._chosen.items():
            for test in ids:
                if test not in found and self._not_collected.isdisjoint([name, *names_of(test)]):
                    self._line(missing=test)

    def pytest_deselected(self, items: Iterable[pytest.Item]) -> None:
        self._line(deselected=Counter(file_of(item.nodeid) for item in items))

    def pytest_collection_finish(self, session: pytest.Session) -> None:
        self._line(collected=Counter(file_of(item.nodeid) for item in session.items))

    def pytest_runtest_protocol(self, item: pytest.Item) -> None:
        # Called before pytest's own, which runs the test: plugins given to
        # pytest.main are registered after the built-in ones, and the last
        # registered is asked first.
        self._line(start=item.nodeid, limit=_own_limit(item), at=_now())

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        # Outcomes are named as pytest's own tally names them.
        if report.failed:
            self._line(failed=report.nodeid, outcome="failed" if report.when == "call" else "error", when=report.when,
                       error=report.longreprtext[-_ERROR_LIMIT:])
        if getattr(report, "context", None) is not None:
            return  # a subtest: its own test's report follows, and fails with it
        if report.when == "setup" and not report.passed:
            self._line(setup=report.nodeid, outcome=report.outcome)
        if report.when == "call":
            # An expected failure is reported as skipped: its call ran, and failed.
            expected = report.skipped and hasattr(report, "wasxfail")
            self._line(call=report.nodeid, outcome="failed" if expected else report.outcome)
        test = self._phases.setdefault(report.nodeid, {"outcomes": [], "seconds": 0.0})
        test["seconds"] += report.duration
        if hasattr(report, "wasxfail"):
            test["outcomes"].append("xfailed" if report.skipped else "xpassed")
        elif report.skipped or (report.passed and report.when == "call"):
            test["outcomes"].append(report.outcome)
        if report.when == "teardown":
            self._line(test=report.nodeid, **self._phases.pop(report.nodeid))


@dataclass
class Results:
    """What one pytest process had finished, whether it ended well or not."""

    #: Tests per file; ``None`` until collection has ended.
    collected: dict[str, int] | None = None
    #: Finished tests per file, and their outcomes as pytest's tally counts them.
    finished_tests: Counter = field(default_factory=Counter)
    outcomes: dict[str, Counter] = field(default_factory=dict)
    seconds: dict[str, float] = field(default_factory=dict)
    #: What failed (a test, or a file that could not be collected) and why:
    #: from the moment it did, whether the test ended or not.
    failed: dict[str, str] = field(default_factory=dict)
    #: What each of them, and each finished test, counts as.
    counted_as: dict[str, Counter] = field(default_factory=dict)
    #: Of each that failed, how often in which phase: ``(outcome, phase)``.
    failed_in: dict[str, Counter] = field(default_factory=dict)
    #: What the call of each test whose call ran did. The one answer to "did
    #: it run, and did it pass": an outcome's name does not say. A test marked
    #: ``xfail(run=False)`` is xfailed, and nothing of it ran.
    calls: dict[str, str] = field(default_factory=dict)
    #: Those of them that were chosen by name and exist nowhere.
    missing: list[str] = field(default_factory=list)
    #: The test that had started and not ended, its limit and when it started.
    running: str | None = None
    limit: float | None = None
    started_at: float = 0.0
    #: Whether its last phase before the teardown had been reported: its call,
    #: or a setup that did not pass (skipped or failed), after which no call
    #: comes. What was left of it is its teardown.
    in_teardown: bool = False
    #: The last file whose collection started, and the last with a finished test.
    collecting: str | None = None
    last_file: str | None = None

    def count(self, name: str, outcome: str, number: int = 1) -> None:
        self.outcomes.setdefault(name, Counter())[outcome] += number

    def came_out(self, test: str, outcome: str) -> None:
        """One outcome of *test* (or of a file that could not be collected)."""
        self.count(file_of(test), outcome)
        self.counted_as.setdefault(test, Counter())[outcome] += 1

    def has_failed(self, test: str, outcome: str, error: str, when: str) -> None:
        self.came_out(test, outcome)
        self.failed_in.setdefault(test, Counter())[outcome, when] += 1
        self.failed[test] = "\n".join(filter(None, [self.failed.get(test), error]))

    def calls_that(self, *did: str, file: str) -> set[str]:
        """The tests of *file* whose call ran and passed, or failed."""
        return {test for test, what in self.calls.items() if what in did and file_of(test) == file}

    def finished(self, name: str) -> bool:
        """Whether every test of file *name* ran to its end."""
        return self.collected is not None and self.finished_tests[name] >= self.collected.get(name, 0)

    def busy_with(self) -> str | None:
        """The file the process was in when it ended: the running test's, or
        the one being collected. ``None`` between tests and after the last."""
        if self.running:
            return file_of(self.running)
        return self.collecting if self.collected is None else None


def read_results(path: Path) -> Results | None:
    """What *path* holds; ``None`` when the process never wrote to it."""
    try:
        lines = path.read_text(encoding="ascii").splitlines()
    except FileNotFoundError:
        return None
    if not lines:
        return None
    results = Results()
    for number, line in enumerate(lines, 1):
        try:
            entry = json.loads(line)
        except ValueError:
            if number == len(lines):
                break  # the machine stopped inside the last write
            raise
        if "collecting" in entry:
            results.collecting = entry["collecting"]
        elif "gathered" in entry:
            results.collecting = None
        elif "broken" in entry:
            results.has_failed(entry["broken"], "error", entry["error"], "collect")
        elif "left_out" in entry:
            results.count(file_of(entry["left_out"]), "skipped")
        elif "deselected" in entry:
            for name, number_left in entry["deselected"].items():
                results.count(name, "deselected", number_left)
        elif "missing" in entry:
            results.missing.append(entry["missing"])
            results.has_failed(entry["missing"], "error", "E   pytest collects no such test: renamed, or removed?",
                               "collect")
        elif "collected" in entry:
            results.collected = entry["collected"]
        elif "start" in entry:
            results.running, results.limit, results.started_at = entry["start"], entry["limit"], entry["at"]
            results.in_teardown = False
        elif "failed" in entry:
            results.has_failed(entry["failed"], entry["outcome"], entry["error"], entry.get("when", "call"))
        elif "setup" in entry:
            results.in_teardown = entry["setup"] == results.running
        elif "call" in entry:
            results.calls[entry["call"]] = entry["outcome"]
            results.in_teardown = entry["call"] == results.running
        else:
            name = file_of(entry["test"])
            results.running, results.in_teardown = None, False
            results.last_file = name
            results.finished_tests[name] += 1
            results.seconds[name] = results.seconds.get(name, 0.0) + entry["seconds"]
            for outcome in entry["outcomes"]:
                results.came_out(entry["test"], outcome)
    return results
