"""What editing a file leaves outside a space's folder goes with the space
(2026-12).

A patch set keeps the files it changes as undo copies, whole, in
``file_checkpoints.db``, and every file tool writes the names and signatures
of a source file to the workspace's code index. Both are in Kazma's data
folder, not in the space's, and an erase left them: a deleted person's code
could still be read there, and their export did not name the undo copies.
Now the undo copies made in a space's own folder are its rows (counted,
exported, erased), and its folder's code index is deleted with it.

Members edit files with the real tools here, one space is erased, and every
database and file of the data folder is read for its words. Another space's
and the owner's stay. The rules of before are the controls.
"""

from __future__ import annotations

import asyncio
import json
import uuid
import zipfile
from pathlib import Path
from typing import Any

import pytest
from kazma_core.code_index import store as code_index
from kazma_core.spaces import files as space_files
from kazma_core.spaces import identity, people, space_data
from kazma_core.spaces.scope import OWNER_ACCOUNT_ID, OWNER_SPACE_ID, bind_scope
from kazma_core.workspace import binding

from tests._space_world import _where_word, own_install

pytestmark = pytest.mark.real_features


async def _edit(word: str) -> None:
    """One source file written, then patched, by the agent's own tools."""
    from tests._chat_space_cases import _registry

    async def call(name: str, **kwargs: Any) -> str:
        return str(await _registry().get_tool(name).func(**kwargs))

    said = await call("file_write", path="plans.py", content=f"def {word}():\n    return 1\n")
    assert "Wrote" in said, said
    said = await call("file_apply_patch_set", verify=False,
                      patches=[{"path": "plans.py", "old_string": "return 1", "new_string": "return 2"}])
    assert "checkpoint=" in said, said


@pytest.fixture
def edited(monkeypatch, tmp_path):
    """Two people's spaces and the owner's, each with one file edited.
    ``space -> its word``."""
    with own_install(monkeypatch, tmp_path):
        words: dict[str, str] = {}
        for name in ("ada", "bob"):
            person = people.create_person(name, "a-long-enough-password", by=OWNER_ACCOUNT_ID)
            space = person["personal_space"]
            words[space] = f"word_{name}_{uuid.uuid4().hex[:8]}"
            with bind_scope(space, person["id"]):
                asyncio.run(_edit(words[space]))
        machine = tmp_path / "machine"  # the owner's workspace, in this test's own folder
        machine.mkdir()
        monkeypatch.setattr(binding, "_WORKSPACE_ROOT", machine)
        words[OWNER_SPACE_ID] = f"word_owner_{uuid.uuid4().hex[:8]}"
        with bind_scope(OWNER_SPACE_ID, OWNER_ACCOUNT_ID):
            asyncio.run(_edit(words[OWNER_SPACE_ID]))
        yield words


def _deleted_and_erased(space: str) -> dict[str, Any]:
    entry = identity.read_registry()["spaces"][space]
    if not entry.get("account_deleted_at"):
        people.delete_person(entry["personal_of"], by=OWNER_ACCOUNT_ID)
    return space_data.erase_space(space, by=OWNER_ACCOUNT_ID)


def _outside_the_folder(word: str) -> set[str]:
    return {place.split(":", 1)[1] for place in _where_word(word) if not place.startswith("file:")}


UNDO, INDEX = "file_checkpoints:files_json", "symbols:name"


def test_the_undo_copies_and_the_index_go_with_the_space(edited) -> None:
    ada, bob, owner = edited
    assert {UNDO, INDEX} <= _outside_the_folder(edited[ada])
    _deleted_and_erased(ada)
    assert _where_word(edited[ada]) == {}
    for kept in (bob, owner):
        assert {UNDO, INDEX} <= _outside_the_folder(edited[kept]), kept
    assert "file:plans.py" in _where_word(edited[bob])


def test_they_are_counted_and_exported(edited, tmp_path: Path) -> None:
    ada, bob, _owner = edited
    assert space_data.count_space(ada)["stores"]["file_checkpoints.db"] == 1
    space_data.export_space(ada, tmp_path / "ada.zip")
    with zipfile.ZipFile(tmp_path / "ada.zip") as zipped:
        rows = zipped.read("stores/file_checkpoints.db/file_checkpoints.jsonl").decode().splitlines()
        everything = b"".join(zipped.read(name) for name in zipped.namelist()).decode("utf-8", "replace")
    assert len(rows) == 1 and edited[ada] in json.loads(rows[0])["files_json"]
    assert edited[bob] not in everything


def test_control_the_rules_of_before_leave_both(edited, monkeypatch) -> None:
    ada = next(iter(edited))
    monkeypatch.setitem(space_data.TABLE_RULES, ("file_checkpoints.db", "file_checkpoints"),
                        space_data._keep("undo copies of the host's files"))
    monkeypatch.setattr(space_data, "_erase_code_indexes", lambda _roots: None)
    _deleted_and_erased(ada)
    assert {UNDO, INDEX} <= _outside_the_folder(edited[ada])


def test_an_index_that_cannot_be_deleted_stops_the_erase(edited, monkeypatch) -> None:
    """The space stays, closed, and the erase run again finishes."""
    ada = next(iter(edited))
    real = code_index.forget_root

    def refused(_root: Path) -> bool:
        raise PermissionError("in use")

    monkeypatch.setattr(code_index, "forget_root", refused)
    with pytest.raises(space_data.SpaceDataRefused) as said:
        _deleted_and_erased(ada)
    assert said.value.code == "files_remain" and ada in identity.read_registry()["spaces"]
    monkeypatch.setattr(code_index, "forget_root", real)
    _deleted_and_erased(ada)
    assert _where_word(edited[ada]) == {}


def test_only_folders_inside_the_space_are_forgotten(edited, monkeypatch, tmp_path: Path) -> None:
    """A shared space's project folder on the machine is the admin's: its
    index is not the space's to delete."""
    ada = next(iter(edited))
    own = space_files.space_dir(ada).resolve()
    rows = [{"root_path": str(own / "files" / "app")}, {"root_path": str(tmp_path / "project")},
            {"root_path": ""}, {"root_path": str(own / ".." / "elsewhere")}]
    monkeypatch.setattr(space_data, "_settings_rows", lambda _space, _table: rows)
    assert space_data._code_index_roots(ada) == [own / "files", own / "files" / "app"]


def test_the_folder_rule_takes_the_spaces_own_part_of_the_path_only() -> None:
    import sqlite3

    space, other = "se0a5e00000a0", "se0a5e00000a01"
    [(clause, params)] = space_data._where(
        space_data.TableRule("folder", column="workspace_root"), space_data._Context(space=space))
    roots = {f"C:\\data\\spaces\\{space}\\files": True, f"/data/spaces/{space}/files": True,
             f"/moved/spaces/{space}": True, f"/data/spaces/{other}/files": False,
             f"/home/{space}/files": False, "": False, "C:\\project": False}
    with sqlite3.connect(":memory:") as conn:
        conn.execute("CREATE TABLE t (workspace_root TEXT)")
        conn.executemany("INSERT INTO t VALUES (?)", [(root,) for root in roots])
        found = {row[0] for row in conn.execute(f"SELECT workspace_root FROM t WHERE {clause}", params)}
    conn.close()
    assert found == {root for root, mine in roots.items() if mine}


# ── the gate: a store the walk does not read says how a space's part goes ─

#: Every ``host`` and ``derived`` entry of ``store_registry.SPACE_RULES`` (the
#: row walk reads neither) and what takes a space's part of it on an erase.
GOES_BY: dict[str, str] = {
    "code-index": "space_data._erase_code_indexes: the index of the space's own folder",
    "code-index/*.db": "space_data._erase_code_indexes: the index of the space's own folder",
    "workspaces.db": "a bundle's copy; the space's rows are in the settings database (_erase_settings_rows)",
    "vector.db": "each vector is its memory row's, erased with it (memory_state.db)",
    "chroma.sqlite3": "a collection per library: knowledge_lifecycle.delete_library",
    "vector_memory": "a collection per library: knowledge_lifecycle.delete_library",
    "knowledge_provenance": "a folder per library: knowledge_lifecycle.delete_library",
}


def _undeclared(rules: dict[str, Any]) -> set[str]:
    return {name for name, rule in rules.items() if rule.kind in ("host", "derived")} ^ set(GOES_BY)


def test_every_store_the_walk_skips_says_how_a_spaces_part_goes() -> None:
    from kazma_core.store_registry import SPACE_RULES, SpaceRule

    assert _undeclared(SPACE_RULES) == set(), "say in GOES_BY what an erase does with the space's part"
    planted = {**SPACE_RULES, "previews.db": SpaceRule("host", why="previews of files", today="whole")}
    assert _undeclared(planted) == {"previews.db"}  # control
