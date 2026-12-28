"""A move file carries every workspace, in the space it belongs to.

With Spaces on, the export asked for one space's workspaces while no space was
bound: the list was left out with a line in the log. A list that did travel
lost its spaces, so on the new machine every workspace was the owner's.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest
from kazma_core.migration.exporter import _export_workspaces
from kazma_core.migration.importer import _merge_workspaces_into_settings
from kazma_core.spaces import scope
from kazma_core.stores import workspaces

OWNER = (scope.OWNER_SPACE_ID, "owner")
MEMBER = ("s0member", "member")


def _names(store, who) -> list[str]:
    with scope.bind_scope(*who):
        return [row["name"] for row in store.list_workspaces()]


@pytest.fixture
def moved(tmp_path, monkeypatch):
    """Two spaces' workspaces, exported with no space bound."""
    monkeypatch.setattr(scope, "_enforced", True)
    monkeypatch.setattr(workspaces, "_DEFAULT_DB", str(tmp_path / "source.db"))
    (tmp_path / "first").mkdir()
    monkeypatch.setenv("KAZMA_WORKSPACE", str(tmp_path / "first"))
    store = workspaces.WorkspaceStore()
    for who, name in ((OWNER, "Mine"), (MEMBER, "Theirs")):
        (tmp_path / name).mkdir()
        with scope.bind_scope(*who):
            store.set_active_workspace(store.create_workspace(name, str(tmp_path / name))["id"])
    root = _export_workspaces(tmp_path / "bundle" / "workspaces.db")
    assert root == str((tmp_path / "Mine").resolve()), "the owner's folder in use, not another space's"
    return tmp_path / "bundle" / "workspaces.db"


def test_every_workspace_stays_in_its_space(moved, tmp_path):
    for _ in range(2):  # an import that runs again changes nothing
        assert _merge_workspaces_into_settings(str(tmp_path / "target.db"), str(moved)) == 3
    target = workspaces.WorkspaceStore(str(tmp_path / "target.db"))
    assert _names(target, OWNER) == ["first", "Mine"]
    assert _names(target, MEMBER) == ["Theirs"]
    with scope.bind_scope(*MEMBER):
        assert target.get_active_workspace()["name"] == "Theirs"


def test_an_older_move_file_gives_its_workspaces_to_the_owner(moved, tmp_path):
    with closing(sqlite3.connect(moved)) as conn:
        conn.execute("ALTER TABLE workspaces DROP COLUMN space_id")
    assert _merge_workspaces_into_settings(str(tmp_path / "target.db"), str(moved)) == 3
    target = workspaces.WorkspaceStore(str(tmp_path / "target.db"))
    assert _names(target, OWNER) == ["first", "Mine", "Theirs"]
    assert _names(target, MEMBER) == []
