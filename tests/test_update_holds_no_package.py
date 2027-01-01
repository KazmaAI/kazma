"""The process that replaces Kazma's packages has loaded none of them.

Live, 2026-12-20: an update that raised pyyaml stopped half way. The updater
asks the settings store which extras are installed, which loaded yaml and the
database driver into the very process that then runs the installer, and Windows
deletes no library file a process has loaded ("failed to remove file
_yaml.cp314-win_amd64.pyd: Access is denied"). Kazma stayed stopped with
its own package gone. The settings are now read by a child that has ended
before the installer starts.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

#: The real ``kazma update --reinstall -y``, with the installer, the server
#: and the machine's own parts stood in for. At the install it notes every
#: compiled library from the environment this process has loaded.
_UPDATE = """
import json, subprocess, sys
from pathlib import Path

from kazma_cli import update

if sys.argv.pop(1) == "in-process":
    update._settings_in_a_child = update._settings_here
seen = {"installs": 0, "held": []}
real = update._run_cmd


def run(cmd, cwd=None, timeout=None, **kw):
    if "install" in cmd:
        seen["installs"] += 1
        seen["spec"] = cmd[cmd.index("-e") + 1]
        seen["held"] = sorted({name.split(".")[0] for name, module in list(sys.modules.items())
                               if (getattr(module, "__file__", None) or "").endswith((".pyd", ".so"))
                               and "site-packages" in module.__file__})
        return subprocess.CompletedProcess(cmd, 0, "", "")
    if update._WHOLE_PROBE in cmd:
        return subprocess.CompletedProcess(cmd, 0, "", "")
    return real(cmd, cwd=cwd, timeout=timeout, **kw)


update._run_cmd = run
update._packages_in_use = lambda: False
update._is_server_running = lambda port=None: False
update._load_guard = lambda root: None
update._locked_versions = lambda cwd, folder: (None, "a test")
update._cleanup_broken_distributions = lambda: None
update._bring_along = lambda: True
update._install_root = lambda: Path(sys.argv[1])
update._launcher_refusal = lambda command: None
folder = sys.argv.pop(1)
sys.argv[:] = ["kazma", "update", "--reinstall", "-y"]

from kazma_cli.main import main

main()
print("\\x1e" + json.dumps(seen))
"""


def _update(tmp_path: Path, how: str) -> dict:
    """The update in a process of its own, its settings holding one extra nothing else tells of."""
    data = tmp_path / "data"
    data.mkdir()
    (tmp_path / ".env").write_text("OTHER_PROGRAM=1\n", encoding="utf-8")  # an install has one: reading it loads no package
    env = {**os.environ, "KAZMA_DATA_DIR": str(data), "PYTHONIOENCODING": "utf-8"}
    env.pop("PYTHONPATH", None)
    env["PYTHONPATH"] = os.pathsep.join(str(ROOT / part) for part in ("kazma-cli", "kazma-core", "kazma-gateway", "kazma-ui"))
    stored = ("from kazma_core.config_store import get_config_store as s; "
              "s().set('system.installed_extras', ['neo4j'], category='system')")
    subprocess.run([sys.executable, "-c", stored], env=env, cwd=tmp_path, check=True, capture_output=True, timeout=120)
    done = subprocess.run([sys.executable, "-c", _UPDATE, how, str(tmp_path)], env=env, cwd=tmp_path,
                          capture_output=True, text=True, encoding="utf-8", timeout=240)
    assert "\x1e" in done.stdout, (done.returncode, done.stdout[-600:], done.stderr[-1200:])
    return json.loads(done.stdout.rsplit("\x1e", 1)[1])


def test_the_installing_process_holds_no_package_file(tmp_path):
    seen = _update(tmp_path, "child")
    assert seen["installs"] == 1
    assert "neo4j" in seen["spec"], "the extras in the settings were not read"
    assert seen["held"] == []


def test_control_reading_the_settings_in_the_process_holds_yaml(tmp_path):
    """The old way, through the same command: the library pyyaml's update could not replace."""
    seen = _update(tmp_path, "in-process")
    assert "yaml" in seen["held"] or "_yaml" in seen["held"], seen


# ── what a broken-off install leaves behind ──────────────────────────────


def test_a_record_without_its_contents_is_removed(tmp_path, monkeypatch):
    """An uninstall that stopped left ``pyyaml-6.0.4.dist-info`` with only an empty folder: asked for
    pyyaml's version, Python then answered None."""
    from kazma_cli import update

    site = tmp_path / "site-packages"
    (site / "pyyaml-6.0.4.dist-info" / "licenses").mkdir(parents=True)
    for whole in ("pyyaml-6.0.5.dist-info", "other-1.0.dist-info"):
        (site / whole).mkdir()
        (site / whole / "METADATA").write_text("Name: x\nVersion: 1\n", encoding="utf-8")
    (site / "half-2.0.dist-info").mkdir()
    (site / "half-2.0.dist-info" / "RECORD").write_text("half.py,,\n", encoding="utf-8")
    monkeypatch.setattr(update, "_site_packages_dir", lambda: site)
    update._cleanup_broken_distributions()
    # One that still holds a file is the installer's to settle, not ours.
    assert sorted(p.name for p in site.iterdir()) == ["half-2.0.dist-info", "other-1.0.dist-info", "pyyaml-6.0.5.dist-info"]


def test_only_kazmas_half_removed_packages_are_cleared(tmp_path, monkeypatch):
    """pip renames what it is removing (``kazma_core`` to ``~azma_core``). The cleanup deletes folders with all their
    files, in the folder that holds every package of this Python."""
    from kazma_cli import update

    site = tmp_path / "site-packages"
    stay = ["kazma_core", "~umpy", "~umpy-2.3.0.dist-info", "kazma_core-0.41.0.dist-info"]
    for folder in ("~azma_core", "~azma_core-0.40.0.dist-info", "~AZMA_ui", *stay):
        (site / folder / "inside").mkdir(parents=True)
        (site / folder / "inside" / "held.py").write_text("x = 1\n", encoding="utf-8")
    (site / "~azma.pth").write_text("a file\n", encoding="utf-8")
    monkeypatch.setattr(update, "_site_packages_dir", lambda: site)
    update._cleanup_broken_distributions()
    assert sorted(p.name for p in site.iterdir()) == sorted([*stay, "~azma.pth"])
    assert all((site / folder / "inside" / "held.py").read_text(encoding="utf-8") == "x = 1\n" for folder in stay)


# ── the deploy puts the packages right before it gives up ────────────────


@pytest.fixture()
def deploy(monkeypatch):
    spec = importlib.util.spec_from_file_location("deploy_live_under_test", ROOT / "scripts" / "deploy_live.py")
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return module


def test_the_repair_installs_the_versions_the_lock_names(deploy, monkeypatch, tmp_path):
    """Without them it took the newest versions pyproject allows, which no test had run."""
    ran: list[list[str]] = []

    def run_cmd(cmd, cwd, **_kw):
        ran.append([str(part) for part in cmd])
        if "export" in cmd:
            Path(cmd[cmd.index("-o") + 1]).write_text("pyyaml==6.0.5\n", encoding="utf-8")
        return 0, ""

    monkeypatch.setattr(deploy, "run_cmd", run_cmd)
    monkeypatch.setattr(deploy, "run_live", lambda *a, **k: (0, ""))
    monkeypatch.setattr(deploy, "environment_problem", lambda live: "")
    monkeypatch.setattr(deploy, "recorded_extras", lambda live: ["rag"])
    monkeypatch.setattr(deploy, "live_python", lambda live: "python")
    monkeypatch.setattr(deploy.shutil, "which", lambda name: "uv")
    assert deploy.repair_packages(tmp_path, pause_s=0) == ""
    export, install = ran
    assert "--locked" in export and install[-2] == "-c" and install[-1] == export[export.index("-o") + 1]


@pytest.mark.parametrize("trouble", ["", "the packages could not be put back; Kazma stays held: no"])
def test_a_failed_package_update_is_repaired_before_the_deploy_gives_up(deploy, monkeypatch, tmp_path, trouble):
    steps: list[str] = []
    monkeypatch.setattr(deploy, "run_live", lambda live, *a, **k: (1, "error: failed to remove file _yaml.pyd"))
    monkeypatch.setattr(deploy, "repair_packages", lambda live: steps.append("repair") or trouble)
    monkeypatch.setattr(deploy, "say", lambda text: None)
    assert deploy.update_packages(tmp_path) == (trouble and f"{trouble} (the update before it: error: failed to remove file _yaml.pyd)")
    assert steps == ["repair"]
