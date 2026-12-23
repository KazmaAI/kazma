"""The pytest plugin of one process of a split file (``postgres_suite.run_split``).

Loaded by ``-p postgres_suite_part``. It is a module of its own because CI's
plan step imports ``postgres_suite`` before anything is installed, so that
module may need only the standard library. ``import pytest`` in it broke the
plan of every pull request that did not take the full one
(``tests/test_bare_interpreter_steps.py``).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import postgres_suite
import pytest

_executed: list[str] = []
_seconds: dict[str, float] = {}


def _part() -> dict[str, Any] | None:
    told = os.environ.get(postgres_suite.PART_ENV)
    return json.loads(told) if told else None


def pytest_sessionstart(session: Any) -> None:
    """Before any test or fixture: an armed part starts only on a prepared server."""
    if _part() and (problem := postgres_suite.armed_role_problem()):
        pytest.exit(f"[postgres-suite] this part did not start: {problem}", returncode=4)


def pytest_runtest_logreport(report: Any) -> None:
    if report.when == "call" and not report.skipped and not hasattr(report, "wasxfail"):
        _executed.append(report.nodeid)
        _seconds[report.nodeid] = round(report.duration, 2)


def pytest_sessionfinish(session: Any, exitstatus: int) -> None:
    part = _part()
    if part and (path := Path(part["record"])).is_file():
        record = json.loads(path.read_text(encoding="utf-8"))
        record.update(executed=_executed, seconds=_seconds)
        path.write_text(json.dumps(record), encoding="utf-8")


@pytest.hookimpl(trylast=True)  # after ``-m`` has chosen
def pytest_collection_modifyitems(config: Any, items: list) -> None:
    """Keep this part's tests, dealt in turn, and record what was dealt for
    ``postgres_suite.split_problems``."""
    part = _part()
    if part is None:
        return
    names = [item.nodeid for item in items]
    weights = {n: postgres_suite.CELL_SECONDS.get(n.rpartition("[")[2].removesuffix("]"), 12) for n in names}
    selected = set(postgres_suite.partition(names, part["of"], weights)[part["index"]])
    mine = [item for item in items if item.nodeid in selected]
    Path(part["record"]).write_text(json.dumps({"all": names, "mine": [item.nodeid for item in mine]}), encoding="utf-8")
    config.hook.pytest_deselected(items=[item for item in items if item.nodeid not in selected])
    items[:] = mine
