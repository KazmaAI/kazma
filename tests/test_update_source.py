"""Update sources are compared by host and repository."""
from __future__ import annotations

from subprocess import CompletedProcess
from types import SimpleNamespace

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
    assert "KAZMA_UPDATE_REMOTE_ALLOWLIST=other.test/org/repo" in output


@pytest.mark.parametrize("entry", [
    "github.com/org/fork.git/", "github.com/org/fork/", "https://github.com/org/fork.git",
    "ssh://git@github.com/org/fork", "git@github.com:org/fork.git",
])
def test_entry_forms(monkeypatch, entry):
    assert _origin(monkeypatch, "https://github.com/Org/Fork.git", entry)


@pytest.mark.parametrize("url", [
    "https://git.example:8443/org/Fork.git", "ssh://git@git.example:2222/org/Fork.git",
    "https://git.example/group/sub/Fork.git", "git@git.example:group/sub/Fork.git", "./Fork", "../Fork", "/srv/Fork", "D:/My mirrors/Fork",
])
def test_exact_sources(monkeypatch, url):
    assert _origin(monkeypatch, url, url)
    assert not _origin(monkeypatch, url, url.lower())
    assert not _origin(monkeypatch, url + "2", url)


@pytest.mark.parametrize("url", [
    "http://git.example/o/r", "git://git.example/o/r", "ext::example",
    "https://user@git.example:8443/o/r", "ssh://git:sample@git.example:2222/o/r",
    "file:///a\\b", "https://git.example/o/../r", "https://git.example:bad/o/r",
    "git.example/group/sub/fork", *["https://git.example:8443/o/r" + c + "x" for c in " \t\n\\%?#\u00e9"],
])
def test_address_requirements(monkeypatch, url):
    assert not _origin(monkeypatch, url, url)


@pytest.mark.parametrize("url", [
    "https://github.com:8443", "ssh://git@github.com:2222", "ssh://other@github.com",
    "https://one@two@github.com", *["https://a" + c + "@github.com" for c in "?#\\"],
])
def test_standard_authority(monkeypatch, url):
    assert not _origin(monkeypatch, url + "/KazmaAI/kazma")


@pytest.mark.parametrize("name", [
    "bad..host/o/r", "-host/o/r", "bad_host/o/r", "host/../r", "host/o/..", "host/o/!", "host//r",
])
def test_repository_names(monkeypatch, name):
    assert not _origin(monkeypatch, "https://" + name, name)


@pytest.mark.parametrize("url", [
    "https://u:hid/den@git.example/a/b", "ssh://u:hidden@git.example/a/b", "u:hidden@git.example:a/b",
    "https://git.example/a/hidden\x1b[2J",
])
def test_hidden_parts(url):
    assert "den" not in update._shown_remote(url)


def test_readable_sources(monkeypatch):
    assert not _origin(monkeypatch, "github.com/KazmaAI/kazma")  # a folder: a bare name counts only in the list
    assert not _origin(monkeypatch, "ext::example", "yourfork")
    assert not _origin(monkeypatch, "sam@github.com:KazmaAI/kazma", "https://github.com/KazmaAI/kazma")


@pytest.mark.parametrize(("url", "hint"), [
    ("", "no readable origin"), ("https://sample@code.example/a/b", "KAZMA_UPDATE_REMOTE_ALLOWLIST=code.example/a/b"),
    ("/srv/mirror", "KAZMA_UPDATE_REMOTE_ALLOWLIST=/srv/mirror"),
    ("https://code.example:8443/a/b", "KAZMA_UPDATE_REMOTE_ALLOWLIST=https://code.example:8443/a/b"),
    ("http://github.com/KazmaAI/kazma.git", "git remote set-url origin https://github.com/KazmaAI/kazma.git"),
    ("https://sample@github.com/KazmaAI/kazma", "git fetch failed"),
])
def test_install_source(monkeypatch, capsys, url, hint):
    calls = []

    def run(cmd, cwd):
        calls.append(cmd[1])
        return CompletedProcess(cmd, 0 if cmd[1] == "remote" else 1, url + "\n", "offline " + url)

    monkeypatch.setenv("KAZMA_UPDATE_REMOTE_ALLOWLIST", "")
    monkeypatch.setattr(update, "_run_cmd", run)
    monkeypatch.setattr(update, "_find_git_root", lambda: "checkout")
    monkeypatch.setattr(update, "_launcher_refusal", lambda command: None)
    monkeypatch.setattr(update, "_ServerHold", lambda command: SimpleNamespace(preview=lambda: (True, "")))
    monkeypatch.setattr(update, "_read_update_state", lambda cwd: {})
    monkeypatch.setattr(update, "_preflight_git", lambda *a, **kw: (True, "main"))
    monkeypatch.setattr(update, "_checkout_head", lambda cwd: "abc")
    monkeypatch.setattr(update, "_write_update_state", lambda *a, **kw: None)
    monkeypatch.setattr(update, "_git_status_porcelain", lambda cwd: "")
    monkeypatch.setattr(update, "_nothing_changed", lambda *a: False)
    assert update.do_git_update() is False
    assert calls == (["remote", "fetch"] if hint == "git fetch failed" else ["remote"])
    output = capsys.readouterr().out
    assert hint in output and "sample" not in output
    if url:
        assert url.replace("sample@", "").split("://")[-1] in output
