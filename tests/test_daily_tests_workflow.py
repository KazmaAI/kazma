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
#: What the install must name for a group's package to be there.
INSTALLS = {"chromadb": "--group daily", "neo4j": "--extra neo4j", "pywebpush": "--extra push", "postgres-upgrade": "--extra postgres",
            "bandit": "--group scan", "temporal": "--extra durable", "chromium": "--extra web", "neural-ocr": "--extra ocr",
            "sandbox-image": ""}


def _jobs(text: str | None = None) -> dict:
    return yaml.safe_load(text or WORKFLOW.read_text(encoding="utf-8"))["jobs"]


def _go_on(jobs: dict) -> list[str]:
    """The jobs and steps that pass although they failed: only a suite that coverage measures may."""
    return [f"{name} goes on after a failure" for name, job in jobs.items()
            if any("continue-on-error" in part and "coverage run" not in str(part.get("run")) for part in (job, *job["steps"]))]


def _quiet(step: dict) -> bool:
    """Whether a command of *step* can fail and the step still pass."""
    run = re.sub(r"^\s*#.*$", "", str(step.get("run") or ""), flags=re.M).strip()
    unheard = ("\n" in run or "|" in run) and not run.startswith("set -euo pipefail\n")
    return bool(step.get("continue-on-error") or unheard or re.search(r"\|\||;|&$|\bset \+|\bexit 0\b", run, re.M))


def _problems(jobs: dict) -> list[str]:
    """What would let a group of the daily tests go unrun and unsaid."""
    whole = jobs["daily"]["steps"]
    steps = {match[1]: step for step in whole if (match := re.search(r"scripts/ci_reach\.py (\S+)", str(step.get("run"))))}
    ahead = whole.index(next(iter(steps.values()))) + 1  # the groups after the first do not wait for it to pass
    held = {"daily": [None] * ahead + ["${{ !cancelled() }}"] * (len(whole) - ahead), "image": [None] * 4 + ["failure()", "always()"]}
    found = [f"the {name} job or a step of it runs under another condition" for name, conditions in held.items()
             if {"if", "needs", "continue-on-error"} & jobs[name].keys() or [step.get("if") for step in jobs[name]["steps"]] != conditions]
    found += [f"{group} has no step" for group in ci_reach.DAILY.keys() - steps.keys()]
    install = next(step["run"] for step in whole if "uv sync " in str(step.get("run"))) + " "
    found += [f"{group}'s package is not installed" for group in ci_reach.DAILY if f"{INSTALLS[group]} " not in install]
    for group, step in steps.items():
        if _quiet(step):
            found.append(f"{group} can fail quietly")
        if missing := {name for name in SETS.get(group, ()) if name not in {*step.get("env", {})} and f"{name}=" not in step["run"]}:
            found.append(f"{group} lacks {sorted(missing)}")
    return found + _go_on(jobs) + _unreported(jobs) + _image_problems(jobs["image"])


def _unreported(jobs: dict) -> list[str]:
    """What would let a job of the workflow fail, or be cut off, with no issue."""
    report = jobs["report"]
    found = [f"{job} is not reported" for job in jobs.keys() - {"report", *report["needs"]}]
    if report["if"] != "always() && github.ref == 'refs/heads/main'" or "if" in report["steps"][0]:
        found.append("the report does not follow every run of main, and only main's")
    says = report["steps"][0]["env"]["RESULT"]
    return found + [f"a {end} job reads as success" for end in ("failure", "cancelled", "skipped")
                    if f"contains(needs.*.result, '{end}') && '{end}'" not in says]


def _image_problems(job: dict) -> list[str]:
    """The main image is built, started with no key, asked, and removed whatever happened."""
    whole = "\n".join(str(step.get("run") or "") for step in job["steps"])
    order = [whole.find(part) for part in ("docker build -t kazma:daily .", "docker run -d --name kazma-daily ", "/health/live",
                                           "/health/ready", "python3 scripts/fresh_install_ready.py", "docker rm -f kazma-daily")]
    found = [] if order == sorted(order) and order[0] >= 0 else ["the image is not built, started, asked and removed in this order"]
    if re.search(r"secrets\.|docker (?:push|login)| (?:-e|--env|--env-file) ", yaml.safe_dump(job, width=10**6)):
        found.append("the image is pushed, or started with something of ours")
    if "--max-time 10 --retry 200 --retry-delay 5 --retry-max-time 585 " not in whole or not job.get("timeout-minutes"):
        found.append("the wait has no limit")
    return found + [f"{step.get('name') or step['uses']} can fail quietly" for step in job["steps"] if _quiet(step)]


def test_every_group_has_a_step_that_can_fail():
    assert _problems(_jobs()) == []
    assert not ci_reach.DAILY.keys() & ci_reach.GROUPS.keys()


def test_a_coverage_night_that_is_cut_off_is_seen():
    text = COVERAGE.read_text(encoding="utf-8")
    assert _go_on(_jobs(text)) + _unreported(_jobs(text)) == []
    for step in ("      - uses: ./.github/actions/coverage-setup\n", "      - uses: ./.github/actions/coverage-upload\n",
                 "      - name: Keep the one issue"):
        assert _go_on(_jobs(text.replace(step, "      - continue-on-error: true\n" + step.replace("- ", "  ")))) != [], step
    upload = yaml.safe_load((ROOT / ".github/actions/coverage-upload/action.yml").read_text(encoding="utf-8"))["runs"]["steps"][-1]
    assert upload["with"]["fail_ci_if_error"] is True, "a lost upload would read as success"
    for old, new in ((", container, durable]", ", container]"), ("if: always() && github", "if: github"),
                     ("    if: always() && github.ref == 'refs/heads/main'\n", "    if: always()\n"),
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
    ("--retry-max-time 585 ", ""),
    ("--extra web ", ""),
    ('"$RUNNER_TEMP/ready.json"\n      - name: What', '"$RUNNER_TEMP/ready.json" || true\n      - name: What'),
    ("run: docker build -t kazma:daily .", "run: docker build -t kazma:daily . | tail"),
    ("        run: docker build -t kazma:daily .", "        if: false\n        run: docker build -t kazma:daily ."),
    ("        run: python scripts/ci_reach.py chromadb", "        if: false\n        run: python scripts/ci_reach.py chromadb"),
    ("  daily:\n", "  daily:\n    if: false\n"),
    ("  image:\n", "  image:\n    if: false\n"),
    ("      - name: Keep the one issue", "      - if: false\n        name: Keep the one issue"),
    ("      - name: Keep the one issue", "      - continue-on-error: true\n        name: Keep the one issue"),
    ("      - name: Build the image", "      - continue-on-error: true\n        name: Build the image"),
    ("      - uses: ./.github/actions/docker-hub-mirror", "      - continue-on-error: true\n        uses: ./.github/actions/docker-hub-mirror"),
    ("  report:\n", "  report:\n    continue-on-error: true\n"),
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
    step = _jobs(workflow.read_text(encoding="utf-8"))["report"]["steps"][0]
    said = _report(tmp_path / "asked", step["run"], result, known, step["env"]["TITLE"])
    assert [line[:len(want)] for line, want in zip(said, does, strict=True)] == does


#: The open issue of this workflow's own title that GitHub's bot wrote, and no other.
_LOOKUP = ("api repos/o/r/issues?state=open&creator=github-actions%5Bbot%5D&per_page=100 "
           "--jq [.[] | select(.title == env.TITLE)][0].number // empty")


def _report(asked: Path, script: str, result: str, known: str, title: str) -> list[str]:
    """What the report asks ``gh`` to do, where the right question finds the issue *known*."""
    bash = find_bash() or pytest.skip("no bash on this machine (CI has one)")
    stub = 'gh() { if [ "$1" != api ]; then echo "$*" >> "$ASKED"; elif [ "$*" = "$LOOKUP" ]; then printf %s "$KNOWN"; fi; }\n'
    done = subprocess.run([bash, "-c", stub + script], capture_output=True, text=True, timeout=60,
                          env={"PATH": "/usr/bin:/bin", "KNOWN": known, "ASKED": asked.as_posix(), "RESULT": result,
                               "LOOKUP": _LOOKUP, "GH_REPO": "o/r", "RUN": "https://run", "TITLE": title})
    assert done.returncode == 0, done.stderr
    return asked.read_text(encoding="utf-8").splitlines() if asked.exists() else []


@pytest.mark.parametrize("old,new", [("state=open", "state=all"), ("&creator=github-actions%5Bbot%5D", ""),
                                     ("select(.title == env.TITLE)", "select(true)")])
def test_control_another_question_finds_no_issue(tmp_path, old, new):
    script = _jobs()["report"]["steps"][0]["run"]
    assert old in script
    assert _report(tmp_path / "asked", script.replace(old, new), "failure", "7", "T")[0].startswith("issue create")
