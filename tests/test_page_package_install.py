"""Installing a package from Settings -> Packages, or from the button of a chat alert.

Kazma runs uv or pip on its own Python environment while the owner waits. A failure nobody
explains, an install that never ends, or two at once can leave a Kazma that does not start.
What it installs runs build scripts nobody read: they must not see the vault key or a provider's key.

A small recorded stand-in takes the place of uv and pip; the page's routes, the task behind them
and the settings it writes are the real ones.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import psutil
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from kazma_core.config_store import get_config_store
from kazma_core.system import installer, runtime_manager

SECRETS = {"KAZMA_VAULT_KEY": "vault-fake", "ANTHROPIC_API_KEY": "key-fake", "MY_REGISTRY_TOKEN": "token-fake",
           "COMPANY_INDEX": "https://user:pw@packages.example/simple"}
ROOT = Path(__file__).resolve().parents[1]

#: What runs in place of uv and pip: it writes down how it was called, then does the next step.
STAND_IN = """
import json, os, subprocess, sys, time
from pathlib import Path
here = Path(__file__).resolve().parent.parent
with open(here / "asked.jsonl", "a", encoding="utf-8") as log:
    log.write(json.dumps({"argv": sys.argv[1:], "cwd": os.getcwd(), "env": sorted(os.environ),
                          "safe_path": sys.flags.safe_path}) + "\\n")
turn = len((here / "asked.jsonl").read_text(encoding="utf-8").splitlines()) - 1
says, code, hold = json.loads((here / "steps.json").read_text(encoding="utf-8"))[turn]
if hold == "build":  # a package's build: a program of its own, which has the same outputs
    waits = "import pathlib, sys, time; time.sleep(60); pathlib.Path(sys.argv[1]).touch()"
    build = subprocess.Popen([sys.executable, "-c", waits, str(here / "build.gave_up")])
    (here / "build.pid").write_text(str(build.pid))
until = time.monotonic() + 60
while hold and not (here / "go").exists() and time.monotonic() < until:
    time.sleep(0.05)
sys.stderr.write(says)
sys.exit(code)
"""


class _Packages:
    """The stand-in for uv and pip."""

    def __init__(self, folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.folder, self.monkeypatch = folder, monkeypatch
        (folder / "pip").mkdir(parents=True)
        (folder / "pip" / "__init__.py").touch()
        (folder / "pip" / "__main__.py").write_text(STAND_IN, encoding="utf-8")
        monkeypatch.setenv("PYTHONPATH", os.pathsep.join([str(folder), os.environ.get("PYTHONPATH", "")]))
        monkeypatch.setattr("kazma_core.uv_cli.find_uv", lambda: None)

    def with_uv(self) -> None:
        script, python = self.folder / "pip" / "__main__.py", sys.executable
        uv = self.folder / ("uv.cmd" if os.name == "nt" else "uv")
        uv.write_text(f'@"{python}" "{script}" %*\n' if os.name == "nt"
                      else f'#!/bin/sh\nexec "{python}" "{script}" "$@"\n', encoding="utf-8")
        uv.chmod(0o755)
        self.monkeypatch.setattr("kazma_core.uv_cli.find_uv", lambda: str(uv))

    def steps(self, *steps: tuple[str, int, bool | str]) -> None:
        (self.folder / "steps.json").write_text(json.dumps(steps), encoding="utf-8")

    def asked(self) -> list[dict]:
        log = self.folder / "asked.jsonl"
        return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


OK = ("", 0, False)
NO_WHEEL = ("ERROR: No matching distribution found for chromadb", 1, False)
HELD = ("", 0, True)


@pytest.fixture
def packages(tmp_path, monkeypatch):
    monkeypatch.setenv("KAZMA_USER_HOME", str(tmp_path / "home"))
    for name, value in SECRETS.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(installer, "_active_installations", set())
    monkeypatch.setattr(runtime_manager, "_active_promotions", set())
    return _Packages(tmp_path / "stand-in", monkeypatch)


@pytest.fixture
def page():
    """The page's own routes, on a server whose background work goes on between two requests."""
    from kazma_ui.routes_direct.system import register_system_routes

    app = FastAPI()
    register_system_routes(SimpleNamespace(app=app))
    with TestClient(app) as client:
        yield client


def _wait(until, seconds: float = 90) -> None:
    end = time.monotonic() + seconds
    while not until():
        assert time.monotonic() < end, "the install did not end"
        time.sleep(0.05)


def _install(page: TestClient, **what: str) -> dict:
    """Press Install and wait: what the page then reads."""
    assert page.post("/api/system/install", json=what).json()["status"] == "started"
    _wait(lambda: not installer._active_installations)
    return page.get("/api/system/install/status").json()


def _remembered(tmp_path: Path) -> list[str]:
    """The extras ``kazma update`` installs again."""
    kept = tmp_path / "home" / "installed_extras.json"
    return json.loads(kept.read_text(encoding="utf-8"))["extras"] if kept.exists() else []


@pytest.mark.parametrize("uv", [True, False], ids=["uv", "pip"])
def test_an_extra_is_added_to_kazmas_own_python_and_remembered(packages, page, monkeypatch, tmp_path, uv):
    monkeypatch.chdir(tmp_path)  # Kazma is not always started from its own folder
    if uv:
        packages.with_uv()
    packages.steps(OK)
    now = _install(page, extra="push")
    assert (now["target"], now["status"], now["memory_status"]) == ("extra:push", "OK", "")
    [asked] = packages.asked()
    # Added to this environment from Kazma's own folder: never a sync, never `kazma` by name.
    python = ["pip", "install", "--python", sys.executable] if uv else ["install"]
    assert asked["argv"] == [*python, "-e", ".[push]"] and Path(asked["cwd"]) == ROOT
    assert _remembered(tmp_path) == get_config_store().get("system.installed_extras") == ["push"]


def test_a_failed_install_shows_its_reason_and_can_be_tried_again(packages, page, tmp_path):
    packages.steps(NO_WHEEL, OK)
    now = _install(page, package_name="chromadb")
    assert (now["status"], now["memory_status"]) == ("FAILED", "DEGRADED")
    assert "No matching distribution found for chromadb" in now["error"]
    assert _remembered(tmp_path) == [], "the next update would install what never worked"
    now = _install(page, package_name="chromadb")
    assert (now["status"], now["memory_status"]) == ("OK", "ACTIVE")
    assert packages.asked()[1]["argv"] == ["install", "sentence-transformers", "chromadb"]
    assert _remembered(tmp_path) == ["rag"]


def _ended(pid: int) -> bool:
    try:
        return psutil.Process(pid).status() in (psutil.STATUS_ZOMBIE, psutil.STATUS_DEAD)
    except psutil.NoSuchProcess:
        return True


def test_an_install_that_never_ends_is_stopped_and_can_be_tried_again(packages, page, monkeypatch):
    """With what it started: on Windows a build that still held the outputs kept Kazma waiting."""
    packages.steps(("", 0, "build"), OK)
    with monkeypatch.context() as short:
        short.setattr(installer, "INSTALL_TIMEOUT_S", 10.0)
        now = _install(page, extra="push")
    assert not (packages.folder / "build.gave_up").exists(), "it waited until the build gave up by itself"
    _wait(lambda: _ended(int((packages.folder / "build.pid").read_text())), 10)
    assert now["status"] == "FAILED" and "did not finish in time" in now["error"] and "لم يكتمل التثبيت" in now["error"]
    (packages.folder / "go").touch()
    assert _install(page, extra="push")["status"] == "OK"


def test_a_program_that_does_not_start_is_a_failure_with_its_reason(packages, page, alerts, monkeypatch, tmp_path):
    monkeypatch.setattr("kazma_core.uv_cli.find_uv", lambda: str(tmp_path / "gone" / "uv"))
    now = _install(page, extra="push")
    assert now["status"] == "FAILED" and now["error"]
    assert now["memory_status"] == "", "web push has nothing to do with memory"
    assert _install(page, package_name="pillow")["memory_status"] == "", "nor has a picture library"
    asyncio.run(_press())
    assert get_config_store().get("system.memory.status") == "DEGRADED" and not alerts


def test_an_install_that_ended_with_kazma_does_not_keep_the_memory_button_off(packages, page):
    """The Memory page's button is off while memory is INSTALLING; Kazma restarted, and nothing installs."""
    get_config_store().set("system.memory.status", "INSTALLING", category="system")
    assert page.get("/api/system/status").json()["status"] != "INSTALLING"
    assert page.get("/api/system/install/status").json()["memory_status"] == "DEGRADED"


def test_a_second_press_while_it_installs_starts_nothing(packages, page):
    packages.steps(HELD, OK)
    for _press in range(2):
        assert page.post("/api/system/install", json={"extra": "rag"}).json()["status"] == "started"
    _wait(packages.asked)
    now = page.get("/api/system/install/status").json()
    assert now["status"] == now["memory_status"] == page.get("/api/system/status").json()["status"] == "INSTALLING"
    (packages.folder / "go").touch()
    _wait(lambda: not installer._active_installations)
    now = page.get("/api/system/install/status").json()
    assert len(packages.asked()) == 1 and (now["status"], now["memory_status"]) == ("OK", "ACTIVE")


def test_what_is_not_on_the_list_is_refused_before_anything_runs(packages, page):
    packages.steps(OK, OK, OK, OK)
    for what in ({"package_name": "evil-pkg"}, {"extra": "evil"}, {"package_name": "chromadb --index-url=http://evil"}):
        answer = page.post("/api/system/install", json=what).json()
        assert answer["status"] == "error" and "not in the allowed list" in answer["message"]
    # The chat apps' buttons call the installer itself, with no route before it.
    asyncio.run(installer.asynchronous_install_package("evil-pkg"))
    with pytest.raises(ValueError, match="not allowlisted"):
        asyncio.run(installer.asynchronous_install_extra("evil"))
    assert installer._active_installations == set() and packages.asked() == []
    assert page.get("/api/system/install/status").json()["status"] == ""


# ── the button of a chat alert (runtime_manager) ─────────────────────────


@pytest.fixture
def alerts(monkeypatch):
    sent: list[str] = []

    async def alert(*, message: str, status: str, **_kw: object) -> None:
        sent.append(f"{status} {message}")

    monkeypatch.setattr("kazma_core.observability.alerts.trigger_system_alert", alert)
    return sent


async def _press(presses: int = 1) -> None:
    for _press in range(presses):
        await runtime_manager.trigger_package_promotion("sentence-transformers")
    assert installer.memory_install_status() == "INSTALLING"
    async with asyncio.timeout(90):
        while runtime_manager._active_promotions:
            await asyncio.sleep(0.05)


@pytest.mark.parametrize("steps, tried, memory", [
    ([OK], ["add"], "ACTIVE"),
    ([NO_WHEEL, OK], ["add", "pip"], "ACTIVE"),
    ([NO_WHEEL, NO_WHEEL], ["add", "pip"], "DEGRADED"),
], ids=["added", "second way", "failed"])
def test_the_chat_button_says_memory_is_on_only_when_it_is(packages, alerts, steps, tried, memory):
    packages.with_uv()
    packages.steps(*steps)
    asyncio.run(_press(presses=2))
    asked = packages.asked()
    assert [call["argv"][0] for call in asked] == tried, "a second press starts nothing"
    assert all(call["argv"][-2:] == ["sentence-transformers", "chromadb"] for call in asked)
    assert all(call["argv"][1:4] == ["install", "--python", sys.executable] for call in asked[1:])
    assert get_config_store().get("system.memory.status") == memory
    assert any(text.startswith("ACTIVE") for text in alerts) is (memory == "ACTIVE")


def test_no_key_of_kazmas_reaches_what_an_install_runs(packages, page, alerts):
    """A package's build script is a stranger's program."""
    packages.steps(OK, OK)
    _install(page, extra="push")
    asyncio.run(_press())
    packages.with_uv()
    packages.steps(OK, OK, OK, NO_WHEEL, OK)
    _install(page, package_name="chromadb")
    asyncio.run(_press())
    asked = packages.asked()
    assert len(asked) == 5 and all("PATH" in call["env"] for call in asked)
    assert asked[0]["safe_path"] and asked[1]["safe_path"], "pip would run a json.py that lies in the folder"
    assert [(call["argv"], leaked) for call in asked if (leaked := set(SECRETS) & set(call["env"]))] == []
