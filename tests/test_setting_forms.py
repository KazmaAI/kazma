"""Six forms of Settings: the backups kept, the offsite copy, Non-stop, the context size, the log, Time travel.

What can go wrong for the owner: a number deletes every older backup at the next run; the offsite password is not
kept and the page says it was, or the Test says yes to another one; an emptied box or a wrong number is an internal
error, or "saved" while the old value stays; half of a refused form is kept.
"""

from __future__ import annotations

import base64
import http.server
import json
import os
import sqlite3
import threading
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from kazma_core.backup import cloud_sync, universal
from kazma_core.config_store import get_config_store
from kazma_core.security.vault import get_vault
from kazma_core.security.web_sessions import SESSION_COOKIE, create_session
from kazma_core.tenant_context import tenant_scope

from tests._secured_app import SECRET, secured_app

RETENTION, OFFSITE = "/api/settings/backup/retention", "/api/settings/backup/offsite"
NONSTOP, CONTEXT = "/api/settings/agent/nonstop", "/api/settings/agent/context"
LOGGING, TRAVEL = "/api/settings/system/logging", "/api/settings/time_travel"
SAVED = {
    NONSTOP: {"enabled": False, "stall_threshold_seconds": 90, "tool_timeout_seconds": 45, "max_recovery_attempts": 4,
              "backoff_base_seconds": 2, "backoff_max_seconds": 90, "failover_enabled": False,
              "failover_cooldown_seconds": 120, "ledger_enabled": False},
    CONTEXT: {"max_context_tokens": 64000},
    LOGGING: {"level": "ERROR", "format": "json", "retention_days": 21},
    TRAVEL: {"max_snapshots": 80, "retention_days": 45, "auto_maintain": False},
    RETENTION: {"retention": 3},
}
USER, PASSWORD = "سالم", "كلمة سر for the NAS"


@pytest.fixture
def owner(monkeypatch, tmp_path):
    """The real app, asked as the owner's own page asks it."""
    monkeypatch.delenv("KAZMA_BACKUP_RETENTION", raising=False)
    monkeypatch.setattr("kazma_core.paths.vault_db_path", lambda: str(tmp_path / "form-vault.db"))
    monkeypatch.setattr("kazma_core.logging_config.apply_level", lambda level: None)  # this process's own log
    return TestClient(secured_app(monkeypatch), base_url="http://127.0.0.1", raise_server_exceptions=False,
                      headers={"x-kazma-secret": SECRET, "content-type": "application/json"})


@pytest.fixture
def nas():
    """A WebDAV server on this machine that takes one name and one password."""
    seen: list[str] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_PROPFIND(self) -> None:  # noqa: N802
            seen.append(base64.b64decode((self.headers.get("Authorization") or "").removeprefix("Basic ")).decode())
            self.send_response(207 if seen[-1] == f"{USER}:{PASSWORD}" else 401)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *_args) -> None: ...

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield SimpleNamespace(seen=seen, form={
            "provider": "webdav", "enabled": True, "webdav_url": f"http://127.0.0.1:{server.server_port}/dav",
            "webdav_username": USER, "webdav_password": PASSWORD})
        server.shutdown()


@contextmanager
def _full(database, table: str, row: str = "1"):
    """Every write of *table* (or of *row* in it) fails, as on a full disk; reads go on."""
    database.execute(f"CREATE TRIGGER full_disk BEFORE INSERT ON {table} WHEN {row} "
                     "BEGIN SELECT RAISE(ABORT, 'database or disk is full'); END")
    try:
        yield
    finally:
        database.execute("DROP TRIGGER full_disk")


def _kept(client, form: str) -> dict:
    """What the page shows of *form* when it is opened again."""
    shown = client.get(form).json()
    return {name: shown.get("store", shown)[name] for name in SAVED[form]}


@pytest.mark.parametrize("form", SAVED)
def test_a_form_is_shown_again_as_it_was_saved(owner, form) -> None:
    assert _kept(owner, form) != SAVED[form], "nothing would be proven"
    assert owner.put(form, json=SAVED[form]).json() == {"status": "ok"}
    assert _kept(owner, form) == SAVED[form]


def test_the_number_kept_is_what_the_next_backup_leaves(owner) -> None:
    folder = universal._universal_dir()
    for day in range(1, 6):
        made = folder / f"2026-12-{day:02}_0300"
        made.mkdir(parents=True)
        (made / "manifest.json").write_text('{"complete": true}', encoding="utf-8")
        os.utime(made, (day * 86400, day * 86400))
    owner.put(RETENTION, json={"retention": 3})
    universal._prune(universal._read_retention())
    assert sorted(p.name for p in folder.iterdir()) == ["2026-12-03_0300", "2026-12-04_0300", "2026-12-05_0300"]


@pytest.mark.parametrize("form,field,wrong,words", [(form, field, wrong, words) for form, field, words, values in (
    (NONSTOP, "stall_threshold_seconds", "between 10 and 3600", ("", 3601)),
    (NONSTOP, "tool_timeout_seconds", "0 (disabled) or between 5 and 3600", (None, 3)),
    (NONSTOP, "max_recovery_attempts", "between 0 and 10", ("كثير", 11)),
    (NONSTOP, "failover_cooldown_seconds", "between 10 and 86400", ("nan", 86401)),
    (CONTEXT, "max_context_tokens", "1024 or more (at most 100000000)", ("", 0, 10**400)),
    (LOGGING, "level", "DEBUG, INFO, WARNING, ERROR or CRITICAL", ("LOUD",)),
    (LOGGING, "retention_days", "a number, 1 or more (at most 36500)", (0, 36501)),
    (LOGGING, "format", "text or json", ("xml",)),
    (TRAVEL, "max_snapshots", "at most 1000", (1001,)),
    (TRAVEL, "max_snapshots", "must be an integer", (float("inf"),)),
    (TRAVEL, "retention_days", "between 1 and 3650", (True, 0, 3651)),
    (RETENTION, "retention", "1 or more (at most 1000000)",
     (0, -3, True, 2.5, "", "سبعة", None, [], 1_000_001, 10**400)),
) for wrong in values])
def test_a_wrong_value_is_refused_in_words_and_nothing_of_the_form_is_kept(owner, form, field, wrong, words) -> None:
    """Time travel kept the first half of a refused form; the log's form said "saved" to a value it threw away; 0
    backups were saved as 1, and every backup but the newest went at the next run."""
    get_config_store().set("backups.retention", 12, category="backups")
    before = _kept(owner, form)
    answer = owner.put(form, content=json.dumps({**SAVED[form], field: wrong}))
    said = str(answer.json().get("detail") or answer.json().get("error"))
    assert words in said and answer.status_code in (200, 400), answer.text
    if form == RETENTION:
        other_door = owner.put("/api/settings/single", json={"key": "backups.retention", "value": wrong})
        assert other_door.status_code in (400, 422), "the same number is taken at another door"
    assert _kept(owner, form) == before, "part of the refused form was saved"


@pytest.mark.parametrize("field,older", [("level", "warn"), ("format", "console")])
def test_a_value_saved_before_the_check_does_not_stop_the_rest_of_the_form(owner, field, older) -> None:
    get_config_store().set(f"logging.{field}", older, category="logging")
    form = {**_kept(owner, LOGGING), "retention_days": 21}
    assert owner.put(LOGGING, json=form).json() == {"status": "ok"}
    assert _kept(owner, LOGGING) == form and form[field] == older


@pytest.mark.parametrize("form", [NONSTOP, TRAVEL])
def test_a_switch_sent_as_the_word_false_is_off(owner, form) -> None:
    for word in (True, "false"):
        owner.put(form, json={name: word if value is False else value for name, value in SAVED[form].items()})
    assert _kept(owner, form) == SAVED[form]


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
    """The page said "saved", and the server refused every copy after it; the Test used the old password, or none."""
    with _full(get_vault()._conn, "secrets"):
        answer = owner.put(OFFSITE, json=nas.form) if press == "save" else owner.post(f"{OFFSITE}/test", json=nas.form)
    refused, words = (answer.status_code == 400, "detail") if press == "save" else (not answer.json()["ok"], "error")
    assert refused and "password was not kept" in answer.json()[words], answer.text
    assert PASSWORD not in answer.text and nas.seen == []
    assert owner.get(OFFSITE).json()["provider"] == "", "half of the form was saved"


def _pairs() -> dict[str, object]:
    """Each address and its password, as the nightly copy reads them: no person's request around it."""
    names = [f"backups.offsite.{name}" for name in (
        "provider", "webdav.url", "webdav.password", "ftp.password", "s3.access_key", "s3.secret_key")]
    with tenant_scope(None):
        return {name: get_config_store().get(name) or cloud_sync._read_vault(name) for name in names}


def test_after_a_refusal_the_address_and_the_password_still_fit_together(owner, nas) -> None:
    """The new password stayed beside the old address: the server refused every copy after it."""
    typed = ("webdav_url", "webdav_password", "ftp_password", "s3_access_key", "s3_secret_key")
    old, new = ({**nas.form, **{field: f"{word} {field}" for field in typed}} for word in ("old", "new"))
    for saved in ({"provider": ""}, old):
        assert owner.put(OFFSITE, json=saved).json() == {"status": "ok"}
        before = _pairs()
        with _full(get_config_store()._get_conn(), "settings", "NEW.key LIKE '%webdav.url'"):
            assert owner.put(OFFSITE, json=new).status_code >= 500
        assert _pairs() == before, "the settings were refused"
        with _full(get_vault()._conn, "secrets", "NEW.name LIKE '%s3.secret_key'"):
            assert "nothing was saved" in owner.put(OFFSITE, json=new).json()["detail"]
        assert _pairs() == before, "the last password was refused"
    assert list(before.values()) == ["webdav", *(old[field] for field in typed)]


@pytest.mark.parametrize("form,words", [({"provider": "dropbox"}, "Unknown provider: dropbox"),
                                        ({"provider": "s3", "keep": -1}, "0 (keep every copy) or more")])
def test_a_form_kazma_cannot_use_leaves_the_working_copy_alone(owner, nas, form, words) -> None:
    """An unknown place was saved over the one that worked, and no copy left the house after that."""
    assert owner.put(OFFSITE, json=nas.form).json() == {"status": "ok"}
    tested, saved = owner.post(f"{OFFSITE}/test", json=form).json(), owner.put(OFFSITE, json=form)
    assert tested["ok"] is False and words in tested["error"]
    assert saved.status_code == 400 and words in saved.json()["detail"], "Save took what Test refuses"
    assert owner.get(OFFSITE).json()["provider"] == "webdav", "the working copy was replaced"


def test_the_copy_can_always_be_switched_off(owner, nas) -> None:
    """A place saved before it was checked: the switch was refused with it. The Test still names it."""
    owner.put(OFFSITE, json=nas.form)
    off = {"provider": "dropbox", "enabled": False}
    assert "Unknown provider: dropbox" in owner.post(f"{OFFSITE}/test", json=off).text and nas.seen == []
    get_config_store().batch_set([(f"backups.offsite.{k}", v, "backups") for k, v in {**off, "enabled": True}.items()])
    assert owner.put(OFFSITE, json=off).json() == {"status": "ok"}
    assert owner.get(OFFSITE).json()["enabled"] is False


def test_settings_that_cannot_be_written_are_a_failure_the_page_shows(owner, nas) -> None:
    with _full(get_config_store()._get_conn(), "settings"):
        for answer in (owner.put(RETENTION, json={"retention": 30}), owner.put(OFFSITE, json=nas.form)):
            assert answer.status_code >= 500 and answer.json()["error"], answer.text
        assert owner.post(f"{OFFSITE}/test", json=nas.form).json()["ok"] is False
    assert nas.seen == [], "a sign-in that is not saved was tried"
    assert owner.get(RETENTION).json() == {"retention": 7}


def test_only_the_admin_changes_them(owner, nas) -> None:
    """Else any member sends the whole install to a server of their own."""
    before = {form: _kept(owner, form) for form in SAVED}
    theirs = TestClient(owner.app, base_url="http://127.0.0.1", cookies={
        SESSION_COOKIE: create_session(role="operator", actor="login", username="layla@example.com")})
    for form, body in {**SAVED, OFFSITE: nas.form}.items():
        assert theirs.put(form, json=body).status_code == 403, form
    assert theirs.post(f"{OFFSITE}/test", json=nas.form).status_code == 403
    assert nas.seen == [] and owner.get(OFFSITE).json()["provider"] == ""
    assert {form: _kept(owner, form) for form in SAVED} == before


def test_a_closed_vault_is_said_and_nothing_is_saved(owner, nas, monkeypatch) -> None:
    monkeypatch.setattr("kazma_core.security.vault.get_vault", lambda *_a, **_k: None)
    answer = owner.put(OFFSITE, json=nas.form)
    assert answer.status_code == 400 and "vault is closed" in answer.text, answer.text
    assert owner.get(OFFSITE).json()["provider"] == ""


@pytest.mark.parametrize("form,last", [(NONSTOP, "agent.nonstop.ledger.enabled"), (LOGGING, "logging.retention_days"),
                                       (TRAVEL, "time_travel.auto_maintain")])
def test_a_form_the_disk_refuses_in_the_middle_is_not_half_saved(owner, form, last) -> None:
    before = _kept(owner, form)
    with _full(get_config_store()._get_conn(), "settings", f"NEW.key = '{last}'"):
        assert owner.put(form, json=SAVED[form]).status_code >= 500
    assert _kept(owner, form) == before, "the first half of the form was kept"


def test_an_old_password_that_cannot_be_read_is_not_lost(owner, nas, monkeypatch) -> None:
    """Read as "none", it was removed when the settings beside the new one were refused."""
    assert owner.put(OFFSITE, json=nas.form).json() == {"status": "ok"}
    before, new = _pairs(), {**nas.form, "webdav_url": "another", "webdav_password": "another"}

    def _locked(*_args, **_kwargs):
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as patch, _full(get_config_store()._get_conn(), "settings"):
        patch.setattr(type(get_vault()), "retrieve", _locked)
        assert owner.put(OFFSITE, json=new).status_code >= 400
    assert _pairs() == before


def test_an_unknown_place_changes_no_password_that_worked(owner, nas) -> None:
    assert owner.put(OFFSITE, json=nas.form).json() == {"status": "ok"}
    before = _pairs()
    assert owner.put(OFFSITE, json={**nas.form, "provider": "dropbox", "webdav_password": "another"}).status_code == 400
    assert _pairs() == before


@pytest.mark.parametrize("other,refused,ends", [("a", "A", "AB"), ("a", "A", "BA"), ("a", "AB", "AB"), ("b", "A", "AB"),
                                                ("b", "A", "BA"), ("b", "AB", "AB"), ("b", "", "BA")])
def test_two_saves_at_once_keep_the_address_and_the_password_of_one(owner, nas, monkeypatch, other, refused, ends) -> None:
    """Save pressed twice, the first one refused: it put the old password back beside the address of the second."""
    typed, store = {"A": "a", "B": other}, type(get_config_store())
    here, go, over = ({press: threading.Event() for press in "AB"} for _ in range(3))
    arrivals, write, answers = iter("AB"), store.batch_set, {}

    def save(word: str) -> int:
        page = TestClient(owner.app, base_url="http://127.0.0.1", raise_server_exceptions=False, headers=owner.headers)
        return page.put(OFFSITE, json={**nas.form, "webdav_url": word, "webdav_password": word}).status_code

    def slow(self, items, **kwargs):
        if press := next(arrivals, None):
            here[press].set()
            go[press].wait(1)
            if press in refused:
                raise OSError("the database is away")
        return write(self, items, **kwargs)

    def press_save(press: str) -> None:
        answers[press] = save(typed[press])
        over[press].set()

    assert save("old") == 200
    monkeypatch.setattr(store, "batch_set", slow)
    presses = [threading.Thread(target=press_save, args=press) for press in "AB"]
    for press, thread in zip("AB", presses, strict=True):
        thread.start()
        here[press].wait(1)
    for press in ends:
        go[press].set()
        over[press].wait(2)
    for thread in presses:
        thread.join(20)
    kept = _pairs()
    assert kept["backups.offsite.webdav.url"] == kept["backups.offsite.webdav.password"], answers
    said_saved = {typed[press] for press, status in answers.items() if status == 200} or {"old"}
    assert kept["backups.offsite.webdav.url"] in said_saved, answers


def test_every_box_of_the_offsite_form_reaches_its_own_setting(owner) -> None:
    """A name kept as the folder is seen at the next copy only, when it fails."""
    boxes = {f"backups.offsite.{name}": name.replace(".", "_") for name in (
        "webdav.url", "webdav.username", "webdav.password", "ftp.host", "ftp.port", "ftp.username", "ftp.password",
        "ftp.path", "s3.access_key", "s3.secret_key", "s3.bucket", "s3.endpoint", "s3.region", "rclone_remote")}
    typed = {box: f"my {box}" for box in boxes.values()}
    assert owner.put(OFFSITE, json={"provider": "ftp", "enabled": True, "keep": 4, **typed}).json() == {"status": "ok"}
    with tenant_scope(None):
        assert {key: get_config_store().get(key) or cloud_sync._read_vault(key) for key in boxes} == {
            key: typed[box] for key, box in boxes.items()}
    shown = owner.get(OFFSITE).json()
    assert (shown["provider"], shown["enabled"], shown["keep"]) == ("ftp", True, 4)
    refused = owner.put(OFFSITE, json={"provider": "ftp", "enabled": "false"})
    assert refused.status_code == 400 and "enabled" in refused.json()["error"]
    assert owner.get(OFFSITE).json()["enabled"] is True
    assert owner.put(OFFSITE, json={"provider": "ftp", "enabled": False}).json() == {"status": "ok"}
    shown = owner.get(OFFSITE).json()
    assert (shown["enabled"], shown["keep"]) == (False, 4), "false switched the copy on, or the number went"


@pytest.mark.parametrize("field", SAVED[LOGGING])
def test_one_changed_value_of_the_log_is_kept(owner, field) -> None:
    form = {**_kept(owner, LOGGING), field: SAVED[LOGGING][field]}
    assert form != _kept(owner, LOGGING), "nothing would be proven"
    assert owner.put(LOGGING, json=form).json() == {"status": "ok"}
    assert _kept(owner, LOGGING) == form


@pytest.mark.parametrize("provider,field,bad", [
    ("webdav", "webdav.url", "https://nas:0"), ("webdav", "webdav.url", "https://nas?q"),
    ("webdav", "webdav.url", "https://nas#frag"), ("s3", "s3.endpoint", "bad"),
    ("s3", "s3.secret_key", ""), ("ftp", "ftp.port", "abc"), ("ftp", "ftp.port", "70000"),
    ("webdav", "webdav.url", "nas/backup?key=private"),
    ("s3", "s3.bucket", "   "), ("s3", "s3.bucket", "bad/bucket"),
    ("ftp", "ftp.host", "ftp://user:private@example.org"),
])
def test_offsite_incomplete(monkeypatch, tmp_path, provider, field, bad):
    import asyncio

    values = {"backups.offsite.ftp.host": "nas", "backups.offsite.s3.access_key": "example",
              "backups.offsite.s3.bucket": "valid", "backups.offsite." + field: bad}
    monkeypatch.setattr(cloud_sync, "_read_config", values.get)
    monkeypatch.setattr(cloud_sync, "_read_vault", lambda key: values.get(key, "example"))
    monkeypatch.setattr(cloud_sync.FTPSync, "_connect", lambda *a: pytest.fail("invalid port reached FTP"))
    monkeypatch.setattr(cloud_sync.httpx, "AsyncClient", lambda **kw: pytest.fail("invalid address reached HTTP"))
    archive = tmp_path / "backup.zip"
    archive.write_bytes(b"test")
    result = asyncio.run(cloud_sync.get_sync_provider(provider).upload_file(archive, archive.name))
    assert result["ok"] is False and "private" not in str(result)


def test_offsite_failure_masks_credentials(monkeypatch, tmp_path, caplog):
    key = "sk-" + "x" * 42
    calls = []
    monkeypatch.setattr("kazma_core.observability.ops_alerts.alert", lambda *a, **kw: calls.append(a))
    monkeypatch.setattr(universal, "_plain_copy_refused", lambda: "")
    monkeypatch.setattr(universal, "_offsite_config", lambda: {
        "enabled": True, "provider": "webdav", "rclone_remote": ""})

    async def failed(self, local, remote_name):
        return {"ok": False, "error": f"https://user:private@example.org/?api_key={key}"}

    monkeypatch.setattr(cloud_sync.WebDAVSync, "upload_file", failed)
    monkeypatch.setattr(cloud_sync, "get_sync_provider", cloud_sync.WebDAVSync)
    (tmp_path / "manifest.json").write_text("{}")
    result = universal._offsite_sync(tmp_path)
    universal._alert_on_backup_gaps(result, 0)
    assert calls[0][0] == "backup.offsite_failed"
    for output in (str(result), str(calls), caplog.text):
        assert key not in output and "private" not in output


def test_offsite_messages(owner, tmp_path, monkeypatch):
    monkeypatch.setattr(universal, "_universal_dir", lambda: tmp_path)
    dest = tmp_path / "123"
    dest.mkdir()
    result = {"ok": False, "error": "Unknown provider: dropbox https://user:private@nas"}
    (dest / "manifest.json").write_text(json.dumps({"offsite": result}))
    for lang, words in (("en", "Unknown provider"), ("ar", "غير معروف")):
        owner.cookies.set("kazma-lang", lang)
        response = owner.put(OFFSITE, json={"provider": "dropbox"})
        assert response.status_code == 400 and words in response.json()["detail"]
        reason = owner.get("/api/backup/list").json()["backups"][0]["cloud_error"]
        assert words in reason and "dropbox" in reason and "private" not in reason
        row = {"key": "backups.offsite.provider", "value": "dropbox"}
        assert words in owner.put("/api/settings/single", json=row).json()["detail"]
        assert words in owner.put("/api/settings", json=[row]).json()["detail"]
        assert words in owner.post(OFFSITE + "/test", json={"provider": "dropbox"}).json()["error"]
    for value in ("https://user:private@example.org", "sk-" + "x" * 42):
        for answer in (owner.put(OFFSITE, json={"provider": value}),
                       owner.post(OFFSITE + "/test", json={"provider": value})):
            assert "private" not in answer.text and value not in answer.text


def test_an_address_and_port_that_worked_still_do(monkeypatch):
    """httpx signs in with the name in the address, and ftplib reads port 0 as 21."""
    values = {"backups.offsite.webdav.url": "https://user:private@example.org/dav", "backups.offsite.ftp.port": "0"}
    monkeypatch.setattr(cloud_sync, "_read_config", lambda key, default="": values.get(key, default))
    monkeypatch.setattr(cloud_sync, "_read_vault", lambda key: "")
    assert cloud_sync.WebDAVSync()._get_config()[0] == values["backups.offsite.webdav.url"]
    assert cloud_sync.FTPSync()._get_config()["port"] == 21


def test_a_failed_copy_says_why(monkeypatch, tmp_path):
    monkeypatch.setattr(universal, "_plain_copy_refused", lambda: "")
    monkeypatch.setattr(universal, "_offsite_config", lambda: {
        "enabled": True, "provider": "webdav", "rclone_remote": ""})

    def full(dest):
        raise OSError(28, "No space left on device")

    async def down(self, local, remote_name):
        raise ConnectionError("All connection attempts failed for https://user:private@example.org")

    monkeypatch.setattr(cloud_sync, "get_sync_provider", cloud_sync.WebDAVSync)
    monkeypatch.setattr(cloud_sync.WebDAVSync, "upload_file", down)
    (tmp_path / "manifest.json").write_text("{}")
    why = universal._offsite_sync(tmp_path)["error"]
    assert "All connection attempts failed" in why and "private" not in why
    monkeypatch.setattr(universal, "_zip_backup_dir", full)
    assert "No space left" in universal._offsite_sync(tmp_path)["error"]


def test_a_place_named_in_the_yaml_reaches_the_backup(tmp_path):
    from kazma_core.config_store import ConfigStore

    source = tmp_path / "kazma.yaml"
    source.write_text("backups:\n  offsite:\n    provider: dropbox")
    store = ConfigStore(db_path=str(tmp_path / "settings.db"), yaml_path=str(source))
    try:
        store.reconcile_from_yaml()
        assert store.get("backups.offsite.provider") == "dropbox", "left out, no alert would name it"
    finally:
        store.close()


@pytest.mark.parametrize("route", ["single", "batch", "restore", "yaml"])
def test_offsite_provider_save(owner, route):
    from kazma_core import settings_restore as sr

    store = get_config_store()
    key = "backups.offsite.provider"
    store.set(key, "ftp", category="backups")
    row = {"key": key, "value": "dropbox", "category": "backups"}
    if route == "single":
        assert owner.put("/api/settings/single", json=row).status_code == 400
    elif route == "batch":
        assert owner.put("/api/settings", json=[row]).status_code == 400
    elif route == "restore":
        data = f"{sr.BACKUP_MARKER}: 1\nsettings:\n  {key}: dropbox"
        assert key in sr.restore(data, store, vault_has=lambda _: False)["plan"]["refused"]
    else:
        store.import_yaml("backups:\n  offsite:\n    provider: dropbox")
    assert store.get(key) == "ftp"


@pytest.mark.parametrize("name,enabled,reason", [
    ("made-up", True, "made-up"), ("dropbox", True, "dropbox"), ("dropbox", False, ""),
    ("https://user:private@example.org", True, "Unknown provider"),
    ("", True, "rclone"), ("webdav", True, "WebDAV"),
])
def test_offsite_provider_status(monkeypatch, tmp_path, name, enabled, reason, caplog):
    calls = []
    monkeypatch.setattr("kazma_core.observability.ops_alerts.alert", lambda *a, **kw: calls.append(a))
    monkeypatch.setattr(universal, "_universal_dir", lambda: tmp_path)
    monkeypatch.setattr(universal, "_plain_copy_refused", lambda: "")
    monkeypatch.setattr(universal, "_rclone_exe", lambda: None)
    monkeypatch.setattr(cloud_sync, "_read_vault", lambda key: "")
    store = get_config_store()
    for key, value in (("enabled", enabled), ("provider", name), ("rclone_remote", "" if name else "nas:folder")):
        store.set("backups.offsite." + key, value, category="backups")
    dest = tmp_path / "123"
    dest.mkdir()
    manifest = dest / "manifest.json"
    manifest.write_text("{}")
    result = universal._offsite_sync(dest)
    universal._alert_on_backup_gaps(result, 0)
    manifest.write_text(json.dumps({"offsite": result}))
    row = universal.list_universal_backups()[0]
    assert [a[0] for a in calls] == (["backup.offsite_failed"] if enabled else [])
    if enabled:
        assert reason in calls[0][2] and reason in row["cloud_error"]
    assert "private@" not in str((calls, row, result, caplog.text))
    assert store.get("backups.offsite.provider") == name


@pytest.mark.parametrize("key,value", [("backups", {"offsite": {"provider": "bad"}}),
                                       ("backups.offsite", {"provider": "bad"}), ("backups.offsite.provider", 7)])
def test_copy_rule(key, value):
    from kazma_core.settings_validation import SettingRejected, validate_setting
    with pytest.raises(SettingRejected):
        validate_setting(key, value)


@pytest.mark.parametrize("bucket", ["my-bucket/kazma", "my-bucket/"])
def test_copy_prefix(monkeypatch, tmp_path, bucket):
    import asyncio
    from tests.test_cloud_sync import _install_mock_transport
    values = {"provider": " s3 ", "s3.bucket": bucket, "s3.endpoint": "https://nas", "s3.access_key": "test"}
    monkeypatch.setattr(cloud_sync, "_read_config", lambda k, d="": values.get(k.removeprefix("backups.offsite."), d))
    monkeypatch.setattr(cloud_sync, "_read_vault", lambda k: "fake")
    requests = []
    _install_mock_transport(monkeypatch, lambda req: cloud_sync.httpx.Response(200), requests)
    local = tmp_path / "copy"
    local.write_bytes(b"x")
    for name in ("backup.zip", "pgwal-segment"):
        assert asyncio.run(cloud_sync.get_sync_provider().upload_file(local, name))["ok"]
        assert requests[-1].url.path == f"/{bucket}/kazma-backups/{name}"


@pytest.mark.parametrize("port", ["", "  ", " 21 ", "abc"])
def test_copy_port(monkeypatch, port):
    import ftplib  # nosec B402 - connection replaced below
    values = {"port": port, "host": "nas", "username": "user"}
    monkeypatch.setattr(cloud_sync, "_read_config", lambda k, d="": values.get(k.split(".")[-1], d))
    monkeypatch.setattr(cloud_sync, "_read_vault", lambda k: "")
    ftp = cloud_sync.FTPSync()
    if port != "abc":
        assert ftp._get_config()["port"] == 21
        return
    assert not ftp.status()["connected"]
    monkeypatch.setattr(ftplib, "FTP_TLS", lambda: pytest.fail("invalid port reached FTP"))
    with pytest.raises(ValueError, match="port"):
        ftp._connect(ftp._get_config())


@pytest.mark.parametrize("provider,field,value,en,ar", [
    ("ftp", "ftp_port", "abc", "port", "منفذ"), ("s3", "s3_bucket", "bad bucket", "bucket", "حاوية"),
    ("webdav", "webdav_url", "bad", "address", "عنوان"), ("ftp", "ftp_host", "bad host", "host", "عنوان")])
def test_copy_words(owner, provider, field, value, en, ar):
    for lang, word in (("en", en), ("ar", ar)):
        owner.cookies.set("kazma-lang", lang)
        data = {"provider": provider, "ftp_host": "nas", field: value}
        assert word in owner.post(OFFSITE + "/test", json=data).json()["error"]


def test_copy_reason(tmp_path, monkeypatch, caplog):
    from pathlib import Path
    calls = []
    error = "notice\nhttps://user:private@nas\ncritical " + "x" * 300
    monkeypatch.setattr("kazma_core.observability.ops_alerts.alert", lambda *a, **kw: calls.append(a))
    monkeypatch.setattr(universal, "_plain_copy_refused", lambda: "")
    monkeypatch.setattr(universal, "_offsite_config", lambda: {"enabled": True, "provider": "", "rclone_remote": "nas:x"})
    monkeypatch.setattr(universal, "_rclone_exe", lambda: "rclone")
    monkeypatch.setattr("subprocess.run", lambda *a, **kw: SimpleNamespace(returncode=1, stderr=error))
    result = universal._offsite_sync(tmp_path)
    universal._alert_on_backup_gaps(result, 0)
    reason = result["error"]
    assert reason in calls[0][2] and reason in caplog.text
    assert "critical" in reason and "private" not in reason and len(reason) == 300
    html = (Path(__file__).parents[1] / "kazma-ui/kazma_ui/templates/settings.html").read_text(encoding="utf8")
    assert "overflow-wrap:anywhere" in html.split('x-show="b.cloud_error"')[1].split(">")[0]
