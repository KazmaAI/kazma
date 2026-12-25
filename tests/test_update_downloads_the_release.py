"""``kazma update`` on a release install, from the question to GitHub to the last file.

The Windows installer's Kazma has no git: the update downloads the release's source archive
and lays it over the install. A download that breaks off, or an archive that is not Kazma's,
must leave the owner's working Kazma as it was, and tell the owner what happened and where to go.
An owner told "up to date" because GitHub refused to answer would stay on an old Kazma for good.

A stand-in GitHub on this machine serves the releases over real HTTP. Only the package install,
the last step, is recorded instead of run.
"""

from __future__ import annotations

import hashlib
import io
import json
import tarfile
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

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

    def release(self, version: str, archive: bytes, *, listed: str = "", bundle: bytes = b"") -> None:
        source, wheel = f"kazma-{version}.tar.gz", f"kazma-{version}-py3-none-any.whl"
        sums = f"{listed or hashlib.sha256(archive).hexdigest()}  {source}\n"
        self.files = {source: archive, wheel: b"", "SHA256SUMS": sums.encode()}
        if bundle:
            self.files[f"{source}.sigstore.json"] = bundle
        assets = [{"name": name, "browser_download_url": f"{self.base}/download/{name}"} for name in self.files]
        self.answer = (200, json.dumps({"tag_name": f"v{version}", "assets": assets}).encode())


class _Answer(BaseHTTPRequestHandler):
    server: _GitHub

    def do_GET(self) -> None:
        name = self.path.rsplit("/", 1)[-1]
        self.server.asked.append(name)
        if self.path.startswith("/download/") and name in self.server.files:
            # GitHub sends every download on to another address.
            self.send_response(302)
            self.send_header("Location", f"/stored/{name}")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        status, body = self.server.answer if name == "latest" else (200, self.server.files.get(name, b""))
        if name != "latest" and name not in self.server.files:
            status = 404
        self.send_response(status)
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


class _Install:
    """A release install of v0.21.0 and what its package install was asked."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.outcomes: list[bool] = []
        #: The version on disk at each package install.
        self.installs: list[str] = []

    def version(self) -> str:
        return (self.root / "pyproject.toml").read_text(encoding="utf-8").split('"')[1]

    def packages(self, cwd: str) -> bool:
        assert Path(cwd) == self.root
        self.installs.append(self.version())
        return self.outcomes.pop(0)


@pytest.fixture
def kazma(tmp_path, monkeypatch):
    root = tmp_path / "Kazma"
    shipped = {"pyproject.toml": 'version = "0.21.0"\n', "kazma_cli/a.py": "old a\n", "kazma_cli/gone.py": "gone\n"}
    for name, text in {**shipped, ".env": "MINE=1\n", "kazma-data/memory.db": "data", "notes.txt": "mine"}.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8", newline="\n")
    release_tree.write_marker(root, "0.21.0", list(shipped))
    install = _Install(root)
    (tmp_path / "temp").mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "temp"))
    monkeypatch.setenv("KAZMA_DATA_DIR", str(root / "kazma-data"))
    monkeypatch.setattr(update, "_find_git_root", lambda: None)
    monkeypatch.setattr(update, "_find_release_root", lambda: root)
    monkeypatch.setattr(update, "_get_version", install.version)
    monkeypatch.setattr(update, "_reinstall_via_subprocess", install.packages)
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
    _good(github)
    kazma.outcomes = [True]
    status, said = _update(capsys, "-y")
    assert status == 0 and "Update complete! Now at v0.21.1" in said
    assert kazma.installs == ["0.21.1"]
    now = _files(kazma.root)
    assert now["kazma_cli/a.py"] == b"new a\n" and now["kazma_cli/new.py"] == b"new\n"
    assert "kazma_cli/gone.py" not in now
    assert (now[".env"], now["kazma-data/memory.db"], now["notes.txt"]) == (b"MINE=1\n", b"data", b"mine")
    assert not _files(tmp_path / "temp"), "the download is left behind"


def _good(github: _GitHub, version: str = "0.21.1") -> None:
    github.release(version, _archive(version, NEW))


def _cut_in_the_middle(github: _GitHub) -> None:
    _good(github)
    github.cut.add("kazma-0.21.1.tar.gz")


def _gone(github: _GitHub) -> None:
    _good(github)
    del github.files["kazma-0.21.1.tar.gz"]


def _another_checksum(github: _GitHub) -> None:
    github.release("0.21.1", _archive("0.21.1", NEW), listed="0" * 64)


def _no_checksums(github: _GitHub) -> None:
    _good(github)
    del github.files["SHA256SUMS"]


def _no_signature(github: _GitHub) -> None:
    _good(github, "0.22.0")


def _signed_by_another_project(github: _GitHub) -> None:
    bundle = (SIGNED / "rfc8785-0.1.4-py3-none-any.whl.sigstore.json").read_bytes()
    github.release("0.22.0", _archive("0.22.0", NEW), bundle=bundle)


def _a_path_outside(github: _GitHub) -> None:
    github.release("0.21.1", _archive("0.21.1", {**NEW, "../../evil.py": "evil"}))


def _signed_and_no_archive(github: _GitHub) -> None:
    signed = SIGNED / "kazma-0.11.0-SHA256SUMS"
    github.release("0.22.0", signed.read_bytes(), bundle=(SIGNED / f"{signed.name}.sigstore.json").read_bytes())


@pytest.fixture
def recorded_trust(monkeypatch):
    """Sigstore's root of trust as recorded with the fixtures: no network."""
    pytest.importorskip("sigstore")
    from sigstore.models import TrustedRoot
    from sigstore.verify import Verifier

    root = TrustedRoot.from_file(str(SIGNED / "trusted_root.json"))
    monkeypatch.setattr(release_signature, "_production_verifier", lambda: Verifier(trusted_root=root))


@pytest.mark.parametrize("wrong, reason", [
    (_cut_in_the_middle, "could not be downloaded"),
    (_gone, "could not be downloaded"),
    (_no_checksums, "SHA256SUMS does not list the source archive"),
    (_another_checksum, "does not match the release's SHA-256"),
    (_no_signature, "carries no Sigstore signature"),
    (_signed_by_another_project, "Sigstore signature does not hold"),
    (_a_path_outside, "a member outside the archive's folder"),
    (_signed_and_no_archive, "not a readable archive"),
])
def test_a_bad_download_leaves_the_working_kazma_alone_and_says_why(
    kazma, github, recorded_trust, tmp_path, capsys, wrong, reason,
):
    wrong(github)
    before = _files(tmp_path)
    status, said = _update(capsys, "-y")
    assert status == 1 and "Update complete" not in said
    assert _files(tmp_path) == before, "the install, its neighbours and the temporary folder"
    assert kazma.installs == []
    version = "0.21.1" if "0.21.1" in said else "0.22.0"
    assert reason in said and f"Release: https://github.com/KazmaAI/kazma/releases/tag/v{version}" in said
    if "could not be downloaded" in said:
        assert "-m kazma_cli update -y" in said and "تعذّر تنزيل الإصدار" in said


@pytest.mark.parametrize("latest, current", [("0.21.0", "0.21.0"), ("0.20.9", "0.21.0")])
def test_no_newer_release_downloads_nothing(kazma, github, capsys, latest, current):
    _good(github, latest)
    before = _files(kazma.root)
    status, said = _update(capsys, "-y")
    assert status == 0 and "Already up to date." in said and f"Current: v{current}" in said
    assert _files(kazma.root) == before and f"kazma-{latest}.tar.gz" not in github.asked


def test_check_and_a_no_say_there_is_an_update_and_change_nothing(kazma, github, monkeypatch, capsys):
    _good(github)
    before = _files(kazma.root)
    asked: list[str] = []
    monkeypatch.setattr(update, "_confirm", lambda prompt: bool(asked.append(prompt)))
    for flags, end in ((("--check",), "--check mode: not installing."), ((), "Update cancelled.")):
        status, said = _update(capsys, *flags)
        assert status == 0 and "Update available! v0.21.0 -> v0.21.1" in said and said.endswith(end)
    assert len(asked) == 1 and "from v0.21.0 to v0.21.1" in asked[0]
    assert _files(kazma.root) == before and "kazma-0.21.1.tar.gz" not in github.asked


@pytest.mark.parametrize("status, body, cut, told", [
    (403, b'{"message": "API rate limit exceeded"}', False, "Could not read the latest release from GitHub."),
    (500, b"", False, "Could not read the latest release from GitHub."),
    (200, b"<html>Sign in to the hotel network</html>", False, "Could not read the latest release from GitHub."),
    (200, b'{"tag_name": "v0.21.1", "assets": []}', True, "Could not read the latest release from GitHub."),
    (200, b'{"tag_name": "nightly", "assets": []}', False, "The newest release cannot be installed"),
    (200, b'{"tag_name": "v0.21.1", "assets": []}', False, "Not updating to v0.21.1: the release has no source"),
], ids=["rate limit", "server error", "not GitHub's page", "broken off", "no version", "no files"])
def test_no_usable_answer_from_github_is_never_up_to_date(kazma, github, capsys, status, body, cut, told):
    github.answer = (status, body)
    github.cut = {"latest"} if cut else set()
    before = _files(kazma.root)
    ended, said = _update(capsys, "-y")
    assert ended == 1 and told in said and "https://github.com/KazmaAI/kazma/releases" in said
    assert "up to date" not in said and "Update complete" not in said
    assert _files(kazma.root) == before and kazma.installs == []


@pytest.mark.parametrize("old_packages_back", [True, False])
def test_packages_that_do_not_install_bring_the_old_kazma_back(kazma, github, capsys, old_packages_back):
    _good(github)
    kazma.outcomes = [False, old_packages_back]
    before = _files(kazma.root)
    status, said = _update(capsys, "-y")
    assert status == 1 and "Kazma stays at v0.21.0." in said and "Update complete" not in said
    after = {name: data for name, data in _files(kazma.root).items() if not name.startswith(".kazma/")}
    assert after == before and kazma.installs == ["0.21.1", "0.21.0"]
    assert ("-m kazma_cli update --reinstall -y" in said) is not old_packages_back
