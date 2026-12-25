"""``kazma update`` on a release install, from the question to GitHub to the last file.

The Windows installer's Kazma has no git: the update downloads the release's source archive
and lays it over the install. A download that breaks off, or an archive that is not Kazma's,
must leave the owner's working Kazma as it was, and tell the owner what happened and where to go.
A stand-in GitHub on this machine serves the releases over real HTTP. Only the package install,
the last step, is recorded instead of run.
"""

from __future__ import annotations

import hashlib
import io
import itertools
import json
import tarfile
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from kazma_cli import release_signature, release_tree, update

SIGNED = Path(__file__).resolve().parent / "fixtures" / "release_signature"
NEW = {"kazma_cli/a.py": "new a\n", "kazma_cli/new.py": "new\n"}


def _archive(version: str, files: dict[str, str]) -> bytes:
    """A release's source archive; a name that starts with ``../`` leads outside its folder."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for name, text in {"pyproject.toml": f'version = "{version}"\n', **files}.items():
            info = tarfile.TarInfo(f"kazma-{version}/{name}")
            info.size = len(text)
            tar.addfile(info, io.BytesIO(text.encode()))
    return out.getvalue()


class _GitHub(ThreadingHTTPServer):
    """The newest release and its files, on this machine, with what may go wrong."""

    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Answer)
        self.base = f"http://127.0.0.1:{self.server_port}"
        self.answer: tuple[int, bytes] = (404, b"")
        self.files: dict[str, bytes] = {}
        self.cut: set[str] = set()
        self.asked: list[str] = []

    def release(self, version: str = "0.21.1", *, files: dict[str, str] | None = None, archive: bytes = b"",
                listed: str = "", bundle: bytes = b"", missing: str = "", cut: str = "") -> None:
        source, wheel = f"kazma-{version}.tar.gz", f"kazma-{version}-py3-none-any.whl"
        archive = archive or _archive(version, files or NEW)
        sums = f"{listed or hashlib.sha256(archive).hexdigest()}  {source}\n"
        self.files = {source: archive, wheel: b"", "SHA256SUMS": sums.encode()}
        if bundle:
            self.files[f"{source}.sigstore.json"] = bundle
        assets = [{"name": name, "browser_download_url": f"{self.base}/download/{name}"} for name in self.files]
        self.answer = (200, json.dumps({"tag_name": f"v{version}", "assets": assets}).encode())
        self.files.pop(missing, None)
        self.cut = {cut}


class _Answer(BaseHTTPRequestHandler):
    server: _GitHub

    def do_GET(self) -> None:
        name = self.path.rsplit("/", 1)[-1]
        self.server.asked.append(name)
        status, body = 200 if name in self.server.files else 404, self.server.files.get(name, b"")
        if name == "latest":
            status, body = self.server.answer
        elif status == 200 and self.path.startswith("/download/"):
            status, body = 302, b""  # GitHub sends every download on to another address
        self.send_response(status)
        if status == 302:
            self.send_header("Location", f"/stored/{name}")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if name in self.server.cut:
            body, self.close_connection = body[: len(body) // 2], True
        self.wfile.write(body)

    def log_message(self, *_args: object) -> None:
        """Say nothing on the test's own output."""


@pytest.fixture
def github(monkeypatch):
    server = _GitHub()
    threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
    monkeypatch.setattr(update, "_RELEASE_API", f"{server.base}/latest")
    monkeypatch.setattr(update, "_RELEASE_DOWNLOAD_PREFIXES", (f"{server.base}/download/",))
    yield server
    server.shutdown()
    server.server_close()


def _files(folder: Path) -> dict[str, bytes]:
    return {path.relative_to(folder).as_posix(): path.read_bytes() for path in folder.rglob("*") if path.is_file()}


@pytest.fixture
def kazma(tmp_path, monkeypatch):
    """A release install of v0.21.0: ``installs`` has the version on disk at each package install."""
    root = tmp_path / "Kazma"
    shipped = {"pyproject.toml": 'version = "0.21.0"\n', "kazma_cli/a.py": "old a\n", "kazma_cli/gone.py": "gone\n"}
    for name, text in {**shipped, ".env": "MINE=1\n", "kazma-data/memory.db": "data", "notes.txt": "mine"}.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8", newline="\n")
    release_tree.write_marker(root, "0.21.0", list(shipped))
    install = SimpleNamespace(root=root, outcomes=[], installs=[])
    install.version = lambda: (root / "pyproject.toml").read_text(encoding="utf-8").split('"')[1]

    def packages(cwd: str) -> bool:
        assert Path(cwd) == root
        install.installs.append(install.version())
        return install.outcomes.pop(0)

    (tmp_path / "temp").mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "temp"))
    monkeypatch.setenv("KAZMA_DATA_DIR", str(root / "kazma-data"))
    monkeypatch.setattr(update, "_find_git_root", lambda: None)
    monkeypatch.setattr(update, "_find_release_root", lambda: root)
    monkeypatch.setattr(update, "_get_version", install.version)
    monkeypatch.setattr(update, "_reinstall_via_subprocess", packages)
    monkeypatch.setattr(update, "_bring_along", lambda: True)
    monkeypatch.setattr(update, "_is_server_running", lambda port=None: False)
    monkeypatch.setattr(update, "_launchers_in_use", lambda: [])
    return install


def _update(capsys, *flags: str) -> tuple[int, str]:
    """Run the command as the owner does: its exit status and what it printed, on one line."""
    status = 0
    try:
        update.run(list(flags))
    except SystemExit as stop:
        status = int(stop.code or 0)
    return status, " ".join(capsys.readouterr().out.split())


def test_a_good_release_replaces_kazma_and_nothing_of_the_owners(kazma, github, tmp_path, capsys):
    github.release()
    kazma.outcomes = [True]
    status, said = _update(capsys, "-y")
    assert status == 0 and "Update complete! Now at v0.21.1" in said and kazma.installs == ["0.21.1"]
    now = _files(kazma.root)
    assert now["kazma_cli/a.py"] == b"new a\n" and "kazma_cli/new.py" in now and "kazma_cli/gone.py" not in now
    assert (now[".env"], now["kazma-data/memory.db"], now["notes.txt"]) == (b"MINE=1\n", b"data", b"mine")
    assert not _files(tmp_path / "temp"), "the download is left behind"


@pytest.fixture
def recorded_trust(monkeypatch):
    """Sigstore's root of trust as recorded with the fixtures: no network."""
    pytest.importorskip("sigstore")
    from sigstore.models import TrustedRoot
    from sigstore.verify import Verifier

    root = TrustedRoot.from_file(str(SIGNED / "trusted_root.json"))
    monkeypatch.setattr(release_signature, "_production_verifier", lambda: Verifier(trusted_root=root))


ARCHIVE = "kazma-0.21.1.tar.gz"
#: Signed by Kazma's workflow, and no archive.
SUMS, SUMS_BUNDLE = (SIGNED / f"kazma-0.11.0-SHA256SUMS{end}" for end in ("", ".sigstore.json"))


@pytest.mark.parametrize("wrong, reason", [
    ({"cut": ARCHIVE}, "could not be downloaded"),
    ({"missing": ARCHIVE}, "could not be downloaded"),
    ({"missing": "SHA256SUMS"}, "SHA256SUMS does not list the source archive"),
    ({"listed": "0" * 64}, "does not match the release's SHA-256"),
    ({"files": {**NEW, "../../evil.py": "evil"}}, "a member outside the archive's folder"),
    # From 0.21.2 on a release must be signed by Kazma's own workflow.
    ({"version": "0.22.0"}, "carries no Sigstore signature"),
    ({"version": "0.22.0", "bundle": (SIGNED / "rfc8785-0.1.4-py3-none-any.whl.sigstore.json").read_bytes()},
     "Sigstore signature does not hold"),
    ({"version": "0.22.0", "archive": SUMS.read_bytes(), "bundle": SUMS_BUNDLE.read_bytes()}, "not a readable archive"),
], ids=["cut in the middle", "gone", "no checksums", "another checksum", "a path outside", "not signed",
        "signed by another project", "signed and no archive"])
def test_a_bad_download_leaves_the_working_kazma_alone_and_says_why(
    kazma, github, recorded_trust, tmp_path, capsys, wrong, reason,
):
    github.release(**wrong)
    before = _files(tmp_path)
    status, said = _update(capsys, "-y")
    assert status == 1 and "Update complete" not in said and kazma.installs == []
    assert _files(tmp_path) == before, "the install, its neighbours and the temporary folder"
    page = f"Release: https://github.com/KazmaAI/kazma/releases/tag/v{wrong.get('version', '0.21.1')}"
    assert reason in said and page in said
    if "could not be downloaded" in said:
        assert "-m kazma_cli update -y" in said and "تعذّر تنزيل الإصدار" in said


@pytest.mark.parametrize("latest", ["0.21.0", "0.20.9"])
def test_no_newer_release_downloads_nothing(kazma, github, capsys, latest):
    github.release(latest)
    before = _files(kazma.root)
    status, said = _update(capsys, "-y")
    assert status == 0 and "Already up to date." in said and "Current: v0.21.0" in said
    assert _files(kazma.root) == before and f"kazma-{latest}.tar.gz" not in github.asked


def test_check_and_a_no_say_there_is_an_update_and_change_nothing(kazma, github, monkeypatch, capsys):
    github.release()
    before = _files(kazma.root)
    asked: list[str] = []
    monkeypatch.setattr(update, "_confirm", lambda prompt: bool(asked.append(prompt)))
    for flags, end in ((("--check",), "--check mode: not installing."), ((), "Update cancelled.")):
        status, said = _update(capsys, *flags)
        assert status == 0 and "Update available! v0.21.0 -> v0.21.1" in said and said.endswith(end)
    assert len(asked) == 1 and "from v0.21.0 to v0.21.1" in asked[0]
    assert _files(kazma.root) == before and ARCHIVE not in github.asked


@pytest.mark.parametrize("status, body, cut, told", [
    (403, b'{"message": "API rate limit exceeded"}', False, "Could not read the latest release"),
    (500, b"", False, "Could not read the latest release"),
    (200, b"<html>Sign in to the hotel network</html>", False, "Could not read the latest release"),
    (200, b'{"tag_name": "v0.21.1", "assets": []}', True, "Could not read the latest release"),
    (200, b'{"tag_name": "nightly", "assets": []}', False, "The newest release cannot be installed"),
    (200, b'{"tag_name": "v0.21.1", "assets": []}', False, "Not updating to v0.21.1: the release has no source"),
], ids=["rate limit", "server error", "not GitHub's page", "broken off", "no version", "no files"])
def test_no_usable_answer_from_github_is_never_up_to_date(kazma, github, capsys, status, body, cut, told):
    github.answer, github.cut = (status, body), {"latest"} if cut else set()
    before = _files(kazma.root)
    ended, said = _update(capsys, "-y")
    assert ended == 1 and told in said and "https://github.com/KazmaAI/kazma/releases" in said
    assert "up to date" not in said and "Update complete" not in said
    assert _files(kazma.root) == before and kazma.installs == []


@pytest.mark.parametrize("old_packages_back", [True, False])
def test_packages_that_do_not_install_bring_the_old_kazma_back(kazma, github, capsys, old_packages_back):
    github.release()
    kazma.outcomes = [False, old_packages_back]
    before = _files(kazma.root)
    status, said = _update(capsys, "-y")
    assert status == 1 and "Kazma stays at v0.21.0." in said and "Update complete" not in said
    after = {name: data for name, data in _files(kazma.root).items() if not name.startswith(".kazma/")}
    assert after == before and kazma.installs == ["0.21.1", "0.21.0"]
    assert ("-m kazma_cli update --reinstall -y" in said) is not old_packages_back


@pytest.mark.parametrize("during", ["files", "packages"])
def test_a_cut_off_update_is_finished_by_the_next_one(kazma, github, monkeypatch, capsys, during):
    """The version on disk is new already, so the next update called half a Kazma up to date."""
    github.release()
    minutes = itertools.count(10)  # a backup is named for its second; the owner is slower than this test
    monkeypatch.setattr(release_tree, "time", SimpleNamespace(strftime=lambda _form: f"20261225-12{next(minutes)}00"))
    move, moved = release_tree._move, []

    def move_three(src: Path, dst: Path) -> None:
        if len(moved) == 3:
            raise KeyboardInterrupt
        moved.append(dst)
        move(src, dst)

    with monkeypatch.context() as cut:
        if during == "files":
            cut.setattr(release_tree, "_move", move_three)
            cut.setattr(release_tree, "rollback", lambda applied: None)  # a computer that is off puts nothing back
        else:
            cut.setattr(update, "_reinstall_via_subprocess", Mock(side_effect=KeyboardInterrupt))
        with pytest.raises(KeyboardInterrupt):
            update.run(["-y"])
    assert kazma.version() == "0.21.1" and (kazma.root / "kazma_cli/a.py").exists() is (during == "packages")
    capsys.readouterr()

    # A look does not finish it, and neither does an attempt that breaks off.
    github.cut = {ARCHIVE}
    for flag, ended in (("--check", 0), ("-y", 1)):
        status, said = _update(capsys, flag)
        assert status == ended and "The last update was cut off" in said and "up to date" not in said
    assert kazma.installs == []

    github.cut, kazma.outcomes = set(), [True]
    status, said = _update(capsys, "-y")
    assert status == 0 and "Update complete! Now at v0.21.1" in said and kazma.installs == ["0.21.1"]
    now = _files(kazma.root)
    assert now["kazma_cli/a.py"] == b"new a\n" and "kazma_cli/new.py" in now and "kazma_cli/gone.py" not in now
    assert b"old a\n" in now.values(), "the backup of the cut-off update holds the files before it"
    assert "Already up to date." in _update(capsys, "-y")[1]
