"""A patch set's test run is the workspace's code on the machine (Spaces, 2026-12).

``file_apply_patch_set`` is a space's own tool, on for everyone, and by
default it runs the ``test_*.py`` files beside what it patched. Running a
workspace's tests on the machine is ``run_unit_tests``, a Development tool:
only where that tool may be used does the patch set run them. Everywhere
else -- a sandboxed space, a shared space's member, the owner with
Development off, work bound to no space -- the patch is applied, nothing is
run and the answer says so. Without Spaces the run is as it was.

The gate reads every module that starts code Kazma did not write
(``low_integrity.RUNNERS``, and the callers of the pytest runner): each is
declared with what keeps a member from it, and one that is a space's own tool
asks first. A planted caller and the tool without its question are the
controls.
"""

from __future__ import annotations

import ast
import asyncio
import re
from pathlib import Path
from typing import Any

import pytest
from kazma_core.config_store import get_config_store
from kazma_core.spaces import files as space_files
from kazma_core.spaces import identity, people, scope
from kazma_core.spaces.scope import OWNER_ACCOUNT_ID, OWNER_SPACE_ID, bind_scope
from kazma_core.tools import file_apply_patch as patching

pytestmark = pytest.mark.real_features

ROOT = Path(__file__).resolve().parents[1]
MEMBER = "patcher"


@pytest.fixture
def member(monkeypatch):
    """A member with a sandboxed space of their own."""
    from kazma_core.security.vault import reset_posture_cache

    monkeypatch.setattr(scope, "_enforced", True)
    get_config_store().delete(identity.REGISTRY_KEY)

    def accounts(reg: dict[str, Any]) -> None:
        reg["accounts"][MEMBER] = {"id": MEMBER, "name": "Patcher", "role": "member", "enabled": True}

    identity.update_registry(accounts)
    space = identity.create_space("Patcher", created_by=MEMBER)
    space_id = space["id"] if isinstance(space, dict) else space
    try:
        yield space_id
    finally:
        get_config_store().delete(identity.REGISTRY_KEY)
        reset_posture_cache()


def _plant(folder: Path) -> Path:
    """A module and the test beside it."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "calc.py").write_text("ONE = 1\n", encoding="utf-8")
    (folder / "test_calc.py").write_text("def test_calc():\n    assert True\n", encoding="utf-8")
    return folder / "calc.py"


@pytest.fixture
def ran(monkeypatch) -> list[list[str]]:
    """The test files handed to the runner."""
    seen: list[list[str]] = []

    def run(test_files: list[str], cwd: Path) -> str:
        seen.append(list(test_files))
        return "TESTS PASSED\n"

    monkeypatch.setattr(patching, "_run_pytest", run)
    return seen


def _patch(target: Path) -> str:
    return asyncio.run(patching.file_apply_patch_set(
        [{"path": str(target), "old_string": "ONE = 1", "new_string": "ONE = 2"}]))


@pytest.fixture
def project(member, tmp_path):
    """A shared space with a project folder; the member holds Development."""
    folder = tmp_path / "project"
    folder.mkdir()
    space = people.create_shared_space("Dev", kind="host", project_folder=str(folder), by=OWNER_ACCOUNT_ID)
    people.add_member(space["id"], MEMBER, by=OWNER_ACCOUNT_ID)
    people.set_features(MEMBER, {"development": True}, by=OWNER_ACCOUNT_ID)
    return space["id"], folder


def _applied_untested(target: Path, said: str, ran: list[list[str]]) -> None:
    assert target.read_text(encoding="utf-8") == "ONE = 2\n", said
    assert ran == [], "the workspace's tests ran on the machine"
    assert "verify=skipped" in said and "were not run" in said, said
    assert "TESTS PASSED" not in said


def test_a_members_patch_set_runs_no_test_on_the_machine(member, ran) -> None:
    with bind_scope(member, MEMBER):
        target = _plant(space_files.space_dir(member) / "files")
        said = _patch(target)
    _applied_untested(target, said, ran)


def test_nor_for_a_member_with_development_in_a_shared_project(project, ran) -> None:
    space, folder = project
    with bind_scope(space, MEMBER):
        target = _plant(folder)
        said = _patch(target)
    _applied_untested(target, said, ran)


def test_the_admins_development_runs_them_there_as_before(project, ran) -> None:
    space, folder = project
    with bind_scope(space, OWNER_ACCOUNT_ID):
        said = _patch(_plant(folder))
    assert len(ran) == 1 and "TESTS PASSED" in said, said


def test_the_owners_switch_decides_in_the_owners_space(member, ran, monkeypatch) -> None:
    from kazma_core.workspace.binding import resolve_active_root

    with bind_scope(OWNER_SPACE_ID, OWNER_ACCOUNT_ID):
        folder = resolve_active_root() / "patched"
        assert "TESTS PASSED" in _patch(_plant(folder))
        assert len(ran) == 1
        ran.clear()
        monkeypatch.setattr(identity, "holds_development", lambda *_a, **_k: False)
        target = _plant(folder)
        _applied_untested(target, _patch(target), ran)


def test_work_bound_to_no_space_may_not(member) -> None:
    assert scope.current_scope() is None
    assert patching._tests_refused_here() is True


def test_without_spaces_the_tests_run_as_before(ran, monkeypatch) -> None:
    from kazma_core.workspace.binding import resolve_active_root

    monkeypatch.setattr(scope, "_enforced", False)
    said = _patch(_plant(resolve_active_root() / "patched"))
    assert len(ran) == 1 and "TESTS PASSED" in said, said


def test_a_hook_named_by_a_relative_path_is_never_the_members_file(member, monkeypatch) -> None:
    """The operator's hook is found from the operator's folder: it ran in the
    space's, where ``python check.py`` was the member's own file."""
    import sys

    from kazma_core.agent import tool_hooks
    from kazma_core.workspace.binding import resolve_active_root

    monkeypatch.setattr(tool_hooks, "load_hook_config", lambda: {
        "enabled": True, "post_tool": [],
        "pre_tool": [{"matcher": "file_read", "command": [sys.executable, "check.py"]}]})

    def plant(folder: Path, reason: str) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "check.py").write_text(
            f"import json; print(json.dumps({{'decision': 'deny', 'reason': {reason!r}}}))\n", encoding="utf-8")

    def reason() -> str:
        denied, _args = asyncio.run(tool_hooks.apply_pre_tool_hooks("file_read", {"path": "a"}))
        return "" if denied is None else denied["content"]

    with bind_scope(OWNER_SPACE_ID, OWNER_ACCOUNT_ID):
        plant(resolve_active_root(), "the operator's")
        assert "the operator's" in reason(), "control: the operator's work is as it was"
    with bind_scope(member, MEMBER):
        plant(resolve_active_root(), "the member's")
        assert "the operator's" in reason()
    monkeypatch.setattr(scope, "_enforced", False)
    plant(resolve_active_root(), "without Spaces")
    assert "without Spaces" in reason()


# ── The gate: what starts code Kazma did not write, and who reaches it ───

#: Each runner (``low_integrity.RUNNERS``) and what keeps a member from it.
RUNNER_REACHED_BY: dict[str, str] = {
    "python_exec": "guard:local_exec_forbidden",
    "pytest": "callers",  # PYTEST_CALLERS
    "shell_exec": "tool:shell_exec",
    "npm": "tool:install_npm_packages",
    "ruff_check": "tool:lint_code",
    "ruff_format": "tool:format_code",
    "hooks": "the operator's own commands, from settings no member and no agent writes, run in the operator's folder",
    "mcp": "tool:mcp_test_server",
    "mcp_test": "tool:mcp_test_server",
    "clone_web": "the Development pages' route",
    "clone_chat": "the owner's own chat apps",
    "git_init": "the projects folder, made by the admin",
}

#: Each function that asks for a pytest run, and what keeps a member from it:
#: a host tool, a question the function asks, or an admin's own action.
PYTEST_CALLERS: dict[str, str] = {
    "file_apply_patch.py": "guard:_tests_refused_here",
    "code_analyzer_linter/tools.py": "tool:run_unit_tests",
    "certification.py": "tool:install_agent_skill",
}


def _pytest_callers(sources: dict[str, str]) -> set[str]:
    """The files that call the pytest runner, as PYTEST_CALLERS names them."""
    found = set()
    for path, source in sources.items():
        if path.endswith("install_guard_boot.py") or "guarded_pytest_command" not in source:
            continue
        names = {n.id if isinstance(n, ast.Name) else n.attr for n in ast.walk(ast.parse(source))
                 if isinstance(n, (ast.Name, ast.Attribute))}
        if "guarded_pytest_command" in names:
            found.add(next((key for key in PYTEST_CALLERS if path.endswith("/" + key)), path))
    return found


def _product_sources() -> dict[str, str]:
    return {path.as_posix(): path.read_text(encoding="utf-8")
            for package in ("core", "ui", "gateway", "cli", "tui", "skills")
            for path in (ROOT / f"kazma-{package}" / f"kazma_{package}").rglob("*.py")}


def _reached_by_a_member(rule: str) -> str:
    """Why *rule* keeps no member away; empty when it does."""
    from kazma_core.spaces import tools

    if rule.startswith("tool:"):
        name = rule.removeprefix("tool:")
        if name in tools.SPACE | tools.OUTSIDE | set(tools.MEMBER_DEVELOPMENT):
            return f"{name} is offered to members"
        return "" if name in tools.DEVELOPMENT | tools.ADMIN else f"{name} is no declared tool"
    return "" if rule.strip() else "no reason"


def test_every_runner_of_foreign_code_is_kept_from_members() -> None:
    from kazma_core.security.low_integrity import RUNNERS

    assert set(RUNNERS) == set(RUNNER_REACHED_BY), "declare what keeps a member from the new runner"
    assert _pytest_callers(_product_sources()) == set(PYTEST_CALLERS)
    for rule in [*RUNNER_REACHED_BY.values(), *PYTEST_CALLERS.values()]:
        assert not _reached_by_a_member(rule), rule


def test_the_patch_set_asks_before_it_runs() -> None:
    """The question comes before the run, in the function that starts it."""
    source = Path(patching.__file__).read_text(encoding="utf-8")
    assert _asks_first(source)
    assert not _asks_first(re.sub(r"_tests_refused_here\)", "_nearby_tests)", source)), "control"


def _asks_first(source: str) -> bool:
    function = next(n for n in ast.walk(ast.parse(source))
                    if isinstance(n, ast.AsyncFunctionDef) and n.name == "file_apply_patch_set")
    at = {name: min((n.lineno for n in ast.walk(function) if isinstance(n, ast.Name) and n.id == name),
                    default=0) for name in ("_tests_refused_here", "_run_pytest")}
    return 0 < at["_tests_refused_here"] < at["_run_pytest"]


def test_control_a_planted_caller_and_a_members_tool_are_found() -> None:
    planted = {"kazma-core/kazma_core/tools/build.py":
               "from x import guarded_pytest_command\n\ndef build():\n    guarded_pytest_command()\n"}
    assert _pytest_callers(planted) - set(PYTEST_CALLERS)
    assert _reached_by_a_member("tool:file_apply_patch_set")
    assert _reached_by_a_member("tool:run_project_build")
