"""``POST /api/workspaces/delete``, the one button that deletes a project from the disk for good.

A mistake here costs the owner work no undo brings back: the wrong folder goes, or a folder that holds
another project, or what a link in the project leads to. Until 2026-12-25 no test entered the route.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from kazma_core import store_registry
from kazma_core.config_store import get_config_store
from kazma_core.stores import workspaces as ws_mod
from kazma_core.workspace.binding import default_sandbox_root, resolve_active_root
from kazma_gateway.routers.workspaces import create_workspaces_router

from tests._secured_app import SECRET, call, secured_app
from tests.test_projects_folder import _junction

DELETE = "/api/workspaces/delete"


def _project(folder: Path) -> Path:
    (folder / "src").mkdir(parents=True)
    (folder / "src" / "work.txt").write_text(folder.name, encoding="utf-8")
    return folder


def _whole(folder: Path) -> bool:
    return (folder / "src" / "work.txt").read_text(encoding="utf-8") == folder.name


@pytest.fixture
def desk(tmp_path, monkeypatch):
    """The real route over a workspace store, a home and a projects folder of the test's own."""
    tmp = tmp_path.resolve()
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp / "home"))
    monkeypatch.setenv("KAZMA_WORKSPACE_HOME", str(tmp / "allowed" / "projects"))
    monkeypatch.setenv("KAZMA_WORKSPACE_ROOT", str(tmp / "allowed"))
    monkeypatch.delenv("KAZMA_CLONE_DIR", raising=False)
    (tmp / "home").mkdir()
    (tmp / "allowed" / "projects").mkdir(parents=True)
    store = ws_mod.WorkspaceStore(str(tmp / "workspaces.db"))
    ws_mod.set_workspace_store(store)
    for seeded in store.list_workspaces():
        store.delete_workspace(seeded["id"])
    app = FastAPI()
    app.include_router(create_workspaces_router())
    client = TestClient(app)
    def delete(row: dict, files: bool = True):
        return client.post(DELETE, json={"workspace_id": row["id"], **({"delete_files": True} if files else {})})
    yield SimpleNamespace(tmp=tmp, projects=tmp / "allowed" / "projects", store=store, delete=delete,
                          add=lambda folder: store.create_workspace(folder.name, str(folder)))
    store.close()


def test_deleting_with_files_takes_that_folder_and_nothing_else(desk) -> None:
    """Git marks its own files read-only, so a clone holds some; a link in the project leads to a folder that is
    not the project's: the link goes, what it leads to stays."""
    alpha, beside, elsewhere = (_project(desk.projects / "alpha"), _project(desk.projects / "alpha-2"),
                                _project(desk.tmp / "elsewhere"))
    packed = alpha / ".git" / "objects" / "pack"
    packed.mkdir(parents=True)
    (packed / "a.pack").write_bytes(b"history")
    (packed / "a.pack").chmod(stat.S_IREAD)
    _junction(alpha / "shared", elsewhere)
    left = [desk.add(beside)["id"], desk.add(alpha / "not there any more")["id"]]
    answer = desk.delete(desk.add(alpha))
    assert answer.status_code == 200, answer.text
    assert answer.json()["files_deleted"] is True and not alpha.exists()
    assert _whole(beside) and _whole(elsewhere)
    assert [row["id"] for row in desk.store.list_workspaces()] == left


def test_without_the_second_yes_the_files_stay(desk) -> None:
    """The page asks twice: off the list, then off the disk. Only the first yes was given."""
    alpha = _project(desk.projects / "alpha")
    row = desk.add(alpha)
    answer = desk.delete(row, files=False)
    assert answer.status_code == 200 and answer.json()["files_deleted"] is False
    assert _whole(alpha) and desk.store.get_workspace(row["id"]) is None


def test_deleting_the_active_workspace_moves_kazma_to_one_that_is_there(desk) -> None:
    """Else every file tool goes on in a folder that is gone. The last one gone: Kazma's own empty sandbox."""
    alpha, beta = _project(desk.projects / "alpha"), _project(desk.projects / "beta")
    second, first = desk.add(beta), desk.add(alpha)
    assert desk.store.set_active_workspace(first["id"]) and resolve_active_root() == alpha
    answer = desk.delete(first).json()
    assert answer["active_workspace_id"] == second["id"] and not alpha.exists() and _whole(beta)
    assert resolve_active_root() == beta == Path(get_config_store().get("workspace.selected_path"))
    answer = desk.delete(second).json()
    assert answer["active_workspace_id"] is None and not beta.exists()
    assert resolve_active_root() == default_sandbox_root() == Path(get_config_store().get("workspace.selected_path"))


def _holds_the_projects_folder(desk, patch) -> dict:
    patch.setenv("KAZMA_WORKSPACE_ROOT", str(desk.tmp))
    return desk.add(desk.projects.parent)


def _holds_another_workspace(desk, _patch) -> dict:
    desk.add(_project(desk.projects / "group" / "inner"))
    return desk.add(desk.projects / "group")


def _holds_one_listed_by_its_old_name(desk, _patch) -> dict:
    """The folder was moved, and a link left where it was."""
    old, group = desk.projects / "old", desk.projects / "group"
    desk.add(_project(old / "inner"))
    old.rename(group)
    _junction(old, group)
    return desk.add(group)


def _holds_kazma(desk, patch) -> dict:
    install = desk.projects / "tools" / "kazma"
    (install / "kazma-core").mkdir(parents=True)
    patch.setattr(store_registry, "install_checkout_root", lambda: install)
    patch.setattr(store_registry, "_package_roots", lambda: [])
    return desk.add(install.parent)


def _holds_kazmas_data(desk, patch) -> dict:
    patch.setenv("KAZMA_DATA_DIR", str(_project(desk.projects / "state" / "kazma-data")))
    return desk.add(desk.projects / "state")


def _is_where_kazma_was_started(desk, patch) -> dict:
    patch.chdir(_project(desk.projects / "alpha"))
    return desk.add(desk.projects / "alpha")


def _is_a_copy_of_kazma(desk, _patch) -> dict:
    row = desk.add(_project(desk.projects / "alpha"))
    (desk.projects / "alpha" / "pyproject.toml").write_text("[project]\nname = 'kazma'\n", encoding="utf-8")
    return row


def _is_the_home(desk, patch) -> dict:
    patch.setenv("KAZMA_WORKSPACE_ROOT", str(desk.tmp))
    return desk.add(desk.tmp / "home")


def _holds_every_home(desk, patch) -> dict:
    home = _project(desk.projects / "people" / "me")
    for name in ("HOME", "USERPROFILE"):
        patch.setenv(name, str(home))
    return desk.add(desk.projects / "people")


def _became_a_link_outside(desk, _patch) -> dict:
    """The folder was a project when it was added; a link stands there now."""
    row = desk.add(desk.projects / "alpha")
    _junction(desk.projects / "alpha", _project(desk.tmp / "outside"))
    return row


@pytest.mark.parametrize("make, said", [
    (lambda desk, _patch: desk.add(_project(desk.tmp / "outside")), "outside the projects folder"),
    (lambda desk, _patch: desk.add(desk.projects), "clone base"),
    (_holds_the_projects_folder, "projects folder"),
    (_holds_another_workspace, "another workspace"),
    (_holds_one_listed_by_its_old_name, "another workspace"),
    (_holds_kazma, "Kazma's own install"),
    (_holds_kazmas_data, "Kazma's data folder"),
    (_became_a_link_outside, "outside the projects folder"),
    (_is_where_kazma_was_started, "process cwd"),
    (_is_a_copy_of_kazma, "name=kazma"),
    (_is_the_home, "home directory"),
    (_holds_every_home, "parent of home"),
])
def test_a_folder_that_is_not_only_this_project_is_refused(desk, monkeypatch, make, said) -> None:
    row = make(desk, monkeypatch)
    (Path(row["root_path"]) / "kept.txt").write_text("kept", encoding="utf-8")
    before = set(desk.tmp.rglob("*"))
    answer = desk.delete(row)
    assert sorted(before - set(desk.tmp.rglob("*"))) == []
    assert answer.status_code == 403, answer.text
    assert said in answer.json()["detail"]
    assert desk.store.get_workspace(row["id"]), "off the list, with its files still there"


def test_a_workspace_nobody_has_or_with_no_folder_left_deletes_nothing(desk) -> None:
    alpha = _project(desk.projects / "alpha")
    row = desk.add(alpha)
    assert desk.delete({"id": "not-one"}).status_code == 404
    assert desk.delete({"id": "  "}).status_code == 422
    gone = desk.delete(desk.add(desk.projects / "gone"))  # its folder is not there: off the list, nothing else
    assert gone.status_code == 200 and gone.json()["files_deleted"] is False
    link = desk.add(desk.projects / "link")
    _junction(desk.projects / "link", alpha)  # where a project was, a link to another one: never through it
    assert desk.delete(link).status_code == 500
    assert _whole(alpha) and [kept["id"] for kept in desk.store.list_workspaces()] == [row["id"], link["id"]]


def test_a_caller_who_may_not_deletes_nothing(desk, monkeypatch) -> None:
    """Through the whole app: no sign-in, and a key that is not the admin's."""
    alpha = _project(desk.projects / "alpha")
    row = desk.add(alpha)
    app = secured_app(monkeypatch)
    ws_mod.set_workspace_store(desk.store)  # create_app() may have made its own
    json_in = {"content-type": "application/json"}
    body = b'{"workspace_id": "%s", "delete_files": true}' % row["id"].encode()
    made = call(app, "POST", "/api/settings/account/tokens", body=b'{"name": "agent"}',
                headers={**json_in, "x-kazma-secret": SECRET})
    assert call(app, "POST", DELETE, body=body, headers=json_in).status == 401
    assert call(app, "POST", DELETE, body=body,
                headers={**json_in, "x-api-token": made.json()["token"]}).status == 403
    assert _whole(alpha) and desk.store.get_workspace(row["id"])  # and the same request from the owner deletes:
    assert call(app, "POST", DELETE, body=body, headers={**json_in, "x-kazma-secret": SECRET}).status == 200
    assert not alpha.exists()


def test_a_file_that_is_held_is_said_and_the_workspace_can_be_deleted_again(desk, monkeypatch) -> None:
    """Another program has a file open: the answer is an error with a reference and no path in it, never "deleted",
    and the workspace stays listed, so the person can try again. The system's refusal is the stand-in."""
    alpha = _project(desk.projects / "alpha")
    row = desk.add(alpha)
    unlink = os.unlink
    def held(path, *args, **kwargs):
        if os.path.basename(path) == "work.txt":
            raise PermissionError(13, "in use", str(path))
        return unlink(path, *args, **kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(os, "unlink", held)
        answer = desk.delete(row)
    said = answer.json()["detail"]
    assert answer.status_code == 500 and said.startswith("Failed to delete the workspace's files (") and "ref: " in said
    assert str(alpha) not in said and "work.txt" not in said
    assert _whole(alpha) and desk.store.get_workspace(row["id"])
    assert desk.delete(row).status_code == 200
    assert not alpha.exists() and desk.store.get_workspace(row["id"]) is None
