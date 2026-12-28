"""The IDE's per-hunk reject writes only a file the checkpoint holds (2026-10-01).

``POST /api/ide/checkpoints/{id}/restore-hunk`` took the file path from the
request and wrote it itself: any path the server could write, never checked
against the checkpoint or ``check_path_access``, and in text mode (an LF file
came back CRLF on Windows). The review read files in text mode too, so an
unchanged CRLF file was listed as changed, and a file created after the
checkpoint was never listed. Hunk restore now lives in the checkpoint store
beside ``restore_one``, under the same rules.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from kazma_core.ide.file_checkpoints import FileCheckpointStore
from kazma_core.workspace.binding import configure_workspace

LF = b"one\ntwo\nthree\n"
CRLF = b"one\r\ntwo\r\nthree\r\n"


@pytest.fixture()
def ide(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setenv("KAZMA_WORKSPACE", str(ws))
    monkeypatch.setattr(
        "kazma_core.stores.get_workspace_store",
        lambda: type("S", (), {"get_active_workspace": staticmethod(lambda: None)})(),
    )
    configure_workspace(workspace=str(ws))
    store = FileCheckpointStore(tmp_path / "ck.db")
    monkeypatch.setattr("kazma_core.ide.file_checkpoints.get_file_checkpoint_store", lambda: store)
    # A restore asks for an approval (tests/test_ide_restore_asks_first.py);
    # here every one is given.
    from unittest.mock import AsyncMock, MagicMock

    safety = MagicMock(enabled=True, check=AsyncMock(return_value=True))
    safety.is_danger_tool.return_value = True
    monkeypatch.setattr("kazma_core.swarm.safety.get_safety", lambda: safety)
    from kazma_ui.ide_api import create_ide_router

    app = FastAPI()
    app.include_router(create_ide_router())
    return ws, store, TestClient(app), tmp_path


def _hunk(client: TestClient, cid: str, path: Path, idx: int = 0) -> dict:
    return client.post(
        f"/api/ide/checkpoints/{cid}/restore-hunk", json={"path": str(path), "hunk_index": idx}
    ).json()


@pytest.mark.parametrize("original", [LF, CRLF], ids=["lf", "crlf"])
def test_a_rejected_hunk_keeps_the_files_line_endings(ide, original) -> None:
    ws, store, client, _ = ide
    f = ws / "a.txt"
    f.write_bytes(original)
    cid = store.create([str(f)], reason="t")
    f.write_bytes(original.replace(b"two", b"TWO"))
    assert _hunk(client, cid, f)["ok"] is True
    assert f.read_bytes() == original


def test_a_file_the_checkpoint_does_not_hold_is_refused(ide) -> None:
    ws, store, client, tmp_path = ide
    held = ws / "a.txt"
    held.write_bytes(LF)
    cid = store.create([str(held)], reason="t")
    outside = tmp_path / "outside.txt"
    outside.write_bytes(LF)
    other = ws / "b.txt"
    other.write_bytes(LF)

    for target in (outside, other):
        out = _hunk(client, cid, target)
        assert out["ok"] is False and "not in checkpoint" in out["error"]
        assert target.read_bytes() == LF


def test_the_old_route_wrote_whatever_path_it_was_given(ide) -> None:
    """Negative control: the route's old body, as it was, empties a file the
    checkpoint never held (its 'before' is empty, so every line is a hunk)."""
    from kazma_core.ide.hunks import apply_reverse_hunk, split_hunks
    import difflib

    _ws, _store, _client, tmp_path = ide
    victim = tmp_path / "outside.txt"
    victim.write_text("keep me\n", encoding="utf-8")
    before = ""  # the path was in no checkpoint entry
    after = victim.read_text(encoding="utf-8")
    hunks = split_hunks("\n".join(difflib.unified_diff(
        before.splitlines(), after.splitlines(), fromfile="a", tofile="b", lineterm="",
    )))
    rewritten = apply_reverse_hunk(after, hunks[0]["header"], hunks[0]["diff"].splitlines()[1:])
    victim.write_text(rewritten, encoding="utf-8")
    assert victim.read_text(encoding="utf-8").strip() == ""


def test_the_review_lists_what_changed_and_only_that(ide) -> None:
    ws, store, client, _ = ide
    same = ws / "same.txt"
    same.write_bytes(CRLF)
    edited = ws / "edited.txt"
    edited.write_bytes(LF)
    created = ws / "created.txt"  # missing when the checkpoint was taken
    cid = store.create([str(same), str(edited), str(created)], reason="t")
    edited.write_bytes(LF.replace(b"two", b"TWO"))
    created.write_bytes(b"new\n")

    files = {Path(f["path"]).name: f for f in client.get(f"/api/ide/checkpoints/{cid}/review").json()["files"]}
    assert files["same.txt"]["changed"] is False  # CRLF, untouched
    assert files["edited.txt"]["changed"] is True and len(files["edited.txt"]["hunks"]) == 1
    assert files["created.txt"]["changed"] is True and files["created.txt"]["after"] == "new\n"


def test_the_old_review_flagged_an_unchanged_crlf_file(tmp_path: Path) -> None:
    """Negative control: a text-mode read of an unchanged CRLF file differs
    from the checkpoint's exact text."""
    f = tmp_path / "same.txt"
    f.write_bytes(CRLF)
    before = CRLF.decode("utf-8")
    assert f.read_text(encoding="utf-8") != before


def test_review_after_a_thousand_changed_lines(ide) -> None:
    ws, store, client, _ = ide
    path = ws / "long.txt"
    rows = [f"{i}\n" for i in range(1100)]
    path.write_bytes("".join(rows).encode())
    cid = store.create([str(path)])
    rows[9:1009] = [f"new {i}\n" for i in range(1000)]
    first_only = "".join(rows).encode()
    rows[1050] = "last\n"
    path.write_bytes("".join(rows).encode())
    hunks = store.review(cid)["files"][0]["hunks"]
    assert [h["index"] for h in hunks] == [0, 1]
    assert "+new 999" in hunks[0]["diff"]
    assert "+last" in hunks[1]["diff"]
    assert _hunk(client, cid, path, hunks[1]["index"])["ok"]
    assert path.read_bytes() == first_only


def test_review_counts_only_whole_omitted_hunks(ide) -> None:
    ws, store, _, _ = ide
    a, b = ws / "a", ws / "b"
    cid = store.create([str(a), str(b)])
    a.write_bytes(b"x\n" * 9998)
    b.write_bytes(b"y\r\nz\r\n")
    first, second = store.review(cid)["files"]
    assert first["omitted_lines"] == first["omitted_hunks"] == 0
    assert second["hunks"] == []
    assert second["omitted_hunks"] == 1
    assert second["omitted_lines"] == 3  # header and two additions


def test_review_skips_an_oversized_change_without_renumbering(ide) -> None:
    ws, store, _, _ = ide
    path = ws / "wide"
    original = b"start\n" + b"middle\n" * 10 + b"end\n"
    path.write_bytes(original)
    cid = store.create([str(path)])
    wide = original.replace(b"start", b"x" * 500_001)
    path.write_bytes(wide.replace(b"end", b"last"))
    file = store.review(cid)["files"][0]
    assert (file["omitted_hunks"], file["omitted_lines"]) == (1, 6)
    assert [h["index"] for h in file["hunks"]] == [1]
    assert "xxx" not in file["diff"]
    assert store.plan(cid, str(path), 1)[0].data == wide


def test_review_only_lf_ends_a_row(ide) -> None:
    from kazma_core.tools.file_apply_patch import apply_unified_diff

    ws, store, _, _ = ide
    path = ws / "controls"
    controls = "q\f\v\u0085\u2028\u2029\x1c\x1d\x1e\rr"
    before = controls + " old\n"
    after = controls + " new\nsecond\nlast\n"
    path.write_bytes(before.encode())
    cid = store.create([str(path)])
    path.write_bytes(after.encode())
    hunk, = store.review(cid)["files"][0]["hunks"]
    assert hunk["diff"].endswith("+" + controls + " new\n+second\n+last")
    store.restore_hunk(cid, str(path), hunk["index"])
    assert path.read_bytes() == before.encode()
    assert apply_unified_diff(before, hunk["diff"]) == after


def test_review_mixed_endings_survive_reject(ide) -> None:
    ws, store, _, _ = ide
    path = ws / "mixed"
    old = b"a\r\nb\n" * 8 + b"old\r"
    path.write_bytes(old)
    cid = store.create([str(path)])
    path.write_bytes(old.replace(b"old\r", b"new\n"))
    store.restore_hunk(cid, str(path), 0)
    assert path.read_bytes() == old


def test_review_total_characters(ide) -> None:
    ws, store, _, _ = ide
    a, b = ws / "a", ws / "b"
    cid = store.create([str(a), str(b)])
    for path in (a, b):
        path.write_bytes(b"x" * 250_000 + b"\n")
    first, second = store.review(cid)["files"]
    assert len(first["hunks"]) == 1
    assert (second["omitted_hunks"], second["omitted_lines"]) == (1, 2)


def test_review_stale_hunk_is_refused(ide, monkeypatch) -> None:
    import hashlib

    from kazma_ui import i18n

    ws, store, client, _ = ide
    path = ws / "edit"
    path.write_bytes(LF)
    cid = store.create([str(path)])
    path.write_bytes(b"agent\n")
    file = store.review(cid)["files"][0]
    body = {"path": str(path), "hunk_index": 0, "review_digest": hashlib.sha256(b"agent\n").hexdigest()}
    url = f"/api/ide/checkpoints/{cid}/restore-hunk"
    path.write_bytes(b"owner\n")  # same header, different contents
    for lang in ("en", "ar"):
        monkeypatch.setattr(i18n, "current_language", lambda lang=lang: lang)
        answer = client.post(url, json=body).json()
        assert not answer["ok"] and answer["stale"]
        assert answer["error"] == i18n.t("ide.review_stale", lang)
    assert path.read_bytes() == b"owner\n"
    assert file["review_digest"] == body["review_digest"]
    path.write_bytes(b"agent\n")
    assert client.post(url, json=body).json()["ok"]
    assert path.read_bytes() == LF
    path.unlink()
    body["review_digest"] = store.review(cid)["files"][0]["review_digest"]
    path.write_bytes(b"")
    assert client.post(url, json=body).json()["stale"]
    assert path.read_bytes() == b""
    path.write_bytes(b"\xff\n")  # no longer text, and unchanged since the review
    body["review_digest"] = store.review(cid)["files"][0]["review_digest"]
    answer = client.post(url, json=body)
    assert not answer.json().get("stale") and path.read_bytes() == b"\xff\n"
