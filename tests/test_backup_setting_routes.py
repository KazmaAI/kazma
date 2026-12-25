"""Settings -> Backup: how many backups are kept, and the Save and Test of the copy that leaves the house.

What can go wrong for the owner: a number saved here deletes every older backup at the next run; the
password of the offsite copy is not kept, and the page says it was, so the copy fails from then on; the
Test says yes to a password that is not the one saved. No test called these routes until 2026-12-25.
"""

from __future__ import annotations

import base64
import http.server
import os
import threading
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from kazma_core.backup import universal
from kazma_core.config_store import get_config_store
from kazma_core.security.vault import get_vault
from kazma_core.security.web_sessions import SESSION_COOKIE, create_session

from tests._secured_app import SECRET, secured_app

RETENTION = "/api/settings/backup/retention"
OFFSITE = "/api/settings/backup/offsite"
USER, PASSWORD = "سالم", "كلمة سر for the NAS"


@pytest.fixture
def owner(monkeypatch):
    """The real app, asked as the owner's own page asks it."""
    monkeypatch.delenv("KAZMA_BACKUP_RETENTION", raising=False)
    return TestClient(secured_app(monkeypatch), base_url="http://127.0.0.1", raise_server_exceptions=False,
                      headers={"x-kazma-secret": SECRET})


@pytest.fixture
def nas():
    """A WebDAV server on this machine that takes one name and one password."""
    seen: list[str] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_PROPFIND(self) -> None:  # noqa: N802
            sent = base64.b64decode((self.headers.get("Authorization") or "").removeprefix("Basic ")).decode()
            seen.append(sent)
            self.send_response(207 if sent == f"{USER}:{PASSWORD}" else 401)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *_args) -> None:
            return None

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    form = {"provider": "webdav", "enabled": True, "webdav_url": f"http://127.0.0.1:{server.server_port}/dav",
            "webdav_username": USER, "webdav_password": PASSWORD}
    yield SimpleNamespace(seen=seen, form=form)
    server.shutdown()
    server.server_close()


@contextmanager
def _full(database, table: str):
    """Every write of *table* fails, as on a full disk; reads go on."""
    database.execute(f"CREATE TRIGGER full_disk BEFORE INSERT ON {table} "
                     "BEGIN SELECT RAISE(ABORT, 'database or disk is full'); END")
    try:
        yield
    finally:
        database.execute("DROP TRIGGER full_disk")


def _backups(count: int) -> Path:
    """*count* complete backups, a day apart, where Kazma keeps them."""
    folder = universal._universal_dir()
    for day in range(1, count + 1):
        made = folder / f"2026-12-{day:02}_0300"
        made.mkdir(parents=True)
        (made / "manifest.json").write_text('{"complete": true}', encoding="utf-8")
        os.utime(made, (day * 86400, day * 86400))
    return folder


def test_the_number_kept_is_what_the_next_backup_leaves(owner) -> None:
    folder = _backups(5)
    assert owner.put(RETENTION, json={"retention": 3}).json() == {"status": "ok"}
    assert owner.get(RETENTION).json() == {"retention": 3}
    universal._prune(universal._read_retention())
    assert sorted(p.name for p in folder.iterdir()) == ["2026-12-03_0300", "2026-12-04_0300", "2026-12-05_0300"]


@pytest.mark.parametrize("wrong", [0, -3, True, 2.5, "", "سبعة", None, []])
def test_a_number_that_would_delete_the_backups_is_refused(owner, wrong) -> None:
    """0 keeps every copy in the two settings beside this one. Here it was saved as 1: every backup
    but the newest went at the next run, and the page had said "saved"."""
    assert owner.put(RETENTION, json={"retention": 12}).json()["status"] == "ok"
    answer = owner.put(RETENTION, json={"retention": wrong}).json()
    assert answer["status"] == "error" and "1 or more" in answer["error"], answer
    other_door = owner.put("/api/settings/single", json={"key": "backups.retention", "value": wrong})
    assert other_door.status_code in (400, 422), "the same number is taken at another door"
    assert owner.get(RETENTION).json() == {"retention": 12}, "the refused number replaced the saved one"


def test_the_test_signs_in_with_what_was_typed_and_keeps_it(owner, nas) -> None:
    """The Test saves the form first: what it says yes to must be what the next copy uses."""
    assert owner.post(f"{OFFSITE}/test", json=nas.form).json()["ok"] is True
    assert nas.seen == [f"{USER}:{PASSWORD}"], "another name or password went out"
    shown = owner.get(OFFSITE)
    kept = shown.json()
    assert (kept["provider"], kept["enabled"], kept["webdav"]) == (
        "webdav", True, {"url": nas.form["webdav_url"], "username": USER, "password_set": True})
    assert PASSWORD not in shown.text, "the page is handed the password"
    # Pressed again, the page sends no password: the one that is kept is used.
    assert owner.post(f"{OFFSITE}/test", json={**nas.form, "webdav_password": ""}).json()["ok"] is True
    wrong = owner.post(f"{OFFSITE}/test", json={**nas.form, "webdav_password": "not it"}).json()
    assert wrong["ok"] is False and "401" in wrong["error"]


@pytest.mark.parametrize("press", ["save", "test"])
def test_a_password_that_is_not_kept_is_never_called_saved(owner, nas, press) -> None:
    """The vault's failure was dropped: the page said "saved", and every copy after it was refused by the
    server. The Test signed in with the password from before, or with none."""
    with _full(get_vault()._conn, "secrets"):
        answer = owner.put(OFFSITE, json=nas.form) if press == "save" else owner.post(f"{OFFSITE}/test", json=nas.form)
    said = answer.json()
    refused = answer.status_code == 400 if press == "save" else said["ok"] is False
    assert refused and "password was not kept" in str(said.get("detail") or said.get("error")), answer.text
    assert PASSWORD not in answer.text and nas.seen == []
    assert owner.get(OFFSITE).json()["provider"] == "", "half of the form was saved"


@pytest.mark.parametrize("form,words", [
    ({"provider": "dropbox"}, "Unknown provider: dropbox"),
    ({"provider": "s3", "keep": -1}, "0 (keep every copy) or more"),
])
def test_a_form_kazma_cannot_use_leaves_the_working_copy_alone(owner, nas, form, words) -> None:
    """An unknown place was saved over the one that worked, and no copy left the house after that."""
    assert owner.put(OFFSITE, json=nas.form).json() == {"status": "ok"}
    tested, saved = owner.post(f"{OFFSITE}/test", json=form).json(), owner.put(OFFSITE, json=form)
    assert tested["ok"] is False and words in tested["error"]
    assert saved.status_code == 400 and words in saved.json()["detail"], "Save took what Test refuses"
    assert owner.get(OFFSITE).json()["provider"] == "webdav", "the working copy was replaced"


def test_settings_that_cannot_be_written_are_a_failure_the_page_shows(owner, nas) -> None:
    with _full(get_config_store()._get_conn(), "settings"):
        for answer in (owner.put(RETENTION, json={"retention": 30}), owner.put(OFFSITE, json=nas.form)):
            assert answer.status_code >= 500 and answer.json()["error"], answer.text
        assert owner.post(f"{OFFSITE}/test", json=nas.form).json()["ok"] is False
    assert nas.seen == [], "a sign-in that is not saved was tried"
    assert owner.get(RETENTION).json() == {"retention": 7}


def test_only_the_admin_changes_where_backups_go(owner, nas) -> None:
    """Else any member sends the whole install to a server of their own."""
    member = {SESSION_COOKIE: create_session(role="operator", actor="login", username="layla@example.com")}
    theirs = TestClient(owner.app, base_url="http://127.0.0.1", cookies=member)
    for answer in (theirs.put(RETENTION, json={"retention": 1}), theirs.put(OFFSITE, json=nas.form),
                   theirs.post(f"{OFFSITE}/test", json=nas.form)):
        assert answer.status_code == 403, answer.text
    assert nas.seen == [] and owner.get(OFFSITE).json()["provider"] == ""
    assert owner.get(RETENTION).json() == {"retention": 7}
