"""Allowlist and API contract for system package/extra installer."""

from __future__ import annotations

from tests._module_source import module_source

from pathlib import Path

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


def test_packages_tab_catalog_lists_every_pyproject_extra():
    src = module_source(_ROOT / "kazma-ui" / "kazma_ui" / "routes_direct.py")
    missing = [extra for extra in (_pyproject_extras() - {"all"}) if f'"{extra}":' not in src]
    assert not missing, (
        f"Settings -> Packages does not show the extras {missing}: give each its title and description in "
        "EXTRA_GROUPS (kazma-ui/kazma_ui/routes_direct/system.py)")


def test_packages_tab_core_lists_every_pyproject_direct_dep():
    """The page lists what the build declares: the route reads it from
    pyproject.toml. A list in the route had to be changed with every new
    dependency."""
    from fastapi.testclient import TestClient
    from kazma_ui.app import create_app

    answer = TestClient(create_app()).get("/api/system/packages").json()
    listed = {_canonical(row["name"]) for row in answer["core"]}
    missing = [name for name in _core_dep_names() if _canonical(name) not in listed]
    assert not missing, f"GET /api/system/packages leaves out {missing} (install_requirements.base_packages)"
    assert {"kazma", "kazma-core", "kazma-ui"} <= listed


def test_a_new_dependency_is_listed_with_no_other_change(tmp_path):
    """And an extra's package, or one for another platform, is not core."""
    from kazma_core.install_requirements import base_packages

    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "kazma"\ndependencies = ["PyJWT>=2", "brand-new[fast]>=1.0", '
        '"other-os>=1; sys_platform == \'nowhere\'"]\n[project.optional-dependencies]\nocr = ["an-extra"]\n',
        encoding="utf-8")
    assert base_packages(tmp_path) == ["PyJWT", "brand-new"]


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
    src = (_ROOT / "kazma-cli" / "kazma_cli" / "update.py").read_text(
        encoding="utf-8"
    )
    missing = [extra for extra in (_pyproject_extras() - {"all"}) if f'"{extra}"' not in src]
    assert not missing, (
        f"`kazma update` does not know the extras {missing}: add each to _KNOWN_EXTRAS and, with a package "
        "it brings, to _EXTRA_MARKERS in kazma-cli/kazma_cli/update.py, so an update keeps the extras an install has")
