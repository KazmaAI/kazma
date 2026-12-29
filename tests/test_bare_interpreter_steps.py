"""A script a workflow runs before it installs anything runs on a bare Python.

CI's plan job installs nothing: checkout, setup-python, then
``python scripts/ci_shards.py plan``. A commit put ``import pytest`` at the
top of a module that command imports only for a selected pull request. The
developer's own Python has pytest, every pull request since had taken the
full plan, and so nothing showed that the next selected one would end the
plan job with ModuleNotFoundError and turn the required checks red.

So: every ``python scripts/...`` command that a job of ``.github/workflows``
runs with nothing installed is found in the workflow itself
(:func:`bare_commands`) and run here with an interpreter that has no
installed package (``-S``), on inputs like CI's (:data:`CASES`). A new such
command fails until it has a case. A command whose real work needs the
network is only started, and every import in its source, lazy ones too, must
then be the standard library's or the repository's own.

An install behind an ``if:`` is no install for a step without that same
condition: the step may run on a day the install does not.
"""

from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.append(str(ROOT / "scripts"))

import ci_delivery  # noqa: E402
import prepush  # noqa: E402

WORKFLOWS = ROOT / ".github" / "workflows"

# ── the commands a workflow runs with nothing installed ──────────────────

#: Installs for the job's own ``python``. ``uv run`` brings its environment.
_INSTALLS = re.compile(r"\bpip install\b|\buv sync\b|\buv run\b|\bsetup\.(?:sh|ps1)\b")
_ELSEWHERE = re.compile(r"\bpip install\b.*\s--(?:python|target)\b")
_CALL = re.compile(r"(?:^|\$\(|[;|&]|\bif )\s*python3?((?: -[A-Za-z]+)*) (scripts/[\w/]+\.py)\b(.*)")
_SCRIPT = re.compile(r"scripts/[\w/]+\.py")


@dataclass(frozen=True)
class Command:
    where: str
    flags: tuple[str, ...]
    script: str
    verb: str  # its first argument, when that is a word (``plan``)

    @property
    def key(self) -> str:
        return f"{self.script} {self.verb}".strip()


def _lines(run: str) -> list[str]:
    joined = run.replace("\\\n", " ")
    return [line.strip() for line in joined.splitlines() if line.strip() and not line.strip().startswith(("#", "echo "))]


def _steps(steps: list[dict], actions: Callable[[str], dict]) -> list[dict]:
    """The steps, a local action's own in its place, under its condition."""
    out: list[dict] = []
    for step in steps:
        uses = str(step.get("uses") or "")
        if uses.startswith("./") and not uses.endswith("/install-locked"):
            inner = _steps(actions(uses).get("runs", {}).get("steps") or [], actions)
            out += [{**s, "if": step.get("if") or s.get("if")} for s in inner]
        else:
            out.append(step)
    return out


def bare_commands(name: str, workflow: dict, actions: Callable[[str], dict]) -> list[Command]:
    """Every script *workflow* runs by ``python`` while nothing is installed for it."""
    found = []
    for job, body in workflow["jobs"].items():
        installed: set[str | None] = set()  # the conditions installs were made under
        for step in _steps(body.get("steps") or [], actions):
            condition = step.get("if")
            if str(step.get("uses") or "").endswith("/install-locked"):
                # ``only-groups`` installs a tool, not what Kazma's code imports.
                if not (step.get("with") or {}).get("only-groups"):
                    installed.add(condition)
                continue
            own_python = "PY=.venv/" in str(step.get("run") or "")  # the install under test's own
            for line in _lines(str(step.get("run") or "")):
                if _INSTALLS.search(line) and not _ELSEWHERE.search(line):
                    installed.add(condition)
                if installed & {None, condition} or own_python or not _SCRIPT.search(line):
                    continue
                call = _CALL.search(line)
                assert call, f"{name}: {job}: cannot read how this runs a script before an install: {line}"
                words = call[3].split()
                found.append(Command(f"{name}: {job}", tuple(call[1].split()), call[2],
                                     words[0] if words and words[0].isidentifier() else ""))
    return found


def _action(uses: str) -> dict:
    return yaml.safe_load((ROOT / uses / "action.yml").read_text(encoding="utf-8"))


def _all_bare_commands() -> list[Command]:
    return [command for path in sorted(WORKFLOWS.glob("*.yml"))
            for command in bare_commands(path.name, yaml.safe_load(path.read_text(encoding="utf-8")), _action)]


# ── a small copy of the repository, for a plan of its own ────────────────

#: A product file with tests near it: changing it alone gives a selected plan.
CHANGED = "kazma-core/kazma_core/stores/knowledge.py"
_COPIED = ("tests/e2e/test_*.py", "tests/test_changelog*.py", "tests/test_knowledge*.py", "tests/js/*.js", "scripts",
           ".github", "pyproject.toml", "README.md", "METRICS.md", "tests/fixtures/repository_metrics_collection.json",
           "kazma-cli/kazma_cli/__init__.py", "kazma-cli/kazma_cli/release_tree.py", CHANGED)


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", "-c", "core.autocrlf=false", "-c", "core.safecrlf=false", "-c", "gc.auto=0",
                           "-c", "commit.gpgsign=false", "-c", "core.hooksPath=.no-hooks",
                           "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                          cwd=repo, capture_output=True, text=True, encoding="utf-8", check=True)
    return done.stdout


@pytest.fixture(scope="module")
def checkout(tmp_path_factory) -> Path:
    """The files a plan needs, as they are here, in a repository whose last
    commit changes :data:`CHANGED`. Not every test: a plan reads them all,
    and which it picks is ``tests/test_prepush.py``'s."""
    repo = tmp_path_factory.mktemp("bare") / "repo"
    repo.mkdir()
    listed = _git(ROOT, "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", *_COPIED,
                  *sorted(prepush.MANDATORY))
    for name in filter(None, listed.split("\0")):
        if (ROOT / name).is_file():
            (repo / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, repo / name)
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    with (repo / CHANGED).open("a", encoding="utf-8", newline="\n") as stream:
        stream.write("\n# changed\n")
    _git(repo, "commit", "-qam", "a selected change")
    return repo


# ── what each command is run on ──────────────────────────────────────────


@dataclass
class Bench:
    repo: Path
    tmp: Path

    def run(self, command: Command, args: list[str], **env: str) -> subprocess.CompletedProcess[str]:
        """*command* as its workflow runs it, on a Python with no installed package."""
        for name in ("output", "summary"):
            (self.tmp / name).write_text("", encoding="utf-8")
        base = {k: v for k, v in os.environ.items()
                if k.upper() in ("PATH", "PATHEXT", "SYSTEMROOT", "COMSPEC", "TEMP", "TMP", "TMPDIR", "HOME",
                                 "USERPROFILE", "LOCALAPPDATA", "LANG")}
        return subprocess.run(
            [sys.executable, "-S", *command.flags, command.script, *args], cwd=self.repo, capture_output=True,
            text=True, encoding="utf-8", errors="replace", timeout=120,
            env={**base, "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1", "RUNNER_TEMP": str(self.tmp),
                 "GITHUB_OUTPUT": str(self.tmp / "output"), "GITHUB_STEP_SUMMARY": str(self.tmp / "summary"),
                 "GITHUB_SHA": "tested", **env})

    def event(self, payload: dict) -> str:
        (self.tmp / "event.json").write_text(json.dumps(payload), encoding="utf-8")
        return str(self.tmp / "event.json")


def _ended(done: subprocess.CompletedProcess[str], code: int = 0, says: str = "") -> list[str]:
    said = done.stdout + done.stderr
    return [] if done.returncode == code and says in said else [f"exit {done.returncode}: {said.strip()[-1500:]}"]


def _plan(bench: Bench, command: Command, *, selected: bool) -> tuple[list[str], dict]:
    base = _git(bench.repo, "rev-parse", "HEAD~1").strip()
    payload = {"pull_request": {"base": {"sha": base}, "labels": []}} if selected else {}
    done = bench.run(command, ["plan"], GITHUB_EVENT_NAME="pull_request" if selected else "push",
                     GITHUB_EVENT_PATH=bench.event(payload))
    problems = _ended(done)
    if problems:
        return [f"{'selected' if selected else 'full'} plan: {p}" for p in problems], {}
    plan = json.loads((bench.tmp / "output").read_text(encoding="utf-8").removeprefix("selection="))
    if (plan["unit"] is not None) is not selected or selected and not plan["jobs"]["postgres"]:
        return [f"not the plan this case is for: {plan['reason']}"], plan
    return [], plan


def _plans(bench: Bench, command: Command) -> list[str]:
    return _plan(bench, command, selected=False)[0] + _plan(bench, command, selected=True)[0]


def _delivery_gate(bench: Bench, command: Command) -> list[str]:
    checks = {name: {"result": "success"} for name in ci_delivery.FAST}
    return _ended(bench.run(command, ["gate"], CHECKS=json.dumps(checks), GITHUB_EVENT_NAME="pull_request"))


def _js_check(bench: Bench, command: Command) -> list[str]:
    done = bench.run(command, [min((bench.repo / "tests" / "js").glob("*.js")).as_posix()])
    return _ended(done, says="All 1 JavaScript files parse") if shutil.which("node") else _ended(done, 2, "not installed")


def _verify_metrics(bench: Bench, command: Command) -> list[str]:
    """The published figures against themselves: they agree, or a refresh is only noted."""
    return _ended(bench.run(command, ["--verify", str(bench.repo / "METRICS.md"), "--grace-days", "7"]))


def _first_start(bench: Bench, command: Command) -> list[str]:
    """The answer of a Kazma that lacks only its owner's model."""
    ready = bench.tmp / "ready.json"
    ready.write_text('{"needs_setup": ["llm_provider"], "unavailable_capabilities": ["llm_provider"]}', encoding="utf-8")
    return _ended(bench.run(command, ["503", str(ready)]), says="waiting for its owner")


def _started(*args: str, code: int = 0, says: str = "", **env: str) -> Callable[[Bench, Command], list[str]]:
    """A command whose work needs the network or a build: started only, so
    every import of its source is read as well (:func:`foreign_imports`)."""
    def case(bench: Bench, command: Command) -> list[str]:
        return (_ended(bench.run(command, list(args), **env), code, says)
                + foreign_imports(bench.repo, bench.repo / command.script))
    return case


CASES: dict[str, Callable[[Bench, Command], list[str]]] = {
    "scripts/ci_delivery.py gate": _delivery_gate,
    # Asks GitHub about main: started without its event, it stops before that.
    "scripts/ci_delivery.py report": _started("report", code=2, says="Cannot establish CI status"),
    "scripts/ci_shards.py plan": _plans,
    "scripts/check_js_syntax.py": _js_check,
    "scripts/refresh_repository.py": _verify_metrics,
    "scripts/fresh_install_ready.py": _first_start,
    # Asks GitHub for a check; a queued merge is answered without it.
    "scripts/sonar_merge.py": _started(says="already checked", GITHUB_EVENT_NAME="merge_group"),
    # Builds a package for each name.
    "scripts/pypi_reserve.py": _started("--list", says="kazma"),
    # Clones the website and opens its pull request.
    "scripts/sync_site_metrics.py": _started("--help", says="usage"),
    # Runs Inno Setup.
    "scripts/windows_installer/build.py": _started("--help", says="usage"),
}


# ── every import of a source, lazy ones too ──────────────────────────────


def foreign_imports(repo: Path, script: Path) -> list[str]:
    """Imports in *script*, and in the repository's modules it reaches, that
    are neither the standard library's nor the repository's."""
    folders = [script.parent, repo / "kazma-cli"]
    found, seen, waiting = [], set(), [script]
    while waiting:
        path = waiting.pop()
        if path in seen:
            continue
        seen.add(path)
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and not node.level:
                names = [node.module or "", *(f"{node.module}.{a.name}" for a in node.names)]
            else:
                continue
            own = [p for name in names for folder in folders
                   for p in (folder.joinpath(*name.split(".")).with_suffix(".py"),
                             folder.joinpath(*name.split("."), "__init__.py")) if p.is_file()]
            waiting += own
            if not own and names[0].split(".")[0] not in sys.stdlib_module_names:
                found.append(f"{path.relative_to(repo).as_posix()}:{node.lineno} imports {names[0]}")
    return found


# ── the gate ─────────────────────────────────────────────────────────────


def test_every_command_run_before_an_install_has_a_case():
    commands = _all_bare_commands()
    assert {c.key for c in commands} == set(CASES), (
        "a workflow runs a script before its job installs anything (or no longer does): give it a case in CASES")
    assert {"ci.yml: plan", "ci.yml: sonar-merge", "ci.yml: js-check"} <= {c.where for c in commands}


@pytest.mark.parametrize("key", sorted(CASES))
def test_it_runs_on_a_bare_interpreter(key, checkout, tmp_path):
    commands = {(c.flags, c.script): c for c in _all_bare_commands() if c.key == key}
    problems = [p for c in commands.values() for p in CASES[key](Bench(checkout, tmp_path), c)]
    assert commands and not problems, f"{key} with nothing installed:\n" + "\n".join(problems)


# ── negative controls ────────────────────────────────────────────────────


def test_control_the_interpreter_has_no_installed_package(checkout, tmp_path):
    probe = checkout / "scripts" / "zz_probe.py"
    probe.write_text("import pytest\n", encoding="utf-8")
    try:
        done = Bench(checkout, tmp_path).run(Command("", (), "scripts/zz_probe.py", ""), [])
    finally:
        probe.unlink()
    assert done.returncode and "No module named 'pytest'" in done.stderr


def test_control_an_installed_package_imported_for_the_selected_plan_is_found(checkout, tmp_path):
    """The defect itself, put back: the full plan still passes, the selected one does not."""
    suite = checkout / "scripts" / "postgres_suite.py"
    clean = suite.read_bytes()
    planted = clean.replace(b"\nimport argparse", b"\nimport pytest, argparse", 1)
    assert planted != clean
    suite.write_bytes(planted)
    try:
        command = Command("ci.yml: plan", (), "scripts/ci_shards.py", "plan")
        assert _plan(Bench(checkout, tmp_path), command, selected=False)[0] == []
        found = _plans(Bench(checkout, tmp_path), command)
    finally:
        suite.write_bytes(clean)
    assert len(found) == 1 and "selected plan" in found[0] and "No module named 'pytest'" in found[0]


def test_control_a_lazy_import_of_a_command_only_started_is_found(tmp_path):
    (tmp_path / "scripts").mkdir()
    script = tmp_path / "scripts" / "a.py"
    script.write_text("import json\nimport b\n", encoding="utf-8")
    (tmp_path / "scripts" / "b.py").write_text("def f():\n    from yaml import safe_load\n", encoding="utf-8")
    assert foreign_imports(tmp_path, script) == ["scripts/b.py:2 imports yaml"]


def _found(steps: list[dict], action: dict | None = None) -> list[str]:
    return [c.key for c in bare_commands("w", {"jobs": {"j": {"steps": steps}}}, lambda _uses: action or {})]


def test_control_the_reader_sees_what_runs_before_an_install():
    script = {"run": "set -e\nmode=$(python -I scripts/a.py plan --x) # note"}
    install = {"uses": "./.github/actions/install-locked", "with": {"extras": "test"}}
    assert _found([script, install]) == ["scripts/a.py plan"]
    assert _found([install, script]) == []
    # A tool's own group is not Kazma's dependencies.
    assert _found([{**install, "with": {"only-groups": "lint"}}, script]) == ["scripts/a.py plan"]
    # An install that may not have run.
    assert _found([{**install, "if": "a"}, script]) == ["scripts/a.py plan"]
    assert _found([{**install, "if": "a"}, {**script, "if": "b"}]) == ["scripts/a.py plan"]
    assert _found([{**install, "if": "a"}, {**script, "if": "a"}]) == []
    # An install into another environment, one in the same step, and one inside a local action.
    assert _found([{"run": "uv pip install --python other x"}, script]) == ["scripts/a.py plan"]
    assert _found([{"run": "python scripts/a.py\npip install x\npython scripts/b.py"}]) == ["scripts/a.py"]
    local = {"uses": "./.github/actions/own"}
    assert _found([local, script], {"runs": {"steps": [{"run": "pip install x"}]}}) == []
    assert _found([local], {"runs": {"steps": [script]}}) == ["scripts/a.py plan"]
    # A call it cannot read is refused, not passed over.
    with pytest.raises(AssertionError, match="cannot read"):
        _found([{"run": "timeout 60 bash -c 'x scripts/a.py'"}])
