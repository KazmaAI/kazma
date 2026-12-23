"""Allowlist and API contract for system package/extra installer."""

from __future__ import annotations

from pathlib import Path

import pytest
from kazma_core.system.installer import ALLOWED_EXTRAS, ALLOWED_PACKAGES

_ROOT = Path(__file__).resolve().parent.parent
_PYPROJECT = _ROOT / "pyproject.toml"


def _pyproject_extras() -> set[str]:
    import tomllib

    data = tomllib.loads(_PYPROJECT.read_text(encoding="utf-8"))
    return set(data["project"]["optional-dependencies"])


def test_allowed_extras_match_pyproject_optional_set():
    """Written by hand on purpose: it is what the server may install when a
    page asks, so a new extra is allowed by a decision, not by appearing."""
    declared = _pyproject_extras()
    assert ALLOWED_EXTRAS == declared, (
        f"ALLOWED_EXTRAS in kazma-core/kazma_core/system/installer.py lacks {sorted(declared - ALLOWED_EXTRAS)} and "
        f"holds {sorted(ALLOWED_EXTRAS - declared)} that pyproject.toml has not: add or remove them there")


def test_rag_packages_allowlisted():
    assert "chromadb" in ALLOWED_PACKAGES
    assert "sentence-transformers" in ALLOWED_PACKAGES


def test_no_arbitrary_packages():
    assert "requests" not in ALLOWED_PACKAGES
    assert "evil-pkg" not in ALLOWED_PACKAGES


def _canonical(name: str) -> str:
    return name.lower().replace("_", "-")


def _core_dep_names() -> list[str]:
    import tomllib
    import re

    data = tomllib.loads(_PYPROJECT.read_text(encoding="utf-8"))
    names: list[str] = []
    for spec in data["project"]["dependencies"]:
        name = re.split(r"[\[<>=!~]", spec, maxsplit=1)[0].strip()
        names.append(name)
    return names


@pytest.fixture(scope="module")
def packages_page() -> dict:
    """What Settings -> Packages is given."""
    from fastapi.testclient import TestClient
    from kazma_ui.app import create_app

    return TestClient(create_app()).get("/api/system/packages").json()


def test_packages_tab_catalog_lists_every_pyproject_extra(packages_page):
    rows = {row["name"]: row for row in packages_page["extras"]}
    assert set(rows) == _pyproject_extras() - {"all"}
    unworded = sorted(name for name, row in rows.items() if row["title"] == name or not row["description"])
    assert not unworded, (
        f"Settings -> Packages shows the extras {unworded} by their bare names: give each its title and description "
        "in EXTRA_GROUPS (kazma-ui/kazma_ui/routes_direct/system.py)")


def _members(extra: str) -> set[str]:
    """What pyproject.toml says *extra* installs, read here on its own: the
    extras it takes in are followed until only packages are left."""
    import re
    import tomllib

    table = tomllib.loads(_PYPROJECT.read_text(encoding="utf-8"))["project"]["optional-dependencies"]
    found, todo, seen = set(), [extra], set()
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        for spec in table[name]:
            if inner := re.fullmatch(r"kazma\[([^\]]+)\]", spec):
                todo += [part.strip() for part in inner[1].split(",")]
            else:
                found.add(_canonical(re.split(r"[\[<>=!~; ]", spec, maxsplit=1)[0]))
    return found


def test_each_extra_shows_the_packages_the_build_declares(packages_page):
    """The page held its own list of each extra's packages: "dev" had no
    pytest-timeout and no virtualenv, "rag" no torch, and an extra with one of
    them missing read "Installed"."""
    for row in packages_page["extras"]:
        shown = {_canonical(p["name"]) for p in row["packages"]}
        assert shown == _members(row["name"]), row["name"]
        assert row["package_count"] == len(shown)
        assert row["installed"] is all(p["installed"] for p in row["packages"])
    dev = next(row for row in packages_page["extras"] if row["name"] == "dev")
    assert "pytest-timeout" in {p["name"] for p in dev["packages"]}


def test_packages_tab_core_lists_every_pyproject_direct_dep(packages_page):
    """The page lists what the build declares: the route reads it from
    pyproject.toml. A list in the route had to be changed with every new
    dependency."""
    listed = {_canonical(row["name"]) for row in packages_page["core"]}
    missing = [name for name in _core_dep_names() if _canonical(name) not in listed]
    assert not missing, f"GET /api/system/packages leaves out {missing} (install_requirements.declared_packages)"
    assert {"kazma", "kazma-core", "kazma-ui"} <= listed


_PLANTED = """[project]
name = "kazma"
dependencies = ["PyJWT>=2", "brand-new[fast]>=1.0", "other-os>=1; sys_platform == 'nowhere'"]
[project.optional-dependencies]
ocr = ["an-extra", "shared>=1"]
dev = ["kazma[ocr,loop]", "a-tool", "shared"]
loop = ["kazma[dev]"]
"""


def test_a_new_dependency_is_listed_with_no_other_change(tmp_path):
    """Control: planted packages are found, an extra holds those of the extras
    it takes in once each, a loop ends, and another platform's are not here."""
    from kazma_core.install_requirements import declared_packages

    (tmp_path / "pyproject.toml").write_text(_PLANTED, encoding="utf-8")
    assert declared_packages(tmp_path) == {
        "base": ["PyJWT", "brand-new"],
        "ocr": ["an-extra", "shared"],
        "dev": ["a-tool", "shared", "an-extra"],
        "loop": ["a-tool", "shared", "an-extra"],
    }


def test_an_installed_wheel_answers_the_same_from_its_metadata(tmp_path, monkeypatch):
    """Without a checkout the declaration is the installed distribution's."""
    from kazma_core import install_requirements

    info = tmp_path / "kazma-1.0.dist-info"
    info.mkdir()
    (info / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: kazma\nVersion: 1.0\nProvides-Extra: ocr\nProvides-Extra: dev\n"
        "Requires-Dist: PyJWT>=2\nRequires-Dist: an-extra; extra == 'ocr'\n"
        "Requires-Dist: kazma[ocr]; extra == 'dev'\nRequires-Dist: a-tool; extra == 'dev'\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setattr("kazma_core.paths.installed_project_root", lambda: None)
    assert install_requirements.declared_packages() == {
        "base": ["PyJWT"], "ocr": ["an-extra"], "dev": ["a-tool", "an-extra"]}


def test_every_package_the_page_may_install_is_one_the_build_declares():
    """ALLOWED_PACKAGES is written by hand on purpose: what the server may
    install by name. A name no extra declares is left over."""
    declared = {_canonical(name) for name in _core_dep_names()}.union(*(_members(e) for e in _pyproject_extras()))
    left = sorted(name for name in ALLOWED_PACKAGES if _canonical(name) not in declared)
    assert not left, f"remove {left} from ALLOWED_PACKAGES (kazma_core/system/installer.py): the build declares none of them"


def test_setup_scripts_do_not_use_removed_cli_extra():
    """kazma-cli is a wheel package; [cli] extra does not exist."""
    for rel in ("setup.ps1", "setup.sh", "run.sh"):
        text = (_ROOT / rel).read_text(encoding="utf-8")
        assert "--extra cli" not in text, rel
        assert ".[dev,cli" not in text, rel
    # The extras an install takes come from one table (2026-11-07), which
    # names no [cli] extra and holds the rag extra.
    from kazma_core.install_components import COMPONENTS

    extras = {e for c in COMPONENTS for e in c.extras}
    assert "cli" not in extras and "rag" in extras


def test_update_cli_knows_every_pyproject_extra():
    """Written by hand on purpose: a marker is the module that says the extra
    was chosen, and most extras share packages with another."""
    from kazma_cli.update import _EXTRA_MARKERS, _KNOWN_EXTRAS

    declared = _pyproject_extras() - {"all"}
    for name, held in (("_KNOWN_EXTRAS", set(_KNOWN_EXTRAS)), ("_EXTRA_MARKERS", set(_EXTRA_MARKERS))):
        assert held == declared, (
            f"{name} in kazma-cli/kazma_cli/update.py lacks {sorted(declared - held)} and holds "
            f"{sorted(held - declared)} that pyproject.toml has not: `kazma update` keeps the extras an install has "
            "only when it knows each, and a package it brings")
