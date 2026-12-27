"""The engine version check uses fake WSL and fake package tools."""
from __future__ import annotations

import subprocess
from functools import partial
from types import SimpleNamespace

import pytest

from kazma_cli import setup, update
from kazma_core import container_engine, docker_cli, engine_move
from kazma_core import container_engine_setup as ces
from tests.test_engine_clean_shutdown import _bash


def test_upgrade_alone(monkeypatch, capsys):
    original = setup._setup_engine
    monkeypatch.setattr(setup, "_setup_engine", lambda opts: original(opts, platform=SimpleNamespace(os="linux")))
    assert setup.run(["engine", "--upgrade"]) == 2
    assert "Only --upgrade --check is available" in capsys.readouterr().out
    with pytest.raises(SystemExit) as help_exit:
        setup.run(["engine", "--help"])
    assert help_exit.value.code == 0
    assert "only --upgrade --check is available" in " ".join(capsys.readouterr().out.split())


@pytest.mark.parametrize("case,code,words", [
    ("linux", 0, "system package manager"), ("macos", 0, "On macOS"),
    ("desktop", 0, "Docker Desktop"), ("other", 0, "engine administrator"),
    ("unrecorded", 0, "no recorded engine"), ("desktop-dry", 0, "Docker Desktop"),
    ("dry", 0, "Would check"), ("remove", 2, "separately"), ("move-from-desktop", 2, "separately"),
    ("paused", 0, "up to date and held"), ("moving", 0, "up to date and held"),
    ("trailing", 1, "incomplete"), ("short", 1, "incomplete"), ("unknown", 1, "incomplete"), ("offline", 1, "unreachable"),
])
def test_engine_check(case, code, words, monkeypatch, capsys):
    platform = SimpleNamespace(os=case if case in ("linux", "macos") else "windows")
    monkeypatch.setattr(container_engine, "apply_engine_setting", lambda: None)
    monkeypatch.setattr(container_engine, "_recorded_engine", lambda: "" if case == "unrecorded" else "kazma")
    engine = case.split("-")[0] if case in ("desktop", "desktop-dry", "other") else "kazma"
    monkeypatch.setattr(docker_cli, "engine_in_force", lambda: engine)
    monkeypatch.setattr(engine_move, "Journal", lambda: SimpleNamespace(unfinished=lambda: case == "moving"))
    monkeypatch.setattr(update, "_find_git_root", lambda: "fake")
    monkeypatch.setattr(update, "_load_guard", lambda root: SimpleNamespace(read_pause=lambda: case == "paused"))
    monkeypatch.setattr(update, "_is_server_running", lambda *a: pytest.fail("checked activity"))
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        assert argv == ["wsl.exe", "-d", docker_cli.KAZMA_DISTRO, "-u", "root", "--", "bash", "-s", "--", "versions"]
        assert b"\r" not in kw["input"]
        if case == "offline":
            return subprocess.CompletedProcess(argv, 1, b"", b"unreachable")
        tail = b"CURRENT\n" + (b"unexpected\n" if case == "trailing" else b"")
        if case == "unknown":
            tail = b"NOT_CURRENT"
        return subprocess.CompletedProcess(argv, 0, b"row\n" * (4 if case == "short" else 5) + tail, b"")

    monkeypatch.setattr(setup, "_setup_engine", partial(setup._setup_engine, run=run, platform=platform))
    flags = ["--dry-run"] if case.endswith("dry") else []
    if case in ("remove", "move-from-desktop"):
        flags.append("--" + case)
    assert setup.run(["engine", "--upgrade", "--check", *flags]) == code
    out = capsys.readouterr().out
    assert words in out
    if case == "dry":
        assert "holds" in out and "restart" not in out
    assert len(calls) == int(case in ("moving", "paused", "offline", "trailing", "short", "unknown"))


_STUBS = r"""
chmod() { [[ $1 == 711 && $2 == "$tmp" ]] || exit 15; echo "chmod $1" >&2; }
mkdir() { if [[ $1 == -m ]]; then shift 2; fi; command mkdir "$@"; }
flock() { echo "lock $*" >&2; [[ $scenario != locked ]]; }
gpg() {
  [[ ${!#} == /etc/apt/keyrings/docker.asc ]] || exit 10
  echo 'pub:'
  if [[ $scenario == badkey ]]; then echo 'fpr:::::::::OTHER:'
  else echo 'fpr:::::::::9DC858229FC7DD38854AE2D88D81803C0EBFCD88:'; fi
}
apt_input() { if read -r line; then echo "apt read script" >&2; exit 12; fi; }
apt-get() {
  apt_input
  echo "get $*" >&2
  bash -c 'cat "$APT_CONFIG"' >&2  # only an exported name reaches the real apt
  cat "$tmp/docker.list" >&2
}
apt-cache() {
  apt_input
  echo "cache $*" >&2
  [[ $scenario != empty ]] || return 0
  if [[ $scenario == odd ]]; then echo 'pkg | odd | repo'; else echo 'pkg | 2 | repo'; fi
  echo 'pkg | 1 | repo'
}
apt-mark() {
  apt_input
  [[ $1 == showhold ]] || exit 13
  echo docker-ce-cli; echo containerd.io; echo docker-buildx-plugin; echo docker-compose-plugin
  if [[ $scenario != lost ]]; then echo docker-ce; fi
}
dpkg-query() {
  [[ $2 == '-f=${Status}=${Version}' ]] || exit 14
  if [[ $scenario == unpacked ]]; then echo "hold ok unpacked=2"; return; fi
  if [[ $3 == docker-ce ]]; then
    case $scenario in
      cut) echo "hold ok half-installed=2"; return;;
      files) echo "hold reinstreq installed=2"; return;;
      removed) echo "deinstall ok config-files=2"; return;;
      missing) return 1;;
      half) echo "hold ok half-configured=2"; return;;
      lost) echo "install ok installed=2"; return;;
      newer) echo "hold ok installed=1"; return;;
      ahead) echo "hold ok installed=3"; return;;
    esac
  fi
  echo "hold ok installed=2"
}
dpkg() {
  [[ $1 == --compare-versions && $2 != odd ]] || return 2
  if [[ $3 == gt ]]; then [[ $2 -gt $4 ]]; else [[ $3 == le && $2 -le $4 ]]; fi
}
"""


@pytest.mark.parametrize("case,code,words", [
    ("same", 0, "up to date and held"), ("newer", 0, "Updates are available"), ("ahead", 0, "up to date and held"),
    ("lost", 1, "apt-mark hold docker-ce"), ("half", 1, "dpkg --configure -a"),
    ("unpacked", 1, "dpkg --configure -a"), ("cut", 1, "apt-get install --reinstall docker-ce"),
    ("files", 1, "apt-get install --reinstall docker-ce"), ("removed", 1, "apt-get install docker-ce"),
    ("missing", 1, "apt-get install docker-ce"), ("odd", 1, "Cannot compare"), ("empty", 1, "No Docker release"),
    ("badkey", 1, "signing key"), ("locked", 1, "maintenance is running"),
])
def test_package_look(case, code, words, tmp_path):
    tmp_path = tmp_path / "machine"
    tmp_path.mkdir()
    logs = []

    def run(argv, **kw):
        body = kw["input"].decode()
        assert "exec 9</etc/apt" in body
        script = f"scenario={case}\nexport TMPDIR=.\n" + _STUBS + body.replace("exec 9</etc/apt", "exec 9</dev/null")
        result = subprocess.run([_bash(), "-s", "--", "versions"], input=script.encode(), capture_output=True,
                                cwd=tmp_path, timeout=15, check=False)
        logs.append(result.stderr.decode())
        return result

    output = []
    assert ces.check_engine_versions(run, output.append) == code, (output, logs)
    assert words in output[-1], output
    assert "network and setup" not in output[-1]
    assert not list(tmp_path.iterdir())
    log = logs[0]
    assert "lock -w 5 9" in log
    if case in ("locked", "badkey"):
        assert "get " not in log
        return
    if case in ("empty", "odd"):
        return
    repairs = [line.removeprefix("wsl.exe -d kazma-engine -u root -- ") for line in output[6:]]
    first = ["dpkg --configure -a"] if case in ("half", "unpacked", "cut", "files") else []
    if code:  # dpkg comes first, once
        assert repairs == first + ([words] if words not in first else []) and "containers may restart" in output[5]
    assert len(output) == 6 + len(repairs)
    for label, row in zip(("Docker", "Docker CLI", "containerd", "Buildx", "Compose"), output):
        assert row.startswith(label + " installed ") and "newest 2" in row and "held" in row
    if code:
        assert output[-1] == "wsl.exe -d kazma-engine -u root -- " + words
        assert "up to date" not in " ".join(output)
    if case == "newer":
        assert "installed 1" in output[0]
    if case == "lost":
        assert "not held" in output[0]
    if case == "same":
        assert "chmod 711" in log
        assert all("installed 2" in row for row in output[:5])
        assert 'Dir::Etc::Parts "-"; Dir::Etc::main "-";' in log
        source = "deb [arch=amd64 signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu noble stable"
        assert [line for line in log.splitlines() if line.startswith("deb ")] == [source]
        calls = [line for line in log.splitlines() if line.startswith(("get ", "cache "))]
        assert len(calls) == 6 and calls[0].endswith("update -q")
        assert [call.split(" madison ")[1] for call in calls[1:]] == [
            "docker-ce", "docker-ce-cli", "containerd.io", "docker-buildx-plugin", "docker-compose-plugin",
        ]
        for option in ("sourcelist=./", "sourceparts=-", "State::lists=./", "Cache=./",
                       "https::AllowRedirect=false", "http::AllowRedirect=false", "APT::Update::Error-Mode=any"):
            assert all(option in call for call in calls)


def test_setup_and_look_share_lock():
    script = ces._asset("setup-engine.sh")
    assert script.index("exec 9</etc/apt") < script.index("flock -w 5 9 ||") < script.index("cat > /etc/wsl.conf")
    assert "chmod 711 \"$tmp\"" in ces._asset("upgrade-engine.sh")
    assert "kazma setup engine --upgrade --check" in script
    look = ces._asset("upgrade-engine.sh")
    assert all("</dev/null" in line for line in look.splitlines() if any(
        cmd in line for cmd in ("apt-get ", "apt-mark ", "apt-cache ")) and "+=(" not in line)
