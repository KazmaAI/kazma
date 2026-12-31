"""The fixed WSL address script changes only its own name in Windows' hosts file.

The script itself never runs here: its two functions work on files of the test."""

from __future__ import annotations

import base64
import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = (Path(__file__).resolve().parents[1] / "scripts/wsl_fixed_access.ps1").read_text(encoding="utf-8-sig")
MINE = "172.28.1.2\tkazma.wsl\t# Kazma WSL (managed by wsl_fixed_access.ps1)"
pytestmark = pytest.mark.skipif(shutil.which("powershell.exe") is None, reason="needs Windows PowerShell")


def _run(source: str, **env: str) -> str:
    """*source* after the script's functions (each ends at the first line that is a lone brace)."""
    parts = [SCRIPT[at:SCRIPT.index("\n}\n", at) + 3]
             for at in map(SCRIPT.index, ("function Get-KazmaHostsText", "function Update-KazmaHostsFile"))]
    code = base64.b64encode("\n".join([*parts, "function Start-Sleep {}", source]).encode("utf-16-le")).decode()
    run = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", code],
                         capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=50,
                         env={**os.environ, **env})
    assert run.returncode == 0, run.stdout + run.stderr
    return run.stdout


def _update(path: Path, address: str = "172.28.1.2") -> str:
    return _run(f"Update-KazmaHostsFile -Path $env:HOSTS -Name 'kazma.wsl' -Address '{address}'", HOSTS=str(path))


def test_only_its_own_name_changes(tmp_path):
    hosts = tmp_path / "hosts"
    before = ("\ufeff127.0.0.1 localhost\r\n# 10.0.0.9 kazma.wsl\r\n   # ملاحظة kazma.wsl\r\n"
              "10.0.0.5 other.test Kazma.WSL # note kazma.wsl\r\n10.0.0.5 my-kazma.wsl kazma.wsl.test\r\n"
              "10.0.0.6 kazma.wsl # عنوان قديم\r\nfd7a::32\tkazma.wsl\tthird.test")
    hosts.write_bytes(before.encode())
    assert "True" in _update(hosts)
    after = (before.replace("other.test Kazma.WSL", "other.test").replace("10.0.0.6 kazma.wsl # عنوان قديم\r\n", "")
             .replace("fd7a::32\tkazma.wsl\tthird", "fd7a::32\tthird") + f"\r\n{MINE}\r\n")
    assert hosts.read_bytes().decode() == after
    kept = tmp_path / "hosts.kazma-backup"
    assert kept.read_bytes().decode() == before
    _update(hosts, "172.28.1.3")
    assert hosts.read_bytes().decode() == after.replace("172.28.1.2", "172.28.1.3")
    assert kept.read_bytes().decode() == before and sorted(p.name for p in tmp_path.glob("hosts*")) == ["hosts", kept.name]


def test_an_old_line_above_the_right_one_goes(tmp_path):
    """Windows takes the first line that holds a name."""
    hosts = tmp_path / "hosts"
    hosts.write_bytes(f"10.0.0.9 kazma.wsl\n{MINE}\n".encode())
    _update(hosts)
    assert hosts.read_bytes().decode() == f"{MINE}\n"
    stamp = hosts.stat().st_mtime_ns
    assert "already there" in _update(hosts) and hosts.stat().st_mtime_ns == stamp


def test_the_name_is_shown_only_when_the_file_holds_it(tmp_path):
    hosts = tmp_path / "hosts"
    hosts.write_bytes(b"127.0.0.1 localhost\r\n")
    at = SCRIPT.index("if ($hostsReady) {")
    shown = SCRIPT[at:SCRIPT.index("}\n", SCRIPT.index("http://", at) + 40) + 1]
    source = ("$held = [IO.File]::Open($env:HOSTS, 'Open', 'Read', $env:SHARE)\n"
              "$hostsReady = Update-KazmaHostsFile -Path $env:HOSTS -Name 'kazma.wsl' -Address '10.9.8.7'\n"
              "$Hostname = 'kazma.wsl'; $Port = 9090\n" + shown)
    locked = _run(source, HOSTS=str(hosts), SHARE="Read")
    assert "SKIPPED" in locked and "http://kazma.wsl:9090/" not in locked
    assert hosts.read_bytes() == b"127.0.0.1 localhost\r\n"
    assert "http://kazma.wsl:9090/" in _run(source, HOSTS=str(hosts), SHARE="ReadWrite, Delete")
