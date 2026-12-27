"""Engine maintenance with a fake WSL machine only."""
from __future__ import annotations

from subprocess import CompletedProcess
from types import SimpleNamespace

import pytest

from kazma_cli import setup
from kazma_core import container_engine_setup as ces


def test_check_versions(monkeypatch, capsys):
    calls = []

    def engine(options):
        def run(argv, **kw):
            calls.append(argv)
            assert argv[:5] == ["wsl.exe", "-d", ces.DISTRO, "-u", "root"]
            assert b"\r" not in kw["input"]
            return CompletedProcess(argv, 0, b"Docker installed 1 newest 2\ncontainerd installed 3 newest 4\nUPDATE_AVAILABLE\n", b"")

        return original(options, platform=SimpleNamespace(os="windows"), run=run)

    original = setup._setup_engine
    monkeypatch.setattr(setup, "_setup_engine", engine)
    monkeypatch.setattr(setup, "_upgrade_refusal", lambda **kw: "", raising=True)
    assert setup.run(["engine", "--upgrade", "--check"]) == 0
    assert [a[-1] for a in calls] == ["versions"]
    out = capsys.readouterr().out
    assert "Docker installed 1 newest 2" in out and "containerd installed 3 newest 4" in out


@pytest.mark.parametrize("case", ["success", "decline", "busy", "force", "missing", "down", "rules", "helpers",
                                  "interrupt", "failed", "current", "offline"])
def test_maintenance(case, monkeypatch, capsys):
    from kazma_cli import update
    from kazma_core import container_engine, docker_cli, engine_move

    monkeypatch.setattr(container_engine, "apply_engine_setting", lambda: None)
    monkeypatch.setattr(container_engine, "_recorded_engine", lambda: "kazma")
    monkeypatch.setattr(docker_cli, "engine_in_force", lambda: "kazma")
    monkeypatch.setattr(engine_move, "Journal", lambda: SimpleNamespace(unfinished=lambda: False))
    guard = SimpleNamespace(read_pause=lambda: None, health_url=lambda **kw: "fake",
                            _wait_until_idle=lambda *a, **kw: case not in ("busy", "force"))
    monkeypatch.setattr(update, "_find_git_root", lambda: "fake")
    monkeypatch.setattr(update, "_load_guard", lambda root: guard)
    monkeypatch.setattr(ces, "egress_rules_in_effect", lambda run: case != "rules")
    monkeypatch.setattr(ces, "_stop_helpers_current", lambda: case != "helpers")
    modes = []

    def run(argv, **kw):
        mode = argv[-1]
        modes.append(mode)
        assert argv[2] == ces.DISTRO and b"\r" not in kw["input"]
        if mode == "versions":
            if case == "offline":
                return CompletedProcess(argv, 1, b"", b"unreachable")
            output = b"CURRENT" if case == "current" else b"UPDATE_AVAILABLE"
        elif mode == "hold":
            output = b"PACKAGES_HELD"
        else:
            assert mode == "upgrade"
            if case == "interrupt":
                raise KeyboardInterrupt
            if case == "failed":
                return CompletedProcess(argv, 1, b"PACKAGES_HELD\n", b"failure")
            output = b"PACKAGES_HELD\nUPGRADED"
        return CompletedProcess(argv, 0, output, b"")

    def docker(*args, **kw):
        if "upgrade" in modes and case in ("down", "missing"):
            return (1, "") if case == "down" else (0, "search")
        return 0, "search\ndb\ngraph"

    monkeypatch.setattr(ces, "_docker", docker)
    monkeypatch.setattr(ces, "time", SimpleNamespace(monotonic=iter([0, 121]).__next__))
    options = SimpleNamespace(upgrade=True, check=False, dry_run=False, remove=False, force=case == "force",
                              move_from_desktop=False, yes=case != "decline")
    code = setup._setup_engine(options, run=run, platform=SimpleNamespace(os="windows"), ask=lambda _: "n")
    out = capsys.readouterr().out
    assert (code == 0) == (case in ("success", "force", "decline", "current"))
    assert ("upgrade" in modes) == (case not in ("decline", "busy", "current", "offline"))
    assert ("hold" in modes) == (case == "interrupt")
    if case in ("missing", "down"):
        assert "db" in out and "graph" in out
    if case == "decline":
        assert "3 running" in out
    assert ("up to date and answering" in out) == (case in ("success", "force"))


@pytest.mark.parametrize("case", ["ok", "fail", "signal", "extra", "versions"])
def test_package_scope_and_cleanup(case, tmp_path):
    import subprocess

    from tests.test_engine_clean_shutdown import _bash

    marks = []

    def fake(argv, **kw):
        script = kw["input"].decode().replace("exec 9</etc/apt", "exec 9</dev/null")
        fakes = r"""
flock() { :; }
kazma_key_fingerprints() { echo "$DOCKER_KEY_FINGERPRINT"; }
dpkg-query() { if [[ $2 == *Status* ]]; then echo 'install ok installed=2'; else echo 1; fi; }
dpkg() { :; }
apt-cache() { echo 'name | 2 | repo'; }
apt-get() {
  if [[ $* == *' -s '* && $case == extra ]]; then echo 'Inst unrelated'; fi
  if [[ $* == *--no-download* ]]; then
    if [[ $case == fail ]]; then return 2; fi
    if [[ $case == signal ]]; then kill -TERM $$; fi
  fi
}
apt-mark() {
  if [[ $1 == showhold ]]; then printf '%s\n' "${packages[@]}"; else echo "$*" >&2; fi
}
systemctl() { echo "$*" >&2; }
"""
        script = script.replace("export LC_ALL", "case=" + case + "\n" + fakes + "\nexport LC_ALL")
        result = subprocess.run([_bash(), "-s", "--", argv[-1]], input=script.encode(), capture_output=True,
                              cwd=tmp_path, timeout=15, check=False)

        marks.extend(result.stderr.decode().splitlines())
        return result

    code, _ = ces._packages(fake, "versions" if case == "versions" else "upgrade")
    assert (code == 0) == (case in ("ok", "versions"))
    packages = "docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin"
    expected = [] if case in ("versions", "extra") else ["unhold " + packages, "hold " + packages]
    assert marks == expected + (["restart docker.service"] if case == "ok" else [])
    assert "kazma setup engine --upgrade" in ces._asset("setup-engine.sh")


@pytest.mark.parametrize("case", ["linux", "move", "desktop", "other", "pause"])
def test_wrong_engine_or_maintenance(case, monkeypatch):
    from kazma_cli import update
    from kazma_core import container_engine, docker_cli, engine_move

    monkeypatch.setattr(engine_move, "Journal", lambda: SimpleNamespace(unfinished=lambda: case == "move"))
    monkeypatch.setattr(container_engine, "apply_engine_setting", lambda: None)
    monkeypatch.setattr(container_engine, "_recorded_engine", lambda: "kazma")
    monkeypatch.setattr(docker_cli, "engine_in_force", lambda: "kazma" if case == "pause" else case)
    monkeypatch.setattr(update, "_find_git_root", lambda: "fake")
    monkeypatch.setattr(update, "_load_guard", lambda root: SimpleNamespace(read_pause=lambda: True))
    options = SimpleNamespace(upgrade=True, remove=False, dry_run=False, move_from_desktop=False, force=True)
    platform = SimpleNamespace(os="linux" if case == "linux" else "windows")
    assert setup._setup_engine(options, platform=platform, run=lambda *a, **kw: pytest.fail("ran WSL")) != 0
