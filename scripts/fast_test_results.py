"""Each test's outcome, on disk the moment the test ends.

pytest prints its tally and its failures when the whole run ends, so a process
that dies takes every result with it: one test over its 120 s limit cost a CI
shard the 500 s of 54 other files (2026-12-22). ``scripts/fast_test.py`` gives
each pytest process it starts :class:`ResultStream`, a pytest plugin that
writes one JSON line per event to a file of that process's own; what is in the
file when the process dies is what the process finished. :func:`read_results`
reads it back.

The lines, one key each beside its details:

* ``process``     the id of the process that writes the file: what the runner
                  holds while it looks whether a teardown is under way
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
* ``skipped``     a test that was skipped, and the marks it carries
* ``test``        a finished test (after its teardown): its other outcomes, seconds
* ``over``        pytest came to the end of its session, and its exit status

One thing it cannot know. pytest tells of a teardown when the whole of it has
ended, so when one fixture's finalizer fails and the next one ends the process,
the failure is told to nobody: no hook is given a finalizer's exception before
(pytest 9.2, ``FixtureDef.finish``). What it can know is that a teardown was
under way (:attr:`Results.in_teardown`): from the test's ``call`` line, or the
``setup`` line of one that has no call, to its ``test`` line. The runner calls
such a test unresolved, whatever a later run of it shows, because a teardown
that had found nothing looks the same.

The file is the runner's evidence, and it was found damaged once: a line in the
middle that was no line of this plugin's, with nothing left to say whose
(2026-12-24). So the plugin knows how long its file is. When the file has another
length, somebody else wrote to it or cut it, and a ``foreign`` line says between
which two of its own lines that was, and both lengths. The reader counts every
line that is the plugin's (:data:`_LINES`), and says that others are there
(:attr:`Results.damage`): each may have been one that told of a failure.

It also holds a file to the tests chosen from it (:data:`SELECT_OPTION`).
pytest is given the file, not the ids: one id it cannot find ends its run
before the first test, every other file's with it, and thousands of ids do
not fit a Windows command line.

The plugin comes to pytest as an object and its file as an option, never
through the environment: a pytest that a test starts inherits neither.
"""
from __future__ import annotations

import json
import math
import os
import time
from collections import Counter
from collections.abc import Callable, Iterable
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
_write, _now, _dumps, _fstat = os.write, time.time, json.dumps, os.fstat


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
        #: How long the file is by what was written here, and the last line, in short.
        self._size: int | None = None
        self._last = ""
        self._phases: dict[str, dict] = {}
        #: The marks of the test that runs.
        self._marks: list[str] = []
        #: The ids chosen, per file that does not run whole.
        self._chosen: dict[str, list[str]] = {}
        #: Files and classes skipped or broken at collection: told as that.
        self._not_collected: set[str] = set()

    def _line(self, **fields: object) -> None:
        # One unbuffered write: it is in the file whatever ends the process next.
        if self._fd is None:
            return
        size, said = _fstat(self._fd).st_size, " ".join(map(str, next(iter(fields.items()))))[:300]
        if self._size not in (None, size):
            found = {"foreign": {"after": self._last, "before": said, "length": size, "expected": self._size}}
            size += self._put(b"\n" + (_dumps(found) + "\n").encode("ascii"))
        self._size, self._last = size + self._put((_dumps(fields) + "\n").encode("ascii")), said

    def _put(self, data: bytes) -> int:
        left = data
        while left:
            left = left[_write(self._fd, left):]
        return len(data)

    def pytest_addoption(self, parser: pytest.Parser) -> None:
        parser.addoption(OPTION, default=None, metavar="FILE", help="write each test's outcome to FILE as it ends")
        parser.addoption(SELECT_OPTION, default=None, metavar="FILE",
                         help="FILE names, as JSON, the tests to run of each file that does not run whole")

    def pytest_configure(self, config: pytest.Config) -> None:
        path = config.getoption(OPTION)
        if path:
            flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_BINARY", 0)
            self._fd = os.open(path, flags, 0o600)
            self._size = _fstat(self._fd).st_size
            self._line(process=os.getpid())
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
        self._marks = sorted({mark.name for mark in item.iter_markers()})
        self._line(start=item.nodeid, limit=_own_limit(item), at=_now())

    def pytest_sessionfinish(self, exitstatus: int) -> None:
        self._line(over=int(exitstatus))

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        # Outcomes are named as pytest's own tally names them.
        if report.failed:
            self._line(failed=report.nodeid, outcome="failed" if report.when == "call" else "error", when=report.when,
                       error=report.longreprtext[-_ERROR_LIMIT:])
        if getattr(report, "context", None) is not None:
            return  # a subtest: its own test's report follows, and fails with it
        # An expected failure is reported as skipped: its phase ran, and failed.
        expected = report.skipped and hasattr(report, "wasxfail")
        if report.when == "setup" and not report.passed:
            self._line(setup=report.nodeid, outcome="failed" if expected else report.outcome)
        if report.when == "call":
            self._line(call=report.nodeid, outcome="failed" if expected else report.outcome)
        test = self._phases.setdefault(report.nodeid, {"outcomes": [], "seconds": 0.0})
        test["seconds"] += report.duration
        if hasattr(report, "wasxfail"):
            test["outcomes"].append("xfailed" if report.skipped else "xpassed")
        elif report.skipped or (report.passed and report.when == "call"):
            test["outcomes"].append(report.outcome)
        if report.when == "teardown":
            if "skipped" in test["outcomes"]:
                self._line(skipped=report.nodeid, marks=self._marks)
            self._line(test=report.nodeid, **self._phases.pop(report.nodeid))


@dataclass
class Results:
    """What one pytest process had finished, whether it ended well or not."""

    #: Tests per file; ``None`` until collection has ended.
    collected: dict[str, int] | None = None
    #: The process that wrote the record.
    process: int | None = None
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
    #: The tests that were skipped, with their marks, and the files and classes skipped whole.
    skipped: dict[str, list[str]] = field(default_factory=dict)
    left_out: set[str] = field(default_factory=set)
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
    #: The exit status with which pytest's session came to its end; None when it did not.
    over: int | None = None
    #: The tests that ran to their end.
    ended: set[str] = field(default_factory=set)
    #: When lines are not the plugin's, the first as evidence: the file's name,
    #: the line's number, that line and its two neighbours, how many there are
    #: (``lines``), and what the plugin noticed (``seen``).
    damage: dict | None = None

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


#: How much of a line that is not the plugin's is kept as evidence.
_EVIDENCE_BYTES = 200


def _is_count(value: object) -> bool:
    return type(value) is int and value >= 0


def _is_text(value: object) -> bool:
    return isinstance(value, str)


def _is_number(value: object) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


def _is_limit(value: object) -> bool:
    return value is None or _is_number(value)


def _is_texts(value: object) -> bool:
    return isinstance(value, list) and all(map(_is_text, value))


def _is_outcome(value: object) -> bool:
    return _is_text(value) and value in ("passed", "failed", "error", "skipped", "xfailed", "xpassed")


def _is_outcomes(value: object) -> bool:
    return isinstance(value, list) and all(map(_is_outcome, value))


def _is_per_file(value: object) -> bool:
    return isinstance(value, dict) and all(_is_text(name) and _is_count(number) for name, number in value.items())


def _is_found(value: object) -> bool:
    return (isinstance(value, dict) and value.keys() == {"after", "before", "length", "expected"}
            and _is_text(value["after"]) and _is_text(value["before"]) and _is_count(value["length"]) and _is_count(value["expected"]))


#: The plugin's lines: the kind, which comes first, and every field it has.
#: The one place that says what a line of the plugin's is.
_LINES: dict[str, dict[str, Callable[[object], bool]]] = {
    "process": {"process": _is_count},
    "collecting": {"collecting": _is_text},
    "broken": {"broken": _is_text, "error": _is_text},
    "left_out": {"left_out": _is_text},
    "deselected": {"deselected": _is_per_file},
    "missing": {"missing": _is_text},
    "gathered": {"gathered": _is_count},
    "collected": {"collected": _is_per_file},
    "start": {"start": _is_text, "limit": _is_limit, "at": _is_number},
    "failed": {"failed": _is_text, "outcome": _is_outcome, "when": _is_text, "error": _is_text},
    "setup": {"setup": _is_text, "outcome": _is_outcome},
    "call": {"call": _is_text, "outcome": _is_outcome},
    "skipped": {"skipped": _is_text, "marks": _is_texts},
    "test": {"test": _is_text, "outcomes": _is_outcomes, "seconds": _is_number},
    "over": {"over": _is_count},
    "foreign": {"foreign": _is_found},
}
#: What an unreadable line of these kinds would have said: a failure, or that the file is damaged.
_TELLS_OF_A_FAILURE = ("broken", "failed", "missing", "foreign")


def _entry(line: bytes) -> dict | None:
    """What *line* says, when it is one of the plugin's; else None."""
    try:
        entry = json.loads(line.decode("ascii"))
    except (ValueError, RecursionError):
        return None
    fields = _LINES.get(next(iter(entry), "")) if isinstance(entry, dict) else None
    return entry if fields and entry.keys() == fields.keys() and all(fits(entry[name]) for name, fits in fields.items()) else None


def _cut_off(line: bytes) -> bool:
    """Whether the last line, which has no end, is one of the plugin's that the
    process ended inside of, and tells of no failure as far as it goes. Anything
    else is damage: another's text, or a line that may have told of one."""
    kinds = [kind for kind in _LINES if (begins := f'{{"{kind}": '.encode()).startswith(line) or line.startswith(begins)]
    return bool(kinds) and not any(kind in _TELLS_OF_A_FAILURE for kind in kinds)


def read_results(path: Path) -> Results | None:
    """What *path* holds; ``None`` when its process came to nothing. Every
    line of the plugin's counts, before and after one that is not its: a
    failure that was written is a failure, and the last line says where the
    process ended. What a damaged line said nobody knows (:attr:`Results.damage`)."""
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None
    *lines, rest = raw.split(b"\n")
    results, damaged, taken = Results(), [], 0
    for number, line in enumerate([*lines, rest] if rest else lines, 1):
        entry = _entry(line)
        if entry:
            _take(results, entry)
            taken += "process" not in entry
        elif number <= len(lines) or not _cut_off(line):
            damaged.append(number)
        if entry and "foreign" in entry:
            damaged.append(number)
    if damaged:
        results.damage = _damage(path.name, [*lines, rest], damaged)
        # Somebody else's lines may be the plugin's too: each test counts once.
        results.finished_tests = Counter(map(file_of, results.ended))
    elif not taken:  # nothing but which process it was: it came to nothing
        return None
    return results


def _damage(name: str, lines: list[bytes], damaged: list[int]) -> dict:
    """The evidence of the first of the lines *damaged* (from 1)."""
    def shown(at: int) -> str | None:
        return repr(lines[at - 1][:_EVIDENCE_BYTES]) if 0 < at <= len(lines) else None

    number = damaged[0]
    seen = next((entry["foreign"] for at in damaged if (entry := _entry(lines[at - 1]))), None)
    return {"file": name, "line": number, "lines": len(damaged), "before": shown(number - 1), "bad": shown(number),
            "after": shown(number + 1), "seen": seen}


def _take(results: Results, entry: dict) -> None:
    """One line of the plugin's into *results*."""
    match next(iter(entry)):
        case "process":
            results.process = entry["process"]
        case "collecting":
            results.collecting = entry["collecting"]
        case "gathered":
            results.collecting = None
        case "broken":
            results.has_failed(entry["broken"], "error", entry["error"], "collect")
        case "left_out":
            results.count(file_of(entry["left_out"]), "skipped")
            results.left_out.add(entry["left_out"])
        case "deselected":
            for name, number_left in entry["deselected"].items():
                results.count(name, "deselected", number_left)
        case "missing":
            results.missing.append(entry["missing"])
            results.has_failed(entry["missing"], "error", "E   pytest collects no such test: renamed, or removed?", "collect")
        case "collected":
            results.collected = entry["collected"]
        case "start":
            results.running, results.limit, results.started_at = entry["start"], entry["limit"], entry["at"]
            results.in_teardown = False
        case "failed":
            results.has_failed(entry["failed"], entry["outcome"], entry["error"], entry["when"])
        case "setup":
            results.in_teardown = entry["setup"] == results.running
        case "call":
            results.calls[entry["call"]] = entry["outcome"]
            results.in_teardown = entry["call"] == results.running
        case "skipped":
            results.skipped[entry["skipped"]] = entry["marks"]
        case "test":
            name = file_of(entry["test"])
            results.running, results.in_teardown = None, False
            results.last_file = name
            results.ended.add(entry["test"])
            results.finished_tests[name] += 1
            results.seconds[name] = results.seconds.get(name, 0.0) + entry["seconds"]
            for outcome in entry["outcomes"]:
                results.came_out(entry["test"], outcome)
        case "over":
            results.over = entry["over"]
