"""A move file carries every workspace, in the space it belongs to.

With Spaces on, the export asked for one space's workspaces while no space was
bound: the list was left out with a line in the log. A list that did travel
lost its spaces, so on the new machine every workspace was the owner's.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest
from kazma_core.migration import importer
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
    for who, name in ((MEMBER, "Theirs"), (OWNER, "Mine")):
        (tmp_path / name).mkdir()
        with scope.bind_scope(*who):
            store.set_active_workspace(store.create_workspace(name, str(tmp_path / name))["id"])
    root = _export_workspaces(tmp_path / "bundle" / "workspaces.db")
    assert root == str((tmp_path / "Mine").resolve()), "the owner's folder in use, not another space's"
    return tmp_path / "bundle" / "workspaces.db"


@pytest.mark.parametrize("there", ["nothing", "today's", "an old install's"])
def test_every_workspace_stays_in_its_space(moved, tmp_path, there):
    """What the target held is replaced, whatever columns its table has."""
    if there != "nothing":
        with closing(sqlite3.connect(tmp_path / "target.db")) as conn:
            conn.executescript(workspaces._SCHEMA)
            conn.execute("INSERT INTO workspaces VALUES ('old', 'Old', '/old', '2026', 1)")
            conn.commit()
    if there == "today's":
        workspaces.WorkspaceStore(str(tmp_path / "target.db"))
    for _ in range(2):  # an import that runs again changes nothing
        assert _merge_workspaces_into_settings(str(tmp_path / "target.db"), str(moved)) == 3
    target = workspaces.WorkspaceStore(str(tmp_path / "target.db"))
    assert _names(target, OWNER) == ["first", "Mine"]
    assert _names(target, MEMBER) == ["Theirs"]
    for who, name in ((MEMBER, "Theirs"), (OWNER, "Mine")):
        with scope.bind_scope(*who):
            assert target.get_active_workspace()["name"] == name


def test_with_spaces_off_the_folder_in_use_is_the_one_kazma_uses(tmp_path, monkeypatch):
    monkeypatch.setattr(workspaces, "_DEFAULT_DB", str(tmp_path / "source.db"))
    (tmp_path / "first").mkdir()
    monkeypatch.setenv("KAZMA_WORKSPACE", str(tmp_path / "first"))
    store = workspaces.WorkspaceStore()
    monkeypatch.setattr(scope, "_enforced", True)
    with scope.bind_scope(*MEMBER):
        theirs = store.create_workspace("Theirs", str(tmp_path / "theirs"))
    monkeypatch.setattr(scope, "_enforced", False)
    store.set_active_workspace(theirs["id"])
    assert _export_workspaces(tmp_path / "bundle.db") == theirs["root_path"]


@pytest.mark.parametrize("in_use", [True, False], ids=["a folder in use", "none in use"])
def test_each_path_moves_once(tmp_path, in_use):
    """The new data folder may lie below a folder that moves too, and a folder
    that isn't in use moves with the data folder all the same."""
    root = (tmp_path / "kazma").as_posix()
    staging = tmp_path / "kazma" / "kazma-data" / ".migrate-1"
    (staging / "data").mkdir(parents=True)
    with closing(sqlite3.connect(staging / "data" / "workspaces.db")) as conn:
        conn.executescript(workspaces._SCHEMA)
        for name, folder in (("data", "far/down/data/projects/a"), ("root", "b"), ("other", "far/down/database")):
            conn.execute("INSERT INTO workspaces VALUES (?, ?, ?, '2026', 0)", (name, name, f"{root}/{folder}"))
        conn.commit()
    bundle = SimpleNamespace(has_file=lambda _name: False, manifest=SimpleNamespace(
        source_workspace_root=root if in_use else "", source_data_dir=f"{root}/far/down/data"))
    plan: list[str] = []
    report = importer.ImportReport(target_workspace_root="/new/work", target_data_dir=str(staging.parent))
    importer._plan_path_rewrite(bundle, report, plan.append)
    done: list[str] = []
    importer._apply_path_rewrite(staging, bundle, "/new/work", report, done.append)
    moves = [f"{root}/far/down/data -> {staging.parent}"] + [f"{root} -> /new/work"] * in_use
    assert plan[:len(moves)] == [f"  would rewrite {move}" for move in moves]
    assert done[:len(moves)] == [f"  rewriting paths: {move}" for move in moves]
    with closing(sqlite3.connect(staging / "data" / "workspaces.db")) as conn:
        found = dict(conn.execute("SELECT id, root_path FROM workspaces"))
    rest = "/new/work" if in_use else root
    assert found == {"data": str(staging.parent / "projects" / "a"), "root": f"{rest}/b", "other": f"{rest}/far/down/database"}


def test_from_windows_to_linux_a_workspace_is_found(tmp_path):
    staging = tmp_path / "kazma-data" / ".migrate-1"
    (staging / "data").mkdir(parents=True)
    with closing(sqlite3.connect(staging / "data" / "workspaces.db")) as conn:
        conn.executescript(workspaces._SCHEMA)
        for name, folder in (("in", r"C:\work\my project\api"), ("out", r"D:\else\where"), ("share", r"\\srv\data\x")):
            conn.execute("INSERT INTO workspaces VALUES (?, ?, ?, '2026', 0)", (name, name, folder))
        conn.commit()
    bundle = SimpleNamespace(manifest=SimpleNamespace(source_workspace_root=r"C:\work", source_data_dir=""))
    importer._apply_path_rewrite(staging, bundle, "/srv/data", importer.ImportReport(), lambda _line: None)
    with closing(sqlite3.connect(staging / "data" / "workspaces.db")) as conn:
        found = dict(conn.execute("SELECT id, root_path FROM workspaces"))
    assert found == {"in": "/srv/data/my project/api", "out": r"D:\else\where", "share": r"\\srv\data\x"}


def test_a_folder_that_stays_is_no_move(tmp_path):
    here = str(tmp_path / "kazma-data")
    bundle = SimpleNamespace(manifest=SimpleNamespace(source_workspace_root="/w", source_data_dir=here))
    lines: list[str] = []
    report = importer.ImportReport(target_workspace_root="/w", target_data_dir=here)
    importer._plan_path_rewrite(bundle, report, lines.append)
    importer._apply_path_rewrite(tmp_path / "kazma-data" / ".migrate-1", bundle, "/w", report, lines.append)
    assert lines == ["  no recorded folder moves"] * 2


def test_an_older_move_file_gives_its_workspaces_to_the_owner(moved, tmp_path):
    with closing(sqlite3.connect(moved)) as conn:
        conn.executescript(  # its columns may stand in another order, too
            "ALTER TABLE workspaces DROP COLUMN space_id; CREATE TABLE old AS SELECT name, id, is_active, root_path, "
            "created_at, repo_url, owner, repo, default_branch, is_github FROM workspaces; "
            "DROP TABLE workspaces; ALTER TABLE old RENAME TO workspaces;")
    assert _merge_workspaces_into_settings(str(tmp_path / "target.db"), str(moved)) == 3
    target = workspaces.WorkspaceStore(str(tmp_path / "target.db"))
    assert _names(target, OWNER) == ["first", "Theirs", "Mine"]
    assert _names(target, MEMBER) == []
