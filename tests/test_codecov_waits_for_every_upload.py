"""Codecov reports a commit only once every coverage job has uploaded.

The coverage workflow uploads one report per suite, hours apart. Codecov
reported each commit as soon as the first small suite landed: 31% for a commit
whose total was 74% (2026-11-16). ``codecov.yml``'s ``after_n_builds`` must
equal the number of uploads: one for each job, and one for each part of a job
that runs in parts. One added or removed without changing it brings the partial
reports back. Its statuses stay informational: coverage
measures and never gates.
"""

from __future__ import annotations

import itertools
import re
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[1]


def _uploads(workflow: dict) -> list[str]:
    """Each job that uploads, once for every part its matrix makes of it."""
    return [
        f"{name} {part}".strip() for name, job in workflow["jobs"].items()
        if any("coverage-upload" in str(step.get("uses", "")) for step in job.get("steps", []))
        for part in itertools.product(*((job.get("strategy") or {}).get("matrix") or {}).values())
    ]


def _expected_builds(settings: dict) -> int:
    return int(settings["codecov"]["notify"]["after_n_builds"])


def test_codecov_waits_for_every_coverage_job():
    workflow = yaml.safe_load((REPO / ".github/workflows/coverage.yml").read_text(encoding="utf-8"))
    settings = yaml.safe_load((REPO / "codecov.yml").read_text(encoding="utf-8"))
    uploads = _uploads(workflow)
    assert uploads, "no coverage job uploads"
    assert _expected_builds(settings) == len(uploads), uploads


def test_control_a_job_added_without_the_count_is_caught():
    workflow = yaml.safe_load((REPO / ".github/workflows/coverage.yml").read_text(encoding="utf-8"))
    settings = yaml.safe_load((REPO / "codecov.yml").read_text(encoding="utf-8"))
    workflow["jobs"]["planted"] = {"steps": [{"uses": "./.github/actions/coverage-upload"}]}
    assert _expected_builds(settings) != len(_uploads(workflow))


def test_control_a_part_added_without_the_count_is_caught():
    workflow = yaml.safe_load((REPO / ".github/workflows/coverage.yml").read_text(encoding="utf-8"))
    settings = yaml.safe_load((REPO / "codecov.yml").read_text(encoding="utf-8"))
    workflow["jobs"]["coverage"]["strategy"]["matrix"]["part"].append(5)
    assert _expected_builds(settings) != len(_uploads(workflow))


def test_the_unit_suite_is_measured_in_parts_that_are_the_whole():
    """Each part runs its own share of the suite, and all shares together are the suite: a part
    without its number would measure everything again and be cut off as before."""
    job = yaml.safe_load((REPO / ".github/workflows/coverage.yml").read_text(encoding="utf-8"))["jobs"]["coverage"]
    parts = job["strategy"]["matrix"]["part"]
    assert parts == list(range(1, len(parts) + 1)) and len(parts) >= 4
    command = next(step["run"] for step in job["steps"] if "fast_test.py" in str(step.get("run")))
    assert re.search(r"--shard \$\{\{ matrix\.part \}\}/\$\{\{ strategy\.job-total \}\} ", command), command


def test_codecov_statuses_never_fail_a_commit():
    settings = yaml.safe_load((REPO / "codecov.yml").read_text(encoding="utf-8"))
    for kind in ("project", "patch"):
        assert settings["coverage"]["status"][kind]["default"]["informational"] is True
