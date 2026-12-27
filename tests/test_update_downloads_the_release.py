"""``kazma update`` on a release install, from the question to GitHub to the last file.

The Windows installer's Kazma has no git: the update lays the release's source archive over it.
A download that breaks off, or an archive that is not Kazma's, must leave it as it was and say so.
A stand-in GitHub serves the releases over real HTTP; the package install is recorded, not run.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from kazma_cli import release_signature, release_tree, update

from tests.test_release_install import _archive, _install
from tests.test_update_checks_release_signature import OTHER_BUNDLE, SUMS, SUMS_BUNDLE, _recorded_verifier

NEW = {"kazma_cli/a.py": "new a\n", "kazma_cli/new.py": "new\n"}
ARCHIVE = "kazma-0.21.1.tar.gz"


class _GitHub(ThreadingHTTPServer):  # the newest release and its files, with what may go wrong
    def __init__(self, folder: Path) -> None:
        super().__init__(("127.0.0.1", 0), _Answer)
        self.folder, self.base = folder, f"http://127.0.0.1:{self.server_port}"
        self.answer, self.cut, self.asked = (404, b""), set(), []
        self.routes: dict[str, tuple[int, bytes, str | None]] = {}

    def release(self, version: str = "0.21.1", *, files: dict[str, str] | None = None, archive: bytes = b"",
                listed: str = "", bundle: bytes = b"", missing: str = "", cut: str = "") -> None:
        source, wheel = f"kazma-{version}.tar.gz", f"kazma-{version}-py3-none-any.whl"
        archive = archive or _archive(self.folder, version, files or NEW).read_bytes()
        sums = f"{listed or hashlib.sha256(archive).hexdigest()}  {source}\n"
        contents = {source: archive, wheel: b"", "SHA256SUMS": sums.encode()}
        if bundle:
            contents[f"{source}.sigstore.json"] = bundle
        assets = [{"name": name, "browser_download_url": f"{self.base}/download/{name}"} for name in contents]
        self.answer = (200, json.dumps({"tag_name": f"v{version}", "assets": assets}).encode())
        contents.pop(missing, None)
        # Build both ends of each redirect here. No request text goes into a header.
        self.routes.clear()
        for name, body in contents.items():
            stored = f"/stored/{name}"
            self.routes[f"/download/{name}"] = (302, b"", stored)
            self.routes[stored] = (200, body, None)
        self.cut = {cut}


class _Answer(BaseHTTPRequestHandler):
    log_message = Mock()  # nothing on the test's own output

    def do_GET(self) -> None:
        name = self.path.rsplit("/", 1)[-1]
        self.server.asked.append(name)
        if self.path == "/latest":
            status, body = self.server.answer
            location = None
        else:
            status, body, location = self.server.routes.get(self.path, (404, b"", None))
        self.send_response(status)
        if location:
            self.send_header("Location", location)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if name in self.server.cut:
            body, self.close_connection = body[: len(body) // 2], True
        self.wfile.write(body)


@pytest.fixture
def github(tmp_path, monkeypatch):
    with _GitHub(tmp_path) as server:
        threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
        monkeypatch.setattr(update, "_RELEASE_API", f"{server.base}/latest")
        monkeypatch.setattr(update, "_RELEASE_DOWNLOAD_PREFIXES", (f"{server.base}/download/",))
        yield server
        server.shutdown()


def test_only_a_listed_download_redirects_to_its_stored_asset(github):
    github.release()
    with httpx.Client(base_url=github.base, trust_env=False) as client:
        download = client.get(f"/download/{ARCHIVE}")
        assert download.status_code == 302 and download.headers["location"] == f"/stored/{ARCHIVE}"
        for path in ("/latest", f"/stored/{ARCHIVE}"):
            response = client.get(path)
            assert response.status_code == 200 and "location" not in response.headers
        for path in ("/download/unknown", f"/download/extra/{ARCHIVE}", "/download/latest", f"/other/{ARCHIVE}"):
            response = client.get(path)
            assert response.status_code == 404 and "location" not in response.headers


def _files(folder: Path) -> dict[str, bytes]:
    found = (path for path in folder.rglob("*") if path.is_file())
    return {path.relative_to(folder).as_posix(): path.read_bytes().replace(b"\r\n", b"\n") for path in found}


@pytest.fixture
def kazma(tmp_path, monkeypatch):
    """A release install of v0.21.0: ``installs`` has the version on disk at each package install."""
    root = tmp_path / "Kazma"
    _install(root, "0.21.0", {"kazma_cli/a.py": "old a\n", "kazma_cli/gone.py": "gone\n"})
    install = SimpleNamespace(root=root, outcomes=[], installs=[],
                              version=lambda: (root / "pyproject.toml").read_text(encoding="utf-8").split('"')[1])

    def packages(cwd: str) -> bool:
        assert Path(cwd) == root
        install.installs.append(install.version())
        return install.outcomes.pop(0)

    (temp := tmp_path / "temp").mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    monkeypatch.setenv("KAZMA_DATA_DIR", str(root / "kazma-data"))
    for name, answer in {"_find_git_root": None, "_find_release_root": root, "_bring_along": True,
                         "_is_server_running": False, "_launchers_in_use": [], "_install_root": root,
                         "_reinstall_local": True, "persist_extras": None}.items():
        monkeypatch.setattr(update, name, lambda *_args, answer=answer: answer)
    monkeypatch.setattr(update, "_get_version", install.version)
    monkeypatch.setattr(update, "_reinstall_via_subprocess", packages)
    return install


def _update(capsys, *flags: str) -> tuple[int, str]:
    """Run the command as the owner does: its exit status (130: cut off) and what it printed, on one line."""
    status = 0
    try:
        update.run(list(flags))
    except (SystemExit, KeyboardInterrupt) as stop:
        status = int(getattr(stop, "code", 130) or 0)
    return status, " ".join(capsys.readouterr().out.split())


def test_a_good_release_replaces_kazma_and_nothing_of_the_owners(kazma, github, tmp_path, capsys):
    github.release()
    kazma.outcomes = [True]
    (older := kazma.root / ".kazma/update/backup-0.20.0-20261101-120000").mkdir(parents=True)
    before = _files(kazma.root)
    status, said = _update(capsys, "-y")
    now = _files(kazma.root)
    assert status == 0 and "Update complete! Now at v0.21.1" in said and kazma.installs == ["0.21.1"]
    assert b"old a\n" in now.values() and not older.exists(), "the newest backup is kept, and no other"
    assert now["kazma_cli/a.py"] == b"new a\n" and "kazma_cli/new.py" in now and "kazma_cli/gone.py" not in now
    assert all(now[mine] == before[mine] for mine in (".env", "kazma-data/memory.db", "notes.txt", ".venv/marker"))
    assert not _files(tmp_path / "temp"), "the download is left behind"


@pytest.mark.parametrize("wrong, reason", [
    ({"cut": ARCHIVE}, "could not be downloaded"),
    ({"missing": ARCHIVE}, "could not be downloaded"),
    ({"missing": "SHA256SUMS"}, "SHA256SUMS does not list the source archive"),
    ({"listed": "0" * 64}, "does not match the release's SHA-256"),
    ({"files": {**NEW, "../../evil.py": "evil"}}, "a member outside the archive's folder"),
    # From 0.21.2 on a release must be signed by Kazma's own workflow.
    ({"version": "0.22.0"}, "carries no Sigstore signature"),
    ({"version": "0.22.0", "bundle": OTHER_BUNDLE.read_bytes()}, "Sigstore signature does not hold"),
    # Kazma's own checksums: signed by its workflow, and no archive.
    ({"version": "0.22.0", "archive": SUMS.read_bytes(), "bundle": SUMS_BUNDLE.read_bytes()}, "not a readable archive"),
])
def test_a_bad_download_leaves_kazma_alone_and_says_why(kazma, github, monkeypatch, tmp_path, capsys, wrong, reason):
    monkeypatch.setattr(release_signature, "_production_verifier", _recorded_verifier)  # no network
    github.release(**wrong)
    before = _files(tmp_path)  # the install, its neighbours and the temporary folder
    status, said = _update(capsys, "-y")
    assert status == 1 and "Update complete" not in said and kazma.installs == [] and _files(tmp_path) == before
    page = f"Release: https://github.com/KazmaAI/kazma/releases/tag/v{wrong.get('version', '0.21.1')}"
    assert reason in said and page in said
    if "could not be downloaded" in said:
        assert "-m kazma_cli update -y" in said and "تعذّر تنزيل الإصدار" in said and github.base not in said


@pytest.mark.parametrize("latest, flags, end", [
    ("0.21.0", ["-y"], "Already up to date."), ("0.20.9", ["-y"], "Already up to date."),
    ("0.21.1", ["--check"], "--check mode: not installing."), ("0.21.1", [], "Update cancelled."),
])
def test_no_newer_release_a_look_and_a_no_change_nothing(kazma, github, monkeypatch, capsys, latest, flags, end):
    github.release(latest)
    before, asked = _files(kazma.root), []
    monkeypatch.setattr(update, "_confirm", lambda prompt: bool(asked.append(prompt)))
    status, said = _update(capsys, *flags)
    assert status == 0 and "Current: v0.21.0" in said and said.endswith(end)
    assert ("Update available! v0.21.0 -> v0.21.1" in said) is (latest == "0.21.1")
    assert ["from v0.21.0 to v0.21.1" in prompt for prompt in asked] == ([] if flags else [True])
    assert _files(kazma.root) == before and f"kazma-{latest}.tar.gz" not in github.asked


@pytest.mark.parametrize("status, body, cut, told", [
    (403, b'{"message": "API rate limit exceeded"}', False, "Could not read the latest release"),
    (500, b"", False, "Could not read the latest release"),
    (200, b"<html>Sign in to the hotel network</html>", False, "Could not read the latest release"),
    (200, b'{"tag_name": "v0.21.1", "assets": []}', True, "Could not read the latest release"),
    (200, b'{"tag_name": "nightly", "assets": []}', False, "The newest release cannot be installed"),
    (200, b'{"tag_name": "v0.21.1", "assets": []}', False, "Not updating to v0.21.1: the release has no source"),
])
def test_no_usable_answer_from_github_is_never_up_to_date(kazma, github, capsys, status, body, cut, told):
    github.answer, github.cut = (status, body), {"latest"} if cut else set()
    before = _files(kazma.root)
    ended, said = _update(capsys, "-y")
    assert ended == 1 and told in said and "https://github.com/KazmaAI/kazma/releases" in said
    assert "up to date" not in said and "Update complete" not in said and _files(kazma.root) == before


@pytest.mark.parametrize("old_packages_back", [True, False])
def test_packages_that_do_not_install_bring_the_old_kazma_back(kazma, github, capsys, old_packages_back):
    github.release()
    kazma.outcomes = [False, old_packages_back]
    before = _files(kazma.root)
    status, said = _update(capsys, "-y")
    assert status == 1 and "Kazma stays at v0.21.0." in said and "Update complete" not in said
    after = {name: data for name, data in _files(kazma.root).items() if not name.startswith(".kazma/")}
    assert (after.pop("kazma-data/update-state.json", None) is None) is old_packages_back
    assert after == before and kazma.installs == ["0.21.1", "0.21.0"]
    assert ("-m kazma_cli update --reinstall -y" in said) is not old_packages_back


@pytest.fixture
def cut_off(monkeypatch, capsys):
    """An update that stops in this step: the computer goes off, or the owner presses Ctrl+C."""
    minutes = itertools.count(10)  # a backup is named for its second; the owner is slower than this test
    monkeypatch.setattr(release_tree, "time", SimpleNamespace(strftime=lambda _form: f"20261225-12{next(minutes)}00"))
    def cut_off(step: str, *flags: str, how=KeyboardInterrupt, back=None) -> tuple[int, str]:
        owner, works = (release_tree, 3) if step == "_move" else (update, 0)
        steps = iter([getattr(owner, step)] * works)
        with monkeypatch.context() as cut:
            cut.setattr(owner, step, lambda *args: next(steps, Mock(side_effect=how))(*args))
            cut.setattr(release_tree, "rollback", Mock(side_effect=back))  # a computer that is off puts nothing back
            return _update(capsys, *flags, "-y")
    return cut_off


@pytest.mark.parametrize("step", ["_move", "_reinstall_via_subprocess"])
def test_a_cut_off_update_is_finished_by_the_next_one(kazma, github, cut_off, capsys, step):
    """The version on disk is new already, so the next update called half a Kazma up to date."""
    github.release()
    assert cut_off(step)[0] == 130 and kazma.version() == "0.21.1"
    assert (kazma.root / "kazma_cli/a.py").exists() is (step != "_move")
    # A look does not finish it, and neither does an attempt that breaks off or whose packages fail.
    github.cut, kazma.outcomes = {ARCHIVE}, [False, True, True]
    for flag, ended in (("--check", 0), ("-y", 1), ("-y", 1)):
        status, said = _update(capsys, flag)
        assert status == ended and "The last update was cut off" in said
        assert "up to date" not in said and "Kazma stays at" not in said
        github.cut = set() if ended else github.cut
    status, said = _update(capsys, "-y")
    assert status == 0 and "Update complete! Now at v0.21.1" in said and kazma.installs == ["0.21.1"] * 3
    now = _files(kazma.root)
    assert now["kazma_cli/a.py"] == b"new a\n" and "kazma_cli/new.py" in now and "kazma_cli/gone.py" not in now
    assert b"old a\n" in now.values(), "the cut-off update's backup holds the files before it"
    assert "Already up to date." in _update(capsys, "-y")[1]


def test_a_whole_kazma_is_not_called_cut_off(kazma, github, cut_off, monkeypatch, capsys):
    github.release()
    cut_off("_reinstall_via_subprocess")
    with monkeypatch.context() as slow:  # all is installed, and Kazma itself does not answer yet
        slow.setattr(update, "_install_held", lambda command, install: "not_back")
        assert _update(capsys, "-y")[0] == 1
    assert "Already up to date." in _update(capsys, "--check")[1]
    cut_off("_reinstall_via_subprocess", "--force")  # and the owner repairs the packages alone
    assert "Reinstall complete." in _update(capsys, "--reinstall", "-y")[1]
    assert cut_off("_download_source", "--force")[0] == 130
    assert "Already up to date." in _update(capsys, "--check")[1]


def test_files_that_cannot_be_put_back_are_not_called_unchanged(kazma, github, cut_off, monkeypatch, capsys):
    github.release()
    with monkeypatch.context() as full:  # no room left on the disk, and what was moved is back
        full.setattr(release_tree, "apply_archive", Mock(side_effect=OSError))
        assert "nothing was changed" in _update(capsys, "-y")[1]
    assert not update._update_state_path(str(kazma.root)).exists()
    status, said = cut_off("_move", how=PermissionError, back=PermissionError)  # a virus scanner holds them
    assert status == 1 and "only partly in place" in said and "nothing was changed" not in said
    _update(capsys, "--reinstall", "-y")  # new packages do not bring the missing files
    assert "The last update was cut off" in _update(capsys, "--check")[1]
    update._update_state_path(str(kazma.root)).write_bytes(b"\0" * 9)  # the power went before this was on the disk
    assert "The last update was cut off" in _update(capsys, "--check")[1]
    github.release("0.22.0")
    assert "Update available! v0.21.1 -> v0.22.0" in _update(capsys, "--check")[1]
