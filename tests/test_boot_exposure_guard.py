"""A kill switch plus a non-loopback bind must not start silently.

TypeSafe audit R2 (2026-09-19), and the only residual risk in that sweep
that survived being read against the real code. Two guards existed and did
not compose: the entry points ask "is there a secret?", ``kazma_ui.auth``
asks "is this labelled production?", and neither asks "are you exposed?".

Reproduced before the fix:

    KAZMA_HOST=0.0.0.0  KAZMA_SECRET=<strong>  KAZMA_AUTH_DISABLED=1
    -> startup guard PASSED, binding 0.0.0.0, every /api endpoint open

``KAZMA_PRODUCTION`` is opt-in, so a VPS, a LAN box or a tunnel without that
label inherited nothing from the auth-side guard either.
"""

from __future__ import annotations

import ast
import types
from pathlib import Path

import pytest

from kazma_core.security.boot_guard import _SECRET_EXAMPLES, check_exposure_posture, is_loopback

_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _clean_switches(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in ("KAZMA_AUTH_DISABLED", "KAZMA_DEMO_MODE", "KAZMA_PRODUCTION",
                "KAZMA_DEV_WS_BYPASS", "KAZMA_TRUSTED_PROXIES"):
        monkeypatch.delenv(var, raising=False)


# ── The refusal ────────────────────────────────────────────────────────


@pytest.mark.parametrize("host", ["0.0.0.0", "10.0.0.5", "::", "192.168.1.20"])
def test_auth_disabled_on_a_public_bind_refuses(
    host: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KAZMA_AUTH_DISABLED", "1")
    ok, msg = check_exposure_posture(host)
    assert ok is False, f"{host} with auth disabled was allowed to start"
    assert "refusing to start" in msg
    assert host in msg, "the message must name the bind the operator chose"


def test_the_refusal_does_not_depend_on_kazma_production(
    monkeypatch: pytest.MonkeyPatch
) -> None:
    """The gap was exactly this: PRODUCTION is an opt-in label.

    ``kazma_ui.auth`` only refuses a kill switch when KAZMA_PRODUCTION is
    also set, so every deployment that never set it — a VPS, a LAN box, a
    tunnel — was unprotected. Exposure is a property of the bind, not of a
    label someone remembered to apply.
    """
    monkeypatch.setenv("KAZMA_AUTH_DISABLED", "1")
    assert check_exposure_posture("0.0.0.0")[0] is False
    monkeypatch.setenv("KAZMA_PRODUCTION", "1")
    assert check_exposure_posture("0.0.0.0")[0] is False


def test_a_strong_secret_does_not_buy_past_the_guard(
    monkeypatch: pytest.MonkeyPatch
) -> None:
    """A secret cannot protect an endpoint whose gate is switched off.

    This is the composition failure in one assertion: the secret satisfies
    the older boot check, and the kill switch then makes it irrelevant.
    """
    monkeypatch.setenv("KAZMA_SECRET", "a-perfectly-strong-random-secret-xyz")
    monkeypatch.setenv("KAZMA_AUTH_DISABLED", "1")
    ok, msg = check_exposure_posture("0.0.0.0")
    assert ok is False
    assert "does not help" in msg


def test_ws_bypass_on_a_public_bind_is_refused(
    monkeypatch: pytest.MonkeyPatch
) -> None:
    """``KAZMA_DEV_WS_BYPASS`` is the same risk as AUTH_DISABLED, one layer down.

    It skips authentication on every WebSocket handshake, including the chat
    socket that carries the turn stream. ``kazma_ui.auth`` refuses it only when
    KAZMA_PRODUCTION is set — which is exactly the opt-in label the module
    docstring explains nobody sets on a VPS, a LAN box or a tunnel. So the
    composition this guard was written to close survived here after being
    closed for its sibling, and a 2026-09-20 audit found it still open.

    WS is not a lesser surface. Refused on a non-loopback bind.
    """
    monkeypatch.setenv("KAZMA_DEV_WS_BYPASS", "1")
    ok, msg = check_exposure_posture("0.0.0.0")
    assert ok is False
    assert "KAZMA_DEV_WS_BYPASS" in msg
    # And the production label must not be what makes it safe.
    monkeypatch.setenv("KAZMA_PRODUCTION", "1")
    assert check_exposure_posture("0.0.0.0")[0] is False


def test_demo_mode_does_not_excuse_the_ws_bypass(
    monkeypatch: pytest.MonkeyPatch
) -> None:
    """Demo mode means "no login", not "every switch is fair game".

    DEMO_MODE is deliberately allowed on a public bind. It is checked LAST so
    the two hard refusals still apply inside it — otherwise setting one
    permitted flag would silently re-open the other two.
    """
    monkeypatch.setenv("KAZMA_DEMO_MODE", "1")
    monkeypatch.setenv("KAZMA_DEV_WS_BYPASS", "1")
    ok, msg = check_exposure_posture("0.0.0.0")
    assert ok is False
    assert "KAZMA_DEV_WS_BYPASS" in msg


def test_ws_bypass_on_loopback_still_works(
    monkeypatch: pytest.MonkeyPatch
) -> None:
    """The switch exists for local development; that use is untouched."""
    monkeypatch.setenv("KAZMA_DEV_WS_BYPASS", "1")
    ok, msg = check_exposure_posture("127.0.0.1")
    assert ok is True and msg == ""


# ── What must keep working ─────────────────────────────────────────────


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "::1", "LOCALHOST"])
def test_loopback_is_never_refused(host: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Local development is the normal case and must stay frictionless."""
    monkeypatch.setenv("KAZMA_AUTH_DISABLED", "1")
    assert is_loopback(host)
    ok, msg = check_exposure_posture(host)
    assert ok is True and msg == ""


def test_demo_mode_on_a_public_bind_is_allowed_but_loud(
    monkeypatch: pytest.MonkeyPatch
) -> None:
    """KAZMA_DEMO_MODE exists to serve a public demo without login.

    Refusing it would break the thing it is for (``fly.toml`` carries it
    ready to uncomment), so it warns instead. The two switches are NOT the
    same risk: AUTH_DISABLED is a local convenience with no remote use,
    DEMO_MODE is a deliberate public posture.
    """
    monkeypatch.setenv("KAZMA_DEMO_MODE", "1")
    ok, msg = check_exposure_posture("0.0.0.0")
    assert ok is True, "demo mode on a public bind must still start"
    assert msg, "...but it must say so loudly"
    assert "throwaway" in msg


def test_no_switches_is_silent(monkeypatch: pytest.MonkeyPatch) -> None:
    """A normal secured public bind must not grow a scary banner."""
    monkeypatch.setenv("KAZMA_SECRET", "a-perfectly-strong-random-secret-xyz")
    assert check_exposure_posture("0.0.0.0") == (True, "")


def test_auth_disabled_beats_demo_mode_when_both_are_set(
    monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ambiguity resolves to the refusal, not to the permissive branch."""
    monkeypatch.setenv("KAZMA_AUTH_DISABLED", "1")
    monkeypatch.setenv("KAZMA_DEMO_MODE", "1")
    assert check_exposure_posture("0.0.0.0")[0] is False


# ── Both entry points inherit it ───────────────────────────────────────


def test_every_entry_point_runs_the_posture_check() -> None:
    """The bind/secret logic is copy-pasted into serve.py and the CLI.

    A check that lives in each caller is a check that goes missing from one
    of them — that is how every chat-platform Install button bypassed
    ALLOWED_PACKAGES until 2026-09-12. Both must import the shared guard.
    """
    for rel in ("serve.py", "kazma-cli/kazma_cli/main.py"):
        src = (_ROOT / rel).read_text(encoding="utf-8")
        assert "check_exposure_posture" in src, f"{rel} skips the posture check"
        assert "boot_guard" in src, f"{rel} re-implements it instead of importing"


@pytest.fixture
def launcher(monkeypatch):
    monkeypatch.setattr("kazma_core.env_files.load_env_files", lambda: [])
    monkeypatch.setattr("kazma_ui.database_reach.stop_without_the_database", lambda *_: None)
    monkeypatch.setattr("kazma_core.security.boot_guard.note_launcher_checked", lambda *_: None)
    src = (_ROOT / "serve.py").read_text(encoding="utf-8")
    tree = ast.parse(src.split("\nhost = _bootstrap_bind_and_secret()")[0])
    tree.body = [node for node in tree.body if not isinstance(node, ast.Expr)]
    mod = types.ModuleType("serve_probe")
    exec(compile(tree, "serve.py", "exec"), mod.__dict__)
    return mod


@pytest.fixture
def first_start(monkeypatch):
    saved = {}
    monkeypatch.setenv("KAZMA_HOST", "127.0.0.1")
    monkeypatch.setenv("KAZMA_SECRET", "")
    monkeypatch.setenv("KAZMA_VAULT_KEY", "test-vault")
    monkeypatch.setattr("kazma_core.env_files.persist_generated_secret", saved.__setitem__)
    return saved


@pytest.fixture
def cli(monkeypatch):
    import sys

    from kazma_cli.main import _run_serve
    from kazma_ui.app import _ensure_generated_secrets

    fake = types.ModuleType("kazma_ui.app")
    fake._ensure_generated_secrets = _ensure_generated_secrets
    fake.create_app = _ensure_generated_secrets
    monkeypatch.setitem(sys.modules, "kazma_ui.app", fake)
    monkeypatch.setattr("kazma_core.logging_config.setup_logging", lambda: None)
    monkeypatch.setattr("kazma_core.eventloop.set_windows_selector_policy", lambda: None)
    monkeypatch.setattr("kazma_core.security.boot_guard.note_launcher_checked", lambda *_: None)
    monkeypatch.setattr("kazma_core.shutdown.uvicorn_graceful_s", lambda: 1)
    monkeypatch.setattr("uvicorn.run", lambda *args, **kwargs: None)
    return _run_serve


def test_cli_requires_owner_secret_before_app(cli, monkeypatch, first_start, capsys):
    import sys

    monkeypatch.setenv("KAZMA_HOST", "192.0.2.1")
    sys.modules["kazma_ui.app"].create_app = lambda: pytest.fail("app built without owner secret")
    with pytest.raises(SystemExit) as exit_info:
        cli(8000)
    assert exit_info.value.code == 1
    assert "KAZMA_SECRET" in capsys.readouterr().out


@pytest.mark.parametrize("command", ["cli", "script"])
@pytest.mark.parametrize("local", [False, True])
@pytest.mark.parametrize("configured", [False, True])
@pytest.mark.parametrize("disabled", [False, True])
@pytest.mark.parametrize("proxy", [False, True])
def test_launcher_sign_in_matrix(
    cli, launcher, monkeypatch, first_start, command, local, configured, disabled, proxy,
):
    import os

    from kazma_ui.app import _ensure_generated_secrets

    host = "localhost" if local else "192.0.2.1"
    original = "test-owner-credential-for-launcher" if configured else ""
    monkeypatch.setenv("KAZMA_HOST", host)
    monkeypatch.setenv("KAZMA_SECRET", original)
    monkeypatch.setenv("KAZMA_AUTH_DISABLED", str(int(disabled)))
    monkeypatch.setenv("KAZMA_TRUSTED_PROXIES", "127.0.0.1" if proxy else "")

    def launch():
        if command == "cli":
            cli(8000)
        else:
            assert launcher._bootstrap_bind_and_secret() == host
            _ensure_generated_secrets()

    if (not local and not configured) or (disabled and (proxy or not local)):
        with pytest.raises(SystemExit) as refusal:
            launch()
        assert refusal.value.code == 1
        assert not first_start
    else:
        launch()
        assert os.environ["KAZMA_SECRET"] == (original or first_start["KAZMA_SECRET"])
        assert bool(first_start) is not configured


def test_generated_secret_takes_priority(monkeypatch, first_start, tmp_path):
    from kazma_core.security.hardening import SecurityHardeningRunner
    from kazma_ui.app import _ensure_generated_secrets
    from kazma_ui.auth import get_kazma_secret

    monkeypatch.setattr("kazma_ui.auth._generated_secret", None)
    monkeypatch.setenv("KAZMA_AUTH_DISABLED", "1")
    _ensure_generated_secrets()
    assert get_kazma_secret() == first_start["KAZMA_SECRET"]
    assert "Sign-in is on" in SecurityHardeningRunner(tmp_path)._access().message


@pytest.mark.parametrize(("mode", "detail"), [
    ("KAZMA_DEMO_MODE", "demo visitors"),
    ("KAZMA_PRODUCTION", "503"),
])
def test_local_sign_in_modes(monkeypatch, first_start, tmp_path, mode, detail):
    from kazma_core.security.hardening import SecurityHardeningRunner

    monkeypatch.setenv("KAZMA_SECRET", "test-owner-credential-for-launcher")
    monkeypatch.setenv("KAZMA_AUTH_DISABLED", "1")
    monkeypatch.setenv(mode, "1")
    check = SecurityHardeningRunner(tmp_path)._access()
    assert detail in check.message
    assert not check.passed


@pytest.mark.parametrize("saved", [True, False])
def test_local_first_sign_in(launcher, first_start, capsys, caplog, saved, monkeypatch, tmp_path):
    import logging
    import os

    from kazma_ui.app import _ensure_generated_secrets

    caplog.set_level(logging.INFO)
    path = tmp_path / "install.env"

    def persist(name, value):
        if not saved:
            raise PermissionError(13, "Access denied")
        first_start[name] = value
        return path

    monkeypatch.setattr("kazma_core.env_files.persist_generated_secret", persist)
    monkeypatch.setattr("kazma_core.env_files._install_env_file", lambda: path)
    assert launcher._bootstrap_bind_and_secret() == "127.0.0.1"
    assert "sign in" not in capsys.readouterr().out
    _ensure_generated_secrets()
    secret = os.environ["KAZMA_SECRET"]
    output = capsys.readouterr()
    assert secret and secret not in output.out + output.err + caplog.text
    assert str(path) in output.out and "KAZMA_SECRET" in output.out
    if saved:
        assert first_start["KAZMA_SECRET"] == secret
        assert "If Kazma asks you to sign in" in output.out
    else:
        assert "cannot sign in" in output.out and "restart" in output.out
        assert "Permission denied" in caplog.text


_STARTUP_CASES = ("kazma-local-dev-secret", "your-strong-secret", "<strong>", "your-secure-secret-here")


@pytest.mark.parametrize("secret", ["", _STARTUP_CASES[0]])
def test_cli_checks_before_marking_bind(cli, first_start, monkeypatch, secret, capsys):
    monkeypatch.setenv("KAZMA_HOST", "192.0.2.1")
    monkeypatch.setenv("KAZMA_SECRET", secret)
    monkeypatch.setattr("kazma_core.security.boot_guard.note_launcher_checked",
                        lambda host: pytest.fail("unchecked bind"))
    with pytest.raises(SystemExit) as stop:
        cli(8000)
    assert stop.value.code == 1
    if not secret:
        assert "shell" in capsys.readouterr().out


@pytest.mark.parametrize(("host", "secret", "said"), [
    ("127.0.0.1", _STARTUP_CASES[0], "hardcoded default"), ("192.0.2.1", "", "overrides the shell value"),
])
def test_serve_py_names_the_secret_it_refuses(launcher, first_start, monkeypatch, capsys, host, secret, said):
    monkeypatch.setenv("KAZMA_HOST", host)
    monkeypatch.setenv("KAZMA_SECRET", secret)
    with pytest.raises(SystemExit) as stop:
        launcher._bootstrap_bind_and_secret()
    assert stop.value.code == 1 and said in capsys.readouterr().err


def test_first_start_without_an_env_file_or_a_terminal(first_start, monkeypatch, capsys):
    import sys

    from kazma_ui.app import _ensure_generated_secrets

    def refuse(*_):
        raise PermissionError(13, "Access denied")

    monkeypatch.setattr("kazma_core.env_files.persist_generated_secret", refuse)
    monkeypatch.setattr("kazma_core.env_files._install_env_file", refuse)
    _ensure_generated_secrets()
    assert "Set KAZMA_SECRET in the installation's .env" in capsys.readouterr().out
    # The reader of the output has gone: the start still saves both secrets.
    monkeypatch.setattr("kazma_core.env_files.persist_generated_secret", first_start.__setitem__)
    monkeypatch.setattr(sys, "stdout", types.SimpleNamespace(write=refuse, flush=refuse))
    for name in ("KAZMA_SECRET", "KAZMA_VAULT_KEY"):
        monkeypatch.setenv(name, "")
    _ensure_generated_secrets()
    assert set(first_start) == {"KAZMA_SECRET", "KAZMA_VAULT_KEY"}


def test_busy_writer_exits_two(cli, first_start):
    import sys

    from kazma_core.runtime_writer import RuntimeWriterBusy

    def busy():
        raise RuntimeWriterBusy("busy")

    sys.modules["kazma_ui.app"].create_app = busy
    with pytest.raises(SystemExit) as stop:
        cli(8000)
    assert stop.value.code == 2


@pytest.mark.parametrize(("flags", "detail"), [
    ("KAZMA_AUTH_DISABLED", "Sign-in is on"),
    ("KAZMA_DEV_WS_BYPASS", "KAZMA_DEV_WS_BYPASS"),
    ("KAZMA_AUTH_DISABLED KAZMA_PRODUCTION", "KAZMA_AUTH_DISABLED"),
    ("KAZMA_DEMO_MODE", "demo visitors"),
])
def test_report_switches(flags, detail, first_start, monkeypatch, tmp_path):
    from kazma_core.security.hardening import SecurityHardeningRunner

    for flag in flags.split():
        monkeypatch.setenv(flag, "1")
    if "WS" in flags:
        monkeypatch.setenv("KAZMA_SECRET", "test-owner-credential-for-launcher")
    check = SecurityHardeningRunner(tmp_path)._access()
    assert detail in check.message and "(local)" not in check.message
    assert "PRODUCTION" not in flags or "KAZMA_DEMO_MODE" not in check.message
    assert check.passed == (flags == "KAZMA_AUTH_DISABLED")
    assert check.severity == "high"


def test_serve_py_refuses_the_reported_combination(launcher) -> None:
    """End to end on the real function, minus starting a server.

    serve.py calls _bootstrap_bind_and_secret() at import time, so the
    functions are lifted out by AST rather than executing the module.
    """
    import os

    mod = launcher

    prev = {k: os.environ.get(k) for k in
            ("KAZMA_HOST", "KAZMA_SECRET", "KAZMA_AUTH_DISABLED", "KAZMA_PRODUCTION")}
    try:
        os.environ["KAZMA_HOST"] = "0.0.0.0"
        os.environ["KAZMA_SECRET"] = "a-perfectly-strong-random-secret-xyz"
        os.environ["KAZMA_AUTH_DISABLED"] = "1"
        os.environ.pop("KAZMA_PRODUCTION", None)
        with pytest.raises(SystemExit) as exc:
            mod._bootstrap_bind_and_secret()
        assert exc.value.code == 1
    finally:
        for k, v in prev.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


@pytest.mark.parametrize("index", range(len(_STARTUP_CASES)))
@pytest.mark.parametrize("way", ["cli", "script", "factory", "web", "file"])
def test_one_startup_check(index, way, launcher, first_start, monkeypatch, capsys, request):
    import sys

    from kazma_ui import app

    monkeypatch.setattr("kazma_core.env_files._install_env_file", lambda: Path("sample-install/.env"))
    value = _STARTUP_CASES[index]
    sample = value if index == 0 else f"  {value.upper()}  "
    monkeypatch.setattr(sys, "argv", ["uvicorn", "--factory"])
    monkeypatch.setattr("kazma_core.eventloop.set_windows_selector_policy", lambda: None)
    monkeypatch.setattr("uvicorn.run", lambda *a, **kw: pytest.fail("server reached"))
    monkeypatch.setattr("kazma_core.runtime_ownership.RuntimeOwnership.acquire",
                        lambda self: pytest.fail("runtime reached"))
    if way == "file":
        monkeypatch.setattr(app.KazmaAppBuilder, "_load_env_files",
                            lambda self: monkeypatch.setenv("KAZMA_SECRET", sample))
    else:
        monkeypatch.setenv("KAZMA_SECRET", sample)
    start = {"script": launcher._bootstrap_bind_and_secret, "web": app.main,
             "factory": app.create_app, "file": app.create_app}
    if way == "cli":
        run = request.getfixturevalue("cli")
        start[way] = lambda: run(8000)
    with pytest.raises(SystemExit) as stopped:
        start[way]()
    assert stopped.value.code == 1
    out, err = capsys.readouterr()
    message = out + err
    assert message.startswith("Kazma cannot start.")
    assert message.count("KAZMA_SECRET") == 1
    assert "sample-install" in message and "32" in message and "remove" in message.lower()
    assert sample.strip().lower() not in message.lower()


@pytest.mark.asyncio
@pytest.mark.parametrize("index", range(len(_STARTUP_CASES)))
async def test_startup_access_report(index, first_start, monkeypatch):
    from kazma_core.security.hardening import SecurityHardeningRunner

    monkeypatch.setenv("KAZMA_SECRET", _STARTUP_CASES[index])
    check = await SecurityHardeningRunner(_ROOT).check_rbac_enforcement()
    assert not check.passed and check.severity == "high"
    assert ".env" in check.recommendation and "32" in check.recommendation


def test_launchers_share_startup_values():
    def has_copy(source):
        examples = set(_SECRET_EXAMPLES) - {"...", "\u2026"}
        return any(
            isinstance(node, ast.Constant) and isinstance(node.value, str)
            and node.value.strip().casefold() in examples
            for node in ast.walk(ast.parse(source))
        )

    assert not has_copy('status = "..."')
    for name in ("serve.py", "kazma-cli/kazma_cli/main.py", "kazma-ui/kazma_ui/app.py"):
        source = (_ROOT / name).read_text(encoding="utf-8")
        assert not has_copy(source), name
        assert has_copy(source + f"\nexample = {_STARTUP_CASES[0]!r}")


@pytest.mark.parametrize("generated", [True, False])
def test_factory_accepts_startup_secret(generated, first_start, launcher, monkeypatch):
    from kazma_ui import app

    if generated:
        app._ensure_generated_secrets()
        assert len(first_start["KAZMA_SECRET"]) >= 32
    else:
        monkeypatch.setenv("KAZMA_SECRET", "Owner-Test-Only-1234567890-abcdef")
    assert launcher._bootstrap_bind_and_secret() == "127.0.0.1"
    built = object()
    monkeypatch.setattr("kazma_core.runtime_ownership.RuntimeOwnership.acquire", lambda self: None)
    monkeypatch.setattr(app.KazmaAppBuilder, "_bootstrap_services", lambda self: None)
    monkeypatch.setattr(app.KazmaAppBuilder, "_build_surfaces", lambda self: built)
    assert app.create_app() is built


def test_startup_examples(monkeypatch):
    from kazma_core.security.boot_guard import secret_refusal

    for value in ("your-secure-secret-here", "your-secret", "your-secret-here",
                  "long-random-string", "xxx", "<another example>", "...", "\u2026"):
        for sample in (value, f'  "{value.upper()} " ', f"'{value}'"):
            monkeypatch.setenv("KAZMA_SECRET", sample)
            assert secret_refusal(), value


def test_tracked_startup_examples(monkeypatch):
    import re
    import subprocess

    from kazma_core.security.boot_guard import secret_refusal

    def unchecked(text):
        for match in re.finditer(r"""\bKAZMA_SECRET=("[^"\r\n]*"|'[^'\r\n]*'|<[^>\r\n]*>|[^\s#`"']+)""", text):
            value = match[1].strip("'\"").strip()
            if value and not value.startswith("$"):
                monkeypatch.setenv("KAZMA_SECRET", value)
                if not secret_refusal():
                    return True
        return False

    assert unchecked("# export KAZMA_SECRET='planted sample' # comment")
    assert not unchecked('KAZMA_SECRET=\nKAZMA_SECRET="$VAR"')
    files = subprocess.check_output(
        ["git", "ls-files", "-z", "--", ".env.example", "docker-compose*", "fly.toml",
         "deploy/", "docs/", "scripts/", "README*"], cwd=_ROOT,
    ).decode().split("\0")
    assert "fly.toml" in files
    missed = []
    for name in filter(None, files):
        path = _ROOT / name
        if path.name == ".env" or path.is_symlink() or not path.is_file():
            continue
        data = path.read_bytes()
        if b"KAZMA_SECRET=" in data and unchecked(data.decode(errors="replace")):
            missed.append(name)
    assert not missed


@pytest.mark.parametrize("way", ["cli", "script", "factory", "web"])
def test_startup_file_priority(way, first_start, launcher, monkeypatch):
    import sys

    from kazma_cli.main import main
    from kazma_ui import app

    def load(**kwargs):
        monkeypatch.setenv("KAZMA_SECRET", "Owner-Test-Only-1234567890-abcdef")
        return []

    monkeypatch.setenv("KAZMA_SECRET", "generate-a-long-random-string")
    monkeypatch.setattr("kazma_core.env_files.load_env_files", load)
    monkeypatch.setattr("kazma_core.db.store_reach.database_unreached", lambda *_: False)
    monkeypatch.setattr("kazma_core.tenant_context.set_current_tenant_id", lambda *_: None)
    monkeypatch.setattr("kazma_core.logging_config.setup_logging", lambda: None)
    monkeypatch.setattr("kazma_core.eventloop.set_windows_selector_policy", lambda: None)
    monkeypatch.setattr("kazma_core.shutdown.uvicorn_graceful_s", lambda: 1)
    monkeypatch.setattr("kazma_core.runtime_ownership.RuntimeOwnership.acquire", lambda self: None)
    monkeypatch.setattr(app.KazmaAppBuilder, "_bootstrap_services", lambda self: None)
    built = object()
    monkeypatch.setattr(app.KazmaAppBuilder, "_build_surfaces", lambda self: built)
    served = []
    monkeypatch.setattr("uvicorn.run", lambda app, **kw: served.append(app))
    monkeypatch.setattr(sys, "argv", ["kazma", "serve", "8000"])
    if way == "script":
        assert launcher._bootstrap_bind_and_secret() == "127.0.0.1"
    if way in ("factory", "script"):
        assert app.create_app() is built
    else:
        (main if way == "cli" else app.main)()
        assert served == [built]


@pytest.mark.asyncio
async def test_startup_report_priority(first_start, monkeypatch):
    from kazma_core.security.hardening import SecurityHardeningRunner

    monkeypatch.setenv("KAZMA_SECRET", "generate-a-long-random-string")
    monkeypatch.setenv("KAZMA_AUTH_DISABLED", "1")
    monkeypatch.setenv("KAZMA_HOST", "0.0.0.0")
    check = await SecurityHardeningRunner(_ROOT).check_rbac_enforcement()
    assert not check.passed and check.severity == "critical"
