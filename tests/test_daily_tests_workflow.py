"""The once-a-day tests run what they say, and a red run is seen (daily-tests.yml)."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest
import yaml

from scripts import ci_reach
from tests._bash import find_bash

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "daily-tests.yml"
#: The variables a step sets, by the group whose tests skip without them.
SETS = {"neo4j": {"KAZMA_TEST_NEO4J_URL", "KAZMA_TEST_NEO4J_PASSWORD", "KAZMA_TEST_NEO4J_THROWAWAY"},
        "postgres-upgrade": {"KAZMA_TEST_PG_COMPOSE_UPGRADE", "KAZMA_TEST_PG_UPGRADE_BIN"}}


def _jobs(text: str | None = None) -> dict:
    return yaml.safe_load(text or WORKFLOW.read_text(encoding="utf-8"))["jobs"]


def _problems(jobs: dict) -> list[str]:
    """What would let a group of the daily tests go unrun and unsaid."""
    found, first = [], True
    steps = {match[1]: step for step in jobs["daily"]["steps"]
             if (match := re.search(r"scripts/ci_reach\.py (\S+)", str(step.get("run"))))}
    found += [f"{group} has no step" for group in ci_reach.DAILY.keys() - steps.keys()]
    for group, step in steps.items():
        if step.get("continue-on-error") or "||" in step["run"]:
            found.append(f"{group} can fail quietly")
        if not first and step.get("if") != "${{ !cancelled() }}":
            found.append(f"{group} waits for the groups before it to pass")
        if missing := {name for name in SETS.get(group, ()) if name not in {*step.get("env", {})} and f"{name}=" not in step["run"]}:
            found.append(f"{group} lacks {sorted(missing)}")
        first = False
    if jobs["report"]["needs"] != ["daily"] or not jobs["report"]["if"].startswith("always()"):
        found.append("the report does not follow every run")
    return found


def test_every_group_has_a_step_that_can_fail():
    assert _problems(_jobs()) == []
    assert not ci_reach.DAILY.keys() & ci_reach.GROUPS.keys()


@pytest.mark.parametrize("old,new", [
    ("ci_reach.py pywebpush", "ci_reach.py chromadb"),
    ("ci_reach.py neo4j --chunks 1", "ci_reach.py neo4j --chunks 1 || true"),
    ("        if: ${{ !cancelled() }}\n        run: python scripts/ci_reach.py pywebpush", "        run: python scripts/ci_reach.py pywebpush"),
    ('          KAZMA_TEST_PG_COMPOSE_UPGRADE: "1"\n', '          OTHER: "1"\n'),
    ("    if: always() && ", "    if: "),
])
def test_control_a_group_left_out_or_quiet_is_found(old, new):
    text = WORKFLOW.read_text(encoding="utf-8")
    assert old in text
    assert _problems(_jobs(text.replace(old, new))) != []


@pytest.mark.parametrize("result,known,does", [
    ("success", "", []),
    ("success", "7", ["issue close 7"]),
    ("failure", "", ["issue create --title"]),
    ("failure", "7", ["issue edit 7"]),
    ("cancelled", "", ["issue create --title"]),  # past its time limit, a job ends so
    ("skipped", "7", ["issue edit 7"]),
])
def test_one_issue_says_that_they_fail_and_closes_when_they_pass(tmp_path, result, known, does):
    bash = find_bash()
    if bash is None:
        pytest.skip("no bash on this machine (CI has one)")
    asked = tmp_path / "asked"
    stub = 'gh() { if [ "$1" = api ]; then printf %s "$KNOWN"; else echo "$*" >> "$ASKED"; fi; }\n'
    done = subprocess.run([bash, "-c", stub + _jobs()["report"]["steps"][0]["run"]], capture_output=True, text=True, timeout=60,
                          env={"PATH": "/usr/bin:/bin", "KNOWN": known, "ASKED": asked.as_posix(), "RESULT": result,
                               "GH_REPO": "o/r", "RUN": "https://run", "TITLE": "The daily tests are failing"})
    assert done.returncode == 0, done.stderr
    said = asked.read_text(encoding="utf-8").splitlines() if asked.exists() else []
    assert [line[:len(want)] for line, want in zip(said, does, strict=True)] == does
