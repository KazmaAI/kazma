"""Update sources are compared by host and repository."""
from __future__ import annotations

from subprocess import CompletedProcess

import pytest

from kazma_cli import update


def _origin(monkeypatch, url, allow=""):
    monkeypatch.setenv("KAZMA_UPDATE_REMOTE_ALLOWLIST", allow)

    def run(cmd, cwd):
        assert cmd == ["git", "remote", "get-url", "origin"]
        return CompletedProcess(cmd, 0, url + "\n")

    monkeypatch.setattr(update, "_run_cmd", run)
    return update._origin_is_trusted("checkout")[0]


def test_whole_repository(monkeypatch):
    assert not _origin(monkeypatch, "https://github.com/KazmaAI/kazma-extra")


@pytest.mark.parametrize("owner", ["KazmaAI", "Mubder"])
@pytest.mark.parametrize("address", [
    "https://GITHUB.com/{}/KAZMA", "https://user:sample@github.com:443/{}/kazma.git/",
    "https://sample@github.com/{}/kazma/", "git@github.com:{}/kazma.git",
    "ssh://git@github.com/{}/kazma.git", "ssh://git@ssh.github.com:443/{}/kazma.git",
])
def test_standard_sources(monkeypatch, owner, address):
    assert _origin(monkeypatch, address.format(owner))


@pytest.mark.parametrize("prefix", [
    "https://other", "https://other.test/", "http://", "git://", "file:///",
    "/", " https://", "https://bad\\", "https://%41@", "https://x\t@",
])
def test_source_address(monkeypatch, prefix):
    assert not _origin(monkeypatch, prefix + "github.com/KazmaAI/kazma")


@pytest.mark.parametrize("suffix", ["/extra", "?", "#", "%20", " ", "\n", "//"])
def test_repository_path(monkeypatch, suffix):
    assert not _origin(monkeypatch, "https://github.com/KazmaAI/kazma" + suffix)


def test_explicit_sources(monkeypatch):
    fork = "github.com/youruser/yourfork"
    assert _origin(monkeypatch, "https://" + fork + ".git", "invalid, " + fork)
    assert _origin(monkeypatch, "git@code.example:org/fork.git", "code.example/org/fork")
    for entry in ("yourfork", "github.com/youruser", "/youruser/yourfork"):
        assert not _origin(monkeypatch, "https://" + fork, entry)
    for url in ("https://github.com@other.test/youruser/yourfork", "https://" + fork + "2",
                "https://github.com/KazmaAI/kazma", "https://other.test/" + fork):
        assert not _origin(monkeypatch, url, fork)
    for path in ("/srv/Fork", "file:///srv/Fork", "C:/repo/Fork", "C:\\repo\\Fork"):
        assert _origin(monkeypatch, path, path)
        assert not _origin(monkeypatch, path.lower(), path)


def test_check_refuses_before_fetch(monkeypatch, capsys):
    monkeypatch.setattr(update, "_find_git_root", lambda: "checkout")
    assert not _origin(monkeypatch, "https://sample@other.test/org/repo")
    with pytest.raises(SystemExit):
        update._run_git_check_and_update("1", True, False, True)
    output = capsys.readouterr().out
    assert "host/owner/repository" in output
    assert "sample" not in output
