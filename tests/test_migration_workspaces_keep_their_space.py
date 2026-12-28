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
            conn.execute("CREATE TABLE workspaces (is_active INTEGER NOT NULL DEFAULT 0, root_path TEXT NOT NULL UNIQUE, "
                         "name TEXT NOT NULL, created_at TEXT NOT NULL, id TEXT PRIMARY KEY)")
            conn.execute("INSERT INTO workspaces VALUES (1, '/old', 'Old', '2026', 'old')")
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


def _staged(tmp_path, folders: dict[str, str]) -> Path:
    staging = tmp_path / "kazma" / "kazma-data" / ".migrate-1"
    (staging / "data").mkdir(parents=True)
    with closing(sqlite3.connect(staging / "data" / "workspaces.db")) as conn:
        conn.executescript(workspaces._SCHEMA)
        conn.executemany("INSERT INTO workspaces VALUES (?, ?1, ?, '2026', 0)", folders.items())
        conn.commit()
    return staging


def _folders(staging) -> dict[str, str]:
    with closing(sqlite3.connect(staging / "data" / "workspaces.db")) as conn:
        return dict(conn.execute("SELECT id, root_path FROM workspaces"))


@pytest.mark.parametrize("in_use", [True, False], ids=["a folder in use", "none in use"])
def test_each_path_moves_once(tmp_path, in_use):
    """The new data folder may lie below a folder that moves too, and a folder
    that isn't in use moves with the data folder all the same."""
    root = (tmp_path / "kazma").as_posix()
    staging = _staged(tmp_path, {"data": f"{root}/far/down/data/projects/a", "root": f"{root}/b",
                                 "other": f"{root}/far/down/database"})
    with closing(sqlite3.connect(staging / "data" / "cron.db")) as conn:
        conn.executescript(f"CREATE TABLE cron_jobs (prompt TEXT); INSERT INTO cron_jobs VALUES ('read {root}/far/down/data/a')")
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
    assert not report.warnings and report.rows_rewritten["cron.db"] == 1, "its text moves too, by its own rule"
    rest = "/new/work" if in_use else root
    assert _folders(staging) == {"data": str(staging.parent / "projects" / "a"), "root": f"{rest}/b", "other": f"{rest}/far/down/database"}


def test_from_windows_to_linux_a_workspace_is_found(tmp_path):
    staging = _staged(tmp_path, {"in": r"C:\work\my project\api", "out": r"D:\else\where", "share": r"\\srv\data\x"})
    bundle = SimpleNamespace(manifest=SimpleNamespace(source_workspace_root=r"C:\work", source_data_dir=""))
    importer._apply_path_rewrite(staging, bundle, "/srv/data", importer.ImportReport(), lambda _line: None)
    assert _folders(staging) == {"in": "/srv/data/my project/api", "out": r"D:\else\where", "share": r"\\srv\data\x"}


@pytest.mark.parametrize(("target", "says"), [("/w", ["  no recorded folder moves"] * 2),
                                              ("D:\\", ["  would rewrite /w -> D:\\", "  rewriting paths: /w -> D:\\"])])
def test_a_folder_that_stays_is_no_move(tmp_path, target, says):
    here = str(tmp_path / "kazma-data")
    bundle = SimpleNamespace(has_file=lambda _name: False,
                             manifest=SimpleNamespace(source_workspace_root="/w", source_data_dir=here))
    lines: list[str] = []
    report = importer.ImportReport(target_workspace_root=target, target_data_dir=here)
    importer._plan_path_rewrite(bundle, report, lines.append)
    importer._apply_path_rewrite(tmp_path / "kazma-data" / ".migrate-1", bundle, target, report, lines.append)
    assert lines == says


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
