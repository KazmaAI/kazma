"""Startup posture check: never open the API to a network by accident.

The launchers require KAZMA_SECRET off loopback. The app generates a
missing local secret. Either secret takes priority over KAZMA_AUTH_DISABLED.

* KAZMA_AUTH_DISABLED and KAZMA_DEV_WS_BYPASS require a loopback bind
  without a declared proxy, regardless of the secret.
* ``KAZMA_DEMO_MODE`` exists precisely to serve a public throwaway demo
  without login (``fly.toml``). Refusing it would break the thing it is for,
  so it is allowed and announced loudly instead. It is checked LAST, so the
  two refusals above still apply inside a demo — demo mode means "no login",
  not "every switch is fair game".

This lives in one module because the bind/secret checks were already
copy-pasted into both entry points, and a check that lives in each caller is
a check that will go missing from one of them — the same failure that let
every chat-platform Install button bypass ``ALLOWED_PACKAGES`` until
2026-09-12 (``kazma_core.system.installer``).
"""

from __future__ import annotations

import os

__all__ = [
    "CHAT_APPS_OPEN_SWITCH",
    "LOOPBACK_HOSTS",
    "OPEN_SWITCHES",
    "SECURITY_SWITCHES",
    "open_switches_refusal",
    "WEAK_SECRET_CHARS",
    "env_flag",
    "exposure",
    "is_loopback",
    "exposed_switch",
    "secret_refusal",
    "open_switches_on",
    "check_exposure_posture",
    "note_launcher_checked",
    "factory_exposure_refusal",
]

#: Hosts that are not reachable from another machine.
LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "::1", "localhost"})

#: Shorter than this, a ``KAZMA_SECRET`` set by hand is guessable at scale. A
#: generated one is 64 hex characters (256 bits). ``kazma_ui.auth`` warns at
#: boot, and the security report fails its access check below it.
WEAK_SECRET_CHARS = 20

_SECRET_EXAMPLES = (
    "kazma-local-dev-secret",
    "your-strong-random-secret-here",
    "generate-a-long-random-string",
    "your-strong-secret-here",
    "your-strong-secret",
    "your-secure-secret-here",
    "your-secret",
    "your-secret-here",
    "long-random-string",
    "xxx",
    "...",
    "…",
)


_COMMON_PASSWORDS = frozenset({
    "admin", "administrator", "abc", "changeme", "default", "dragon", "football",
    "guest", "iloveyou", "kazma", "letmein", "login", "monkey", "pass", "passw0rd",
    "password", "passwords", "princess", "qwerty", "qwertyuiop", "root", "secret",
    "sunshine", "superman", "test", "trustno", "welcome", "whatever", "qwertyui", "zxcvbnm",
    "1q2w3e4r", "1qaz2wsx", "abcd", "admin@", "asdfghjkl", "p@ssw0rd", "qwer", "كاظمه", "كلمهالسر",
})


def _guessable(value: str) -> bool:
    if len(value) < 8:
        return True
    # ١٢٣ are the same digits as 123, and a word is as easy with either ending.
    folded = "".join(str(int(c)) if c.isdecimal() else c for c in value.casefold().replace("ة", "ه"))
    if folded.rstrip("0123456789!") in _COMMON_PASSWORDS:
        return True
    for signs in ("0123456789", "abcdefghijklmnopqrstuvwxyz"):
        run = signs * (len(folded) // len(signs) + 2)  # a run may start again: 1234567890123456
        if folded in run or folded in run[::-1]:
            return True
    for size in range(1, min(8, len(folded) // 2) + 1):
        if len(folded) % size == 0 and folded == folded[:size] * (len(folded) // size):
            return True
    return False


def _restart_secret_refusal() -> str:
    """Check the guard's serve.py bind before stopping the running server."""
    return secret_refusal(os.environ.get("KAZMA_HOST", "127.0.0.1").strip() or "127.0.0.1")


def secret_refusal(host: str | None = None) -> str:
    """Examples are refused everywhere. A reachable server also rejects easy guesses."""
    value = os.environ.get("KAZMA_SECRET", "").strip()
    if not value:
        return ""
    if len(value) >= 2 and value[0] in ("'", '"') and value[-1] == value[0]:
        value = value[1:-1].strip()
    if value.casefold() in _SECRET_EXAMPLES or (value.startswith("<") and value.endswith(">")):
        reason = "matches a hardcoded default or example"
    elif host is not None and exposure(host) and _guessable(value):
        reason = "is too easy to guess for network access"
    else:
        return ""

    from kazma_core.env_files import _install_env_file

    try:
        where = str(_install_env_file())
    except (OSError, RuntimeError):
        where = "the installation's .env"
    return (
        f"Kazma cannot start. KAZMA_SECRET {reason}. "
        f"In {where}, set 32 random characters generated with "
        'python -P -c "import secrets; print(secrets.token_hex(16))". '
        "Update the environment too if set there. For local startup, you can remove the line "
        "and unset the variable to let Kazma generate one."
    )


#: The switches that decide how open Kazma is. Product code reads them only
#: through :func:`env_flag` (gate: ``tests/test_security_switch_spelling.py``):
#: each place kept its own list of spellings, and they disagreed -- the
#: middleware honoured ``KAZMA_DEV_WS_BYPASS=on`` that this guard read as off,
#: and ``KAZMA_PRODUCTION=on`` meant production to the vault and not to the
#: auth gate (security audit 2026-11-10). The chat apps' two
#: (``kazma_gateway.sender_rule``, 2026-11-11) decide who may message Kazma
#: through a bot whose allowlist is empty.
SECURITY_SWITCHES: frozenset[str] = frozenset({
    "KAZMA_PRODUCTION",
    "KAZMA_AUTH_DISABLED",
    "KAZMA_DEMO_MODE",
    "KAZMA_DEV_WS_BYPASS",
    "KAZMA_GATEWAY_OPEN_TO_EVERYONE",
    "KAZMA_GATEWAY_STRICT_ALLOWLIST",
    "KAZMA_LOOPBACK_AUTOLOGIN",
    "KAZMA_TRUST_LAN",
    "KAZMA_SESSION_OPEN_TAKEOVER",
    # Spaces S4-08: the install is public, and the cloud profile's checks
    # run at boot (``kazma_core.security.cloud_profile``).
    "KAZMA_CLOUD_PROFILE",
})

_TRUTHY = frozenset({"1", "true", "yes", "on"})

#: The chat apps' switch that lets anyone message a bot whose allowlist is
#: empty (``kazma_gateway.sender_rule``); ``KAZMA_GATEWAY_STRICT_ALLOWLIST``
#: set too wins over it, so it does nothing then.
CHAT_APPS_OPEN_SWITCH = "KAZMA_GATEWAY_OPEN_TO_EVERYONE"
#: The open switches: each lets someone in who has not signed in as
#: themselves -- sign-in off, a visitor taken for the owner, a chat app open
#: to anyone who can message its bot, a chat season anyone allowed may take
#: over. The one list, read through :func:`open_switches_on`: the cloud
#: profile refuses every one (Spaces S4-08, ``cloud_profile``), and so does a
#: boot once a second account exists (S4-03, :func:`open_switches_refusal`).
#: ``KAZMA_LOOPBACK_AUTOLOGIN`` hands a proxied loopback peer the owner's
#: auto-login, ``KAZMA_TRUST_LAN`` any private-network peer (a Docker bridge
#: included). Once a second person has an account both already do nothing
#: (``kazma_ui.auth.everyone_signs_in`` ends every peer trust); they are
#: refused anyway, so a lab that relied on one is told at start rather than
#: finding its auto-login gone, and so a fault in that one rule never reopens
#: either.
OPEN_SWITCHES: tuple[str, ...] = (
    "KAZMA_AUTH_DISABLED",
    "KAZMA_DEMO_MODE",
    "KAZMA_DEV_WS_BYPASS",
    "KAZMA_LOOPBACK_AUTOLOGIN",
    "KAZMA_TRUST_LAN",
    CHAT_APPS_OPEN_SWITCH,
    "KAZMA_SESSION_OPEN_TAKEOVER",
)


def open_switches_on() -> list[str]:
    """The :data:`OPEN_SWITCHES` that are on, in their order. The chat apps'
    open switch counts only while the strict allowlist does not override
    it, as the sender rule reads them. In memory."""
    return [name for name in OPEN_SWITCHES
            if env_flag(name) and not (name == CHAT_APPS_OPEN_SWITCH
                                       and env_flag("KAZMA_GATEWAY_STRICT_ALLOWLIST"))]


def env_flag(name: str) -> bool:
    """True when *name* is set to a truthy value: ``1``, ``true``, ``yes``, ``on``.

    The one reader of :data:`SECURITY_SWITCHES`, so the boot guard and the
    middleware cannot disagree about whether a switch is on.
    """
    return os.environ.get(name, "").strip().lower() in _TRUTHY


def open_switches_refusal() -> str:
    """Why Kazma refuses to start, or ``""``: once a second account exists,
    no switch of :data:`OPEN_SWITCHES` may be on (Spaces S4-03). With people
    on an install who do not all trust each other, sign-in off, demo mode or
    a bot that answers anyone hands every one of them -- and anyone who can
    reach it -- what the owner's sign-in guards. With no switch on nothing is
    read; with one on, the accounts are read from the identity store
    (blocking: call it once the settings store answers). An identity store
    that cannot answer is a refusal: unknown is never a pass."""
    on = open_switches_on()
    if not on:
        return ""
    from kazma_core.spaces import identity

    try:
        others = identity.accounts_besides_owner()
    except identity.IdentityUnavailable as exc:
        return (
            f"Kazma will not start: {', '.join(on)} {'is' if len(on) == 1 else 'are'} on, and whether "
            f"people other than the owner have accounts could not be read ({type(exc).__name__}). "
            "Turn the switch off in the install's .env, or start Kazma when its settings database answers."
        )
    if not others:
        return ""
    names = ", ".join(str(a.get("name") or a.get("id") or "") for a in others)
    return (
        f"Kazma will not start: {', '.join(on)} {'lets' if len(on) == 1 else 'let'} anyone in "
        f"without signing in, and these accounts besides the owner's exist: {names}. Once a "
        "second person has an account these switches are refused (Spaces S4-03). Turn "
        f"{'it' if len(on) == 1 else 'them'} off in the install's .env (remove the line, or set "
        "it to 0), then start Kazma again."
    )


def is_loopback(host: str) -> bool:
    return str(host or "").strip().lower() in LOOPBACK_HOSTS


def exposure(host: str) -> str:
    """How another machine reaches Kazma on *host*; ``""`` when nothing can.

    A loopback bind is not private when a reverse proxy on the same machine
    fronts it (a Cloudflare tunnel, nginx, Caddy): every visitor arrives
    from ``127.0.0.1``. ``KAZMA_TRUSTED_PROXIES`` is how an operator says one
    does, so a declared proxy is exposure -- any entry, even the ``*`` that
    ``kazma_ui.auth`` refuses to trust: it still says a proxy is there.
    Until 2026-10-02 only the bind counted, and ``KAZMA_AUTH_DISABLED``
    behind a tunnel started cleanly with every ``/api`` route open to the
    internet.
    """
    if not is_loopback(host):
        return f"a non-loopback bind ({host})"
    if any(p.strip() for p in os.environ.get("KAZMA_TRUSTED_PROXIES", "").split(",")):
        return "a declared reverse proxy (KAZMA_TRUSTED_PROXIES)"
    return ""


def check_exposure_posture(host: str) -> tuple[bool, str]:
    """Decide whether this bind + auth-switch combination may start.

    Returns ``(ok, message)``. ``ok=False`` means refuse to start and print
    *message*; ``ok=True`` with a non-empty *message* is a warning to print
    and carry on. Pure — the caller owns the exit, so this is testable
    without spawning a server.
    """
    reached = exposure(host)
    if not reached:
        return True, ""

    switch = exposed_switch()
    if switch == "KAZMA_AUTH_DISABLED":
        return False, (
            f"\n  [SECURITY] KAZMA_AUTH_DISABLED with {reached} — "
            "refusing to start.\n"
            "  A secret does not help meet the local-only requirement for this switch.\n"
            "  KAZMA_SECRET takes priority over KAZMA_AUTH_DISABLED.\n\n"
            "  Fix one of:\n"
            "    unset KAZMA_AUTH_DISABLED         (use the secret you set)\n"
            "    KAZMA_HOST=127.0.0.1, no proxy    (keep it local)\n"
            "    KAZMA_DEMO_MODE=1                 (a PUBLIC throwaway demo, "
            "no real data)\n"
        )

    if switch == "KAZMA_DEV_WS_BYPASS":
        return False, (
            f"\n  [SECURITY] KAZMA_DEV_WS_BYPASS with {reached} — "
            "refusing to start.\n"
            "  Every WebSocket handshake would skip authentication, including "
            "the chat socket\n"
            "  that carries the turn stream. KAZMA_PRODUCTION blocks this "
            "switch, but that label\n"
            "  is opt-in and a VPS or tunnel does not set it — which is the "
            "same gap that let\n"
            "  KAZMA_AUTH_DISABLED through before this guard existed.\n\n"
            "  Fix one of:\n"
            "    unset KAZMA_DEV_WS_BYPASS         (use the secret you set)\n"
            "    KAZMA_HOST=127.0.0.1, no proxy    (keep it local)\n"
        )

    if refusal := secret_refusal(host):
        return False, refusal

    if env_flag("KAZMA_DEMO_MODE"):
        return True, (
            f"\n  [SECURITY] KAZMA_DEMO_MODE with {reached}.\n"
            "  The ENTIRE auth gate is disabled and every /api endpoint is "
            "open to the network.\n"
            "  This is what demo mode is for — only run it on a throwaway "
            "instance with no real\n"
            "  data, credentials or vault.\n"
        )

    return True, ""


# ── Launchers that skip the check ───────────────────────────────────────
#
# ``serve.py``, ``kazma serve`` and ``kazma-web`` run the check above before
# they start the server. The Docker image uses uvicorn's factory directly.

#: The host a launcher in this process checked and found allowed.
_launcher_checked: list[str | None] = [None]

#: The switches the check above refuses on an exposed bind.
_REFUSED_WHEN_EXPOSED = ("KAZMA_AUTH_DISABLED", "KAZMA_DEV_WS_BYPASS")


def exposed_switch() -> str:
    """The first active switch that requires a private bind."""
    return next((name for name in _REFUSED_WHEN_EXPOSED if env_flag(name)), "")


def note_launcher_checked(host: str) -> None:
    """A launcher ran :func:`check_exposure_posture` for *host* and it passed."""
    _launcher_checked[0] = str(host or "").strip() or None


def _uvicorn_cli_host(argv: list[str]) -> str | None:
    """The host uvicorn's command line binds, when uvicorn is the program.

    ``None`` when uvicorn is not the program or the bind cannot be told
    (a file descriptor handed over). Without ``--host`` uvicorn binds its
    ``UVICORN_HOST`` or ``127.0.0.1``.
    """
    if not argv:
        return None
    prog = str(argv[0]).replace("\\", "/").lower()
    # `python -m uvicorn` (the Docker images) or the `uvicorn` console script.
    if not (
        prog.endswith("/uvicorn/__main__.py")
        or prog.rsplit("/", 1)[-1] in ("uvicorn", "uvicorn.exe", "uvicorn-script.py")
    ):
        return None
    if "--fd" in argv or any(a.startswith("--fd=") for a in argv):
        return None
    for i, arg in reversed(list(enumerate(argv))):  # given twice, uvicorn takes the last
        if arg == "--host" and i + 1 < len(argv):
            return argv[i + 1]
        if arg.startswith("--host="):
            return arg.split("=", 1)[1]
    return os.environ.get("UVICORN_HOST") or "127.0.0.1"


def factory_exposure_refusal(argv: list[str] | None = None) -> str:
    """Why the app factory must not build this app; ``""`` when it may.

    Use the launcher's actual bind even after loading the installation file.
    With no launcher, prefer uvicorn's command line over KAZMA_HOST.
    """
    import sys

    host = _launcher_checked[0] or _uvicorn_cli_host(list(sys.argv if argv is None else argv))
    if host is None:
        host = (os.environ.get("KAZMA_HOST") or "").strip() or None
    if host is None and (switch := exposed_switch()):
        return (
            f"\n  [SECURITY] {switch} is on and this launcher's bind address "
            "is unknown — refusing to build the app.\n"
            "  A switch that turns sign-in off is allowed on this machine only, "
            "and nothing here says\n"
            "  the server listens on this machine only.\n\n"
            "  Fix one of:\n"
            f"    unset {switch}\n"
            "    KAZMA_HOST=127.0.0.1               (say the bind is loopback)\n"
            "    start Kazma with serve.py, `kazma serve` or `kazma-web`\n"
        )
    if host is None and (refusal := secret_refusal("0.0.0.0")):  # nosec B104 - judged, not bound
        return refusal  # nothing says that the server listens on this machine only
    ok, message = check_exposure_posture("127.0.0.1" if host is None else host)
    return "" if ok else message


#: What running this module answers when Kazma would refuse to start (Python's own errors exit 1).
START_REFUSED_EXIT = 3

if __name__ == "__main__":
    # Asked in the install folder before an update or a deploy stops Kazma.
    import sys

    from kazma_core.env_files import load_env_files

    try:
        load_env_files()
        _refusal = _restart_secret_refusal()
    except ValueError as _exc:  # a settings file that a start could not read either
        _refusal = str(_exc)
    print(_refusal, file=sys.stderr)
    sys.exit(START_REFUSED_EXIT if _refusal else 0)
