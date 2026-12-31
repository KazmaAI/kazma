"""Network startup and the checks before replacing a running server."""
from __future__ import annotations

import runpy
import secrets
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from kazma_core.security import boot_guard

LOCAL = "127.0.0.1"
NETWORK = "0.0.0.0"
ORDINARY = "maple-Rain42"


@pytest.fixture(autouse=True)
def install(monkeypatch):
    for name in (*boot_guard.SECURITY_SWITCHES, "KAZMA_HOST", "KAZMA_TRUSTED_PROXIES"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("KAZMA_SECRET", "changeme")
    monkeypatch.setattr(boot_guard, "_launcher_checked", [None])
    monkeypatch.setattr("kazma_core.env_files._install_env_file", lambda: Path("my-install/.env"))
    monkeypatch.setattr("kazma_core.env_files.load_env_files", lambda: [])


@pytest.mark.parametrize("way", ["script", "cli", "web", "factory"])
@pytest.mark.parametrize("host,proxy", [(NETWORK, ""), (LOCAL, LOCAL), (LOCAL, "")])
@pytest.mark.parametrize("kind", ["common", "ordinary", "generated"])
def test_network_start(monkeypatch, capsys, caplog, way, host, proxy, kind):
    from kazma_cli.main import _run_serve
    from kazma_ui import app, auth

    secret = {"common": "changeme", "ordinary": ORDINARY, "generated": secrets.token_hex(16)}[kind]
    monkeypatch.setenv("KAZMA_HOST", LOCAL if way == "factory" else host)
    monkeypatch.setenv("KAZMA_TRUSTED_PROXIES", proxy)
    monkeypatch.setenv("KAZMA_SECRET", secret)
    monkeypatch.setattr(sys, "argv", ["uvicorn", "kazma_ui.app:create_app", "--factory", "--host", host])
    monkeypatch.setattr("socket.gethostbyname", lambda name: LOCAL)
    monkeypatch.setattr("faulthandler.enable", lambda: None)
    monkeypatch.setattr("kazma_core.process_exit.prepare_server_exit", lambda: None)
    monkeypatch.setattr("kazma_core.process_exit.exit_after_shutdown", lambda code: None)
    monkeypatch.setattr("kazma_core.process_exit.exit_after_fatal_error", lambda code: pytest.fail("fatal exit"))
    monkeypatch.setattr("kazma_core.shutdown_notice.start", lambda: None)
    monkeypatch.setattr("kazma_core.logging_config.setup_logging", lambda: None)
    monkeypatch.setattr("kazma_core.eventloop.set_windows_selector_policy", lambda: None)
    monkeypatch.setattr("kazma_core.shutdown.uvicorn_graceful_s", lambda: 1)
    monkeypatch.setattr("kazma_core.server_port.server_port", lambda: 9090)
    monkeypatch.setattr("kazma_ui.database_reach.stop_without_the_database", lambda *_: None)
    monkeypatch.setattr("kazma_core.runtime_ownership.RuntimeOwnership.acquire", lambda self: None)
    monkeypatch.setattr(app.KazmaAppBuilder, "_bootstrap_services", lambda self: None)
    built, served = Mock(), Mock()
    monkeypatch.setattr(app.KazmaAppBuilder, "_build_surfaces", built)
    monkeypatch.setattr("uvicorn.run", served)
    start = {"script": lambda: runpy.run_path(str(Path(__file__).parents[1] / "serve.py")),
             "cli": lambda: _run_serve(9090), "web": app.main, "factory": app.create_app}[way]
    refused = kind == "common" and (host == NETWORK or bool(proxy))
    if refused:
        with pytest.raises(SystemExit) as stop:
            start()
        assert stop.value.code == 1 and secret not in str(stop.value)
        built.assert_not_called()
        served.assert_not_called()
    else:
        start()
        (built if way == "factory" else served).assert_called_once()
        assert auth.warn_if_weak_secret() == (kind != "generated")
    out, err = capsys.readouterr()
    assert secret not in out + err + caplog.text
    if refused:
        for word in ("KAZMA_SECRET", "my-install", "32 random characters", "secrets.token_hex(16)", "environment"):
            assert word in out + err
        assert "8 characters" not in out + err


def test_secret_boundary(monkeypatch):
    for value in ("a", "Q7-zy!9", "admin", "password", "Kazma123!", "Password1!", "ADMIN!!12",
                  "x" * 32, "abc" * 4, "abcdabcd", "12345678", "abcdefgh", "87654321", "ABCDEFGH",
                  "Rain-924" * 2, "1234567890", "welcome!", "1234567890123456", "1234567890" * 2, "9876543210987",
                  "KazmaKAZMA", "P@ssw0rd1", "Admin@123", "abcd1234", "١٢٣٤٥٦٧٨", "كاظمه١٢٣", "password١٢"):
        monkeypatch.setenv("KAZMA_SECRET", value)
        assert not boot_guard.check_exposure_posture(NETWORK)[0], value
        assert boot_guard.factory_exposure_refusal(["custom"]) and not boot_guard.factory_exposure_refusal(["uvicorn"])
        assert boot_guard.check_exposure_posture(LOCAL) == (True, "")
    for value in ("", "Q7-zy!91", ORDINARY, "password-thing", "admin!room", "1234567x", "x" * 18 + "y",
                  "ABCDEFGx", "Rain-924Rain-925", "saffron_7", "north.wind43", "99887766", "بحر-الكويت٧"):
        monkeypatch.setenv("KAZMA_SECRET", value)
        assert boot_guard.check_exposure_posture(NETWORK) == (True, "")
        assert not boot_guard.factory_exposure_refusal(["custom"])


def test_factory_uses_explicit_bind(monkeypatch):
    monkeypatch.setenv("KAZMA_HOST", LOCAL)
    for host in ("", NETWORK, "::"):
        assert boot_guard.factory_exposure_refusal(["uvicorn", "--factory", f"--host={host}"])
    assert boot_guard.factory_exposure_refusal(["uvicorn", "--host", LOCAL, "--host", NETWORK])  # uvicorn: the last
    monkeypatch.delenv("KAZMA_HOST")
    monkeypatch.setenv("KAZMA_TRUSTED_PROXIES", LOCAL)
    assert boot_guard.factory_exposure_refusal(["custom"])


def test_factory_checks_install_secret(monkeypatch):
    from kazma_ui import app

    monkeypatch.setenv("KAZMA_SECRET", ORDINARY)
    monkeypatch.setattr(sys, "argv", ["uvicorn", "--host=0.0.0.0", "--factory"])
    monkeypatch.setattr(app.KazmaAppBuilder, "_load_env_files", lambda self: monkeypatch.setenv("KAZMA_SECRET", "changeme"))
    monkeypatch.setattr("kazma_core.runtime_ownership.RuntimeOwnership.acquire", lambda self: pytest.fail("runtime reached"))
    with pytest.raises(SystemExit):
        app.create_app()


def test_access_report(monkeypatch, tmp_path):
    from kazma_core.security.hardening import SecurityHardeningRunner

    monkeypatch.setenv("KAZMA_TRUSTED_PROXIES", LOCAL)
    runner = SecurityHardeningRunner(tmp_path)
    check = runner._access()
    assert check.severity == "high" and "KAZMA_SECRET" in check.message
    assert "changeme" not in check.recommendation and "my-install" in check.recommendation
    monkeypatch.setenv("KAZMA_SECRET", ORDINARY)
    assert runner._access().severity == "medium"


def test_cloud_sign_in(monkeypatch):
    from kazma_core.security import cloud_profile

    monkeypatch.setenv("KAZMA_SECRET", "s" * 32)
    monkeypatch.setenv("KAZMA_TRUSTED_PROXIES", LOCAL)
    assert not cloud_profile._sign_in()[0]


def test_update_checks_before_stop(monkeypatch, tmp_path, capsys):
    """The real guard file and the real question in a child, typed in another folder."""
    from kazma_cli import update

    root = Path(__file__).parents[1]
    install, elsewhere = tmp_path / "install", tmp_path / "elsewhere"
    install.mkdir()
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    monkeypatch.delenv("KAZMA_SECRET")
    monkeypatch.delenv("KAZMA_ENV_FILE", raising=False)
    monkeypatch.setenv("KAZMA_USER_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("KAZMA_GUARD_CWD", str(install))
    monkeypatch.setenv("PYTHONPATH", str(root / "kazma-core"))
    guard = update._load_guard(root)
    assert guard.UPDATE_PAUSE_REASON == update._UPDATE_PAUSE_REASON
    monkeypatch.setattr(guard, "_guard_alive", lambda: True)
    monkeypatch.setattr(guard, "read_pause", lambda: None)
    monkeypatch.setattr(guard, "resume_after_maintenance", lambda reason, wait=True: "not_paused")
    monkeypatch.setattr(guard, "health_url", lambda **kw: "")
    monkeypatch.setattr(guard, "probe", lambda *a: Mock(answered=True))
    monkeypatch.setattr(guard, "_default_log_path", lambda: tmp_path / "guard.log")
    asked = Mock(return_value=False)  # the wait for running turns: the stop has begun
    monkeypatch.setattr(guard, "_wait_until_idle", asked)
    monkeypatch.setattr(update, "_is_server_running", lambda port: True)
    monkeypatch.setattr(update, "_load_guard", lambda where: guard)
    monkeypatch.setattr(update, "_resolve_server_port", lambda: 9090)
    hold = update._ServerHold("update")
    for text, said in (("KAZMA_SECRET=changeme\nKAZMA_HOST=0.0.0.0\n".encode(), "KAZMA_SECRET"),
                       ("KAZMA_HOST=0.0.0.0\n".encode("utf-16"), "UTF-8")):
        (install / ".env").write_bytes(text)
        assert not hold.stop_for_update()
        out = capsys.readouterr().out
        assert said in out and "changeme" not in out
        asked.assert_not_called()
    (install / ".env").write_text(f"KAZMA_SECRET={ORDINARY}\nKAZMA_HOST=0.0.0.0\n", encoding="utf-8")
    hold.stop_for_update()
    asked.assert_called_once()


def test_deploy_checks_before_packages(monkeypatch, tmp_path, capsys):
    from scripts import deploy_live as deploy

    heads = iter(["old", "old", "new", "new"])

    def git(live, command, *args):
        if command == "rev-parse":
            return next(heads)
        return "pyproject.toml" if command == "diff" else ""

    def run(live, flag, code, **kwargs):
        assert flag == "-m" and deploy.START_REFUSED_EXIT == boot_guard.START_REFUSED_EXIT
        with pytest.raises(SystemExit) as stop:
            runpy.run_module(code, run_name="__main__")
        return stop.value.code, capsys.readouterr().err

    monkeypatch.setattr(deploy, "git", git)
    monkeypatch.setattr(deploy, "run_live", run)
    monkeypatch.setattr(deploy, "untracked_importables", lambda live: [])
    monkeypatch.setattr(deploy, "install_as_recorded", lambda live: True)
    monkeypatch.setattr(deploy, "record_deploy", lambda live: "")
    monkeypatch.setattr(deploy, "update_packages", lambda live: pytest.fail("package change reached"))
    paged = Mock()
    monkeypatch.setattr(deploy, "page", paged)
    monkeypatch.setattr("kazma_core.env_files.load_env_files", lambda: monkeypatch.setenv("KAZMA_HOST", NETWORK))
    assert deploy.deploy(tmp_path, revert=False) != 0
    said = capsys.readouterr().out
    assert "KAZMA_SECRET" in said and "changeme" not in said
    told = " ".join(map(str, paged.call_args.args))
    assert "KAZMA_SECRET" in told and "changeme" not in told
