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
    assert "system package manager" in capsys.readouterr().out
    with pytest.raises(SystemExit) as help_exit:
        setup.run(["engine", "--help"])
    assert help_exit.value.code == 0
    assert "update Docker in Kazma's engine" in " ".join(capsys.readouterr().out.split())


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
    if code == 1:
        assert "kazma setup engine --upgrade --check" in out.splitlines()
    if case == "dry":
        assert "holds" in out and "restart" not in out
    assert len(calls) == int(case in ("moving", "paused", "offline", "trailing", "short", "unknown"))


@pytest.mark.parametrize("code,report", [(1, "unreachable"), (0, "one line")])
def test_a_failed_preview_points_to_the_check_only(monkeypatch, code, report):
    output = []

    def packages(run, mode):
        assert mode == "preview"
        return code, report

    monkeypatch.setattr(ces, "_packages", packages)
    assert ces.check_engine_versions(None, output.append, confirm=lambda: pytest.fail("unexpected prompt")) == 1
    assert "\n".join(output).splitlines()[-1] == "kazma setup engine --upgrade --check"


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
  if [[ " $* " == *" -s "* ]]; then
    echo "Inst ${!#%%=*} [1] (2 Docker)"
    if [[ $scenario == extra ]]; then echo "Inst dependency (1 Docker)"; fi
  elif [[ " $* " == *" --no-download "* ]]; then
    if [[ $scenario == lostwsl ]]; then trap - EXIT; exit 137; fi
    [[ $scenario != failed ]] || return 1
    touch installed
  fi
}
apt-cache() {
  apt_input
  echo "cache $*" >&2
  [[ $scenario != empty ]] || return 0
  source=https://download.docker.com/linux/ubuntu
  if [[ $scenario == wrong ]]; then source=https://other.invalid; fi
  if [[ $scenario == odd ]]; then echo "pkg | odd | $source noble/stable amd64 Packages"; else echo "pkg | 2 | $source noble/stable amd64 Packages" ; fi
  echo 'pkg | 1 | repo'
}
apt-mark() {
  apt_input
  if [[ $1 != showhold ]]; then echo "mark $*" >&2; return; fi
  echo docker-ce-cli; echo containerd.io; echo docker-buildx-plugin; echo docker-compose-plugin
  if [[ $scenario != lost && ( $scenario != nohold || ! -f installed ) ]]; then echo docker-ce; fi
}
dpkg-query() {
  if [[ $2 == *Package* ]]; then echo "docker-ce hold ok installed 2"; return; fi
  if [[ $3 == ${target:-} && ( ! -f installed || $scenario == stale ) && ! $scenario =~ ^(half|lost)$ ]]; then
    echo "hold ok installed=1"; return
  fi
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
      newer|extra|failed) if [[ -f installed ]]; then echo "hold ok installed=2"; return; fi; echo "hold ok installed=1"; return;;
      ahead) echo "hold ok installed=3"; return;;
    esac
  fi
  echo "hold ok installed=2"
}
systemctl() { echo "service $*" >&2; }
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


@pytest.mark.parametrize("case,words", [
    ("cli", "Docker restarts."), ("runtime", "Docker restarts."), ("dry", "download and install"),
    ("nohold", "Installation interrupted"), ("stale", "Installation interrupted"), ("job", "Kazma is busy"),
    ("latepause", "paused for maintenance"), ("latemove", "Finish the engine move"),
    ("discard", "Docker was updated"), ("checking", "Docker was updated"), ("oldhealth", "already unhealthy"), ("newer", "previously running containers back"), ("plugin", "will not restart"),
    ("wrong", "Wrong Docker source"), ("badkey", "signing key"), ("locked", "maintenance is running"),
    ("lost", "apt-mark hold docker-ce"), ("half", "dpkg --configure -a"), ("extra", "compatible Docker release"),
    ("failed", "Installation interrupted"), ("decline", "Nothing was done"), ("moving", "Finish the engine move"),
    ("paused", "paused for maintenance"), ("busy", "Kazma is busy"), ("forced", "previously running"),
    ("timeout", "maintenance is running"), ("lostwsl", "docker-ce hold ok installed 2"), ("interrupt", "docker-ce hold ok installed 2"),
    ("switched", "Docker Desktop"), ("gone", "Not stably running: search"), ("rules", "Egress rules lost"), ("changed", "Running containers changed"),
])
def test_upgrade(case, words, monkeypatch, tmp_path, capsys):
    events, logs = [], []
    target = {"cli": "docker-ce-cli", "runtime": "containerd.io", "plugin": "docker-compose-plugin"}.get(case, "docker-ce")

    def run(argv, **kw):
        assert argv[:9] == ["wsl.exe", "-d", docker_cli.KAZMA_DISTRO, "-u", "root", "--", "bash", "-s", "--"]
        mode = argv[9]
        events.append(mode)
        if (mode, case) in (("install", "interrupt"), ("discard", "discard")):
            raise KeyboardInterrupt
        if case == "timeout" and mode == "install":
            raise subprocess.TimeoutExpired(argv, 1800)
        if case == "lostwsl" and mode == "recover" and events.count(mode) == 1:
            raise OSError("WSL stopped")
        fake = "locked" if case == "timeout" and mode in ("recover", "discard") else case
        body = kw["input"].decode().replace("exec 9</etc/apt", "exec 9</dev/null").replace("/var/cache/", "./")
        script = f"target={target} scenario={fake}\nexport TMPDIR=.\n" + _STUBS + body
        result = subprocess.run([_bash(), "-s", "--", *argv[9:]], input=script.encode(), capture_output=True,
                                cwd=tmp_path, timeout=10, check=False)
        logs.append(result.stderr.decode())
        return result

    def idle(url, seconds, log, **kw):
        events.append("idle")
        assert seconds >= 15
        return case not in ("busy", "forced")

    def docker(*args, **kw):
        events.append("ps")
        count = events.count("ps")
        if case == "checking" and count > 2:
            raise KeyboardInterrupt
        if case == "job" and "idle" in events:
            return 0, "kazma-code-a Up"
        if case == "oldhealth":
            return 0, "search Up" + ("", " (unhealthy)", " (health: starting)")[min(count, 3) - 1]
        if (case == "gone" and count > 2) or (case == "changed" and count == 2):
            return 0, ""
        job = "\nkazma-docjob-x Up" if case == "newer" and "idle" not in events else ""
        return 0, "search Up (health: starting)" if count == 3 else "search Up" + job

    guard = SimpleNamespace(read_pause=lambda: case == "paused" or case == "latepause" and "download" in events, health_url=lambda **kw: "fake", _wait_until_idle=idle)
    monkeypatch.setattr(update, "_find_git_root", lambda: "fake")
    monkeypatch.setattr(update, "_load_guard", lambda root: guard)
    monkeypatch.setattr(engine_move, "Journal", lambda: SimpleNamespace(unfinished=lambda: case == "moving" or case == "latemove" and "download" in events))
    monkeypatch.setattr(container_engine, "apply_engine_setting", lambda: None)
    monkeypatch.setattr(container_engine, "_recorded_engine", lambda: "kazma")
    monkeypatch.setattr(docker_cli, "engine_in_force",
                        lambda: "desktop" if case == "switched" and "download" in events else "kazma")
    monkeypatch.setattr(ces, "_network_given", lambda: False)
    monkeypatch.setattr(ces, "_docker", docker)
    monkeypatch.setattr(ces, "_stop_helpers_current", lambda: False)
    monkeypatch.setattr(ces, "egress_rules_in_effect", lambda run: case == "rules" and "install" not in events)
    monkeypatch.setattr(ces, "time", SimpleNamespace(sleep=lambda n: events.append(n), monotonic=lambda: len(events) * 10))
    opts = SimpleNamespace(upgrade=True, check=False, dry_run=case == "dry", remove=False, move_from_desktop=False,
                           yes=False, force=case == "forced")
    result = setup._setup_engine(opts, platform=SimpleNamespace(os="windows"), ask=lambda q: events.append("ask") or ("no" if case == "decline" else "yes"), run=run)
    out, log = capsys.readouterr().out, "".join(logs)
    assert words in out, (events, out, log[-500:])
    if case == "dry":
        assert result == 0 and not events and "every container" in out
        return
    assert result == int(case not in ("newer", "plugin", "forced", "oldhealth", "cli", "runtime"))
    if case in ("timeout", "interrupt", "failed"):
        assert events[events.index("install") + 1] == "recover"
    if case == "timeout":
        assert "lock -w 60 9" in log and "still be running" in out
    if case == "lostwsl":
        assert events.count("recover") == 2 and "versions" in events and log.index("mark unhold") < log.index("mark hold docker-ce")
    if case in ("failed", "nohold", "stale", "gone"):
        closing = {"gone": "not everything is back", "nohold": "containers are back. The lines above name"}
        assert closing.get(case, "containers are back. To finish") in out
    if case == "failed":
        assert log.index("mark unhold") < log.index("--no-download") < log.index("mark hold")
    if case == "decline":
        assert "1 running" in out and "Docker restarts. Kazma's databases and search are away for about a minute" in out
        assert "download" not in events
    if case in ("moving", "paused", "lost", "half", "wrong", "badkey", "locked"):
        assert "ask" not in events
    if case == "extra":
        assert "dependency" in out and "Nothing was changed" in out and "--download-only" not in log
    if case in ("busy", "newer"):
        assert events[:5] == ["preview", "ps", "ask", "download", "idle"]
    if not result:
        assert events[-3:] == ["ps", 3, "ps"] and (case == "oldhealth" or events[-5:-3] == ["ps", 3]) and "already missing" in out
        assert ("service restart docker.service" in log) == (case != "plugin")
        assert log.index("--download-only") < log.index("mark unhold") < log.index("--no-download")
        assert all(step in out for step in ("Downloading", "Checking work" if case == "forced" else "Waiting", "Installing", "Checking containers"))
        assert f"mark unhold {target}\n" in log and f"--no-download {target}=2\n" in log
        assert "--force-confold" in log and "--no-remove" in log and "--only-upgrade" in log
    elif case not in ("lostwsl", "failed", "gone", "rules", "discard", "checking", "stale", "nohold"):
        assert "mark unhold" not in log
