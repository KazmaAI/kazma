"""The once-a-day tests run what they say, and a red run is seen (daily-tests.yml, coverage.yml)."""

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
COVERAGE = WORKFLOW.with_name("coverage.yml")
#: The variables a step sets, by the group whose tests skip without them.
SETS = {"neo4j": {"KAZMA_TEST_NEO4J_URL", "KAZMA_TEST_NEO4J_PASSWORD", "KAZMA_TEST_NEO4J_THROWAWAY"},
        "postgres-upgrade": {"KAZMA_TEST_PG_COMPOSE_UPGRADE", "KAZMA_TEST_PG_UPGRADE_BIN"},
        "chromium": {"KAZMA_BROWSER_CGROUP_ROOT"}, "neural-ocr": {"KAZMA_OCR_MODEL_DIR"}}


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
    return found + _unreported(jobs) + _image_problems(jobs["image"])


def _unreported(jobs: dict) -> list[str]:
    """What would let a job of the workflow fail, or be cut off, with no issue."""
    report = jobs["report"]
    found = [f"{job} is not reported" for job in jobs.keys() - {"report", *report["needs"]}]
    if not report["if"].startswith("always()"):
        found.append("the report does not follow every run")
    says = report["steps"][0]["env"]["RESULT"]
    return found + [f"a {end} job reads as success" for end in ("failure", "cancelled", "skipped")
                    if f"contains(needs.*.result, '{end}') && '{end}'" not in says]


def _image_problems(job: dict) -> list[str]:
    """The main image is built, started with no key, asked, and removed whatever happened."""
    runs = [str(step.get("run") or "") for step in job["steps"]]
    whole, last = "\n".join(runs), job["steps"][-1]
    order = [whole.find(part) for part in ("docker build -t kazma:daily .", "docker run -d --name kazma-daily ", "/health/live",
                                           "/health/ready", "python3 scripts/fresh_install_ready.py", "docker rm -f kazma-daily")]
    found = [] if order == sorted(order) and order[0] >= 0 else ["the image is not built, started, asked and removed in this order"]
    if last.get("if") != "always()" or "docker rm -f kazma-daily" not in last["run"]:
        found.append("the container can stay")
    if re.search(r"secrets\.|docker (?:push|login)| (?:-e|--env|--env-file) ", yaml.safe_dump(job, width=10**6)):
        found.append("the image is pushed, or started with something of ours")
    if "--retry 60" not in whole or not job.get("timeout-minutes"):
        found.append("the wait has no limit")
    return found


def test_every_group_has_a_step_that_can_fail():
    assert _problems(_jobs()) == []
    assert not ci_reach.DAILY.keys() & ci_reach.GROUPS.keys()


def test_a_coverage_night_that_is_cut_off_is_seen():
    text = COVERAGE.read_text(encoding="utf-8")
    assert _unreported(_jobs(text)) == []
    for old, new in ((", container, durable]", ", container]"), ("    if: always()\n    runs-on", "    if: success()\n    runs-on"),
                     ("'cancelled') && 'cancelled'", "'cancelled') && 'success'")):
        assert old in text
        assert _unreported(_jobs(text.replace(old, new))) != [], new


@pytest.mark.parametrize("old,new", [
    ("ci_reach.py pywebpush", "ci_reach.py chromadb"),
    ("ci_reach.py neo4j --chunks 1", "ci_reach.py neo4j --chunks 1 || true"),
    ("        if: ${{ !cancelled() }}\n        run: python scripts/ci_reach.py pywebpush", "        run: python scripts/ci_reach.py pywebpush"),
    ('          KAZMA_TEST_PG_COMPOSE_UPGRADE: "1"\n', '          OTHER: "1"\n'),
    ("    if: always() && ", "    if: "),
    ("needs: [daily, image]", "needs: [daily]"),
    ("ci_reach.py neural-ocr", "ci_reach.py chromium"),
    ("docker run -d --name kazma-daily ", "docker run -d --name kazma-daily -e KAZMA_SECRET=x "),
    ("        if: always()\n        run: docker rm", "        run: docker rm"),
    ("docker build -t kazma:daily .", "docker pull kazma:daily"),
    ("--retry 60 ", ""),
])
def test_control_a_group_left_out_or_quiet_is_found(old, new):
    text = WORKFLOW.read_text(encoding="utf-8")
    assert old in text
    assert _problems(_jobs(text.replace(old, new))) != []


@pytest.mark.parametrize("workflow", [WORKFLOW, COVERAGE], ids=lambda path: path.stem)
@pytest.mark.parametrize("result,known,does", [
    ("success", "", []),
    ("success", "7", ["issue close 7"]),
    ("failure", "", ["issue create --title"]),
    ("failure", "7", ["issue edit 7"]),
    ("cancelled", "", ["issue create --title"]),  # past its time limit, a job ends so
    ("skipped", "7", ["issue edit 7"]),
])
def test_one_issue_says_that_they_fail_and_closes_when_they_pass(tmp_path, workflow, result, known, does):
    bash = find_bash()
    if bash is None:
        pytest.skip("no bash on this machine (CI has one)")
    asked, step = tmp_path / "asked", _jobs(workflow.read_text(encoding="utf-8"))["report"]["steps"][0]
    stub = 'gh() { if [ "$1" = api ]; then printf %s "$KNOWN"; else echo "$*" >> "$ASKED"; fi; }\n'
    done = subprocess.run([bash, "-c", stub + step["run"]], capture_output=True, text=True, timeout=60,
                          env={"PATH": "/usr/bin:/bin", "KNOWN": known, "ASKED": asked.as_posix(), "RESULT": result,
                               "GH_REPO": "o/r", "RUN": "https://run", "TITLE": step["env"]["TITLE"]})
    assert done.returncode == 0, done.stderr
    said = asked.read_text(encoding="utf-8").splitlines() if asked.exists() else []
    assert [line[:len(want)] for line, want in zip(said, does, strict=True)] == does
