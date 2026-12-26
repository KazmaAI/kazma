"""The one answer to "does this text hold a credential?".

Live 2026-10-02: the security report counted 48 "hardcoded secrets" in the
install, none of them a credential. Its keyword patterns flagged any quoted
string after ``token =`` (an environment variable's name, a settings key,
the known-bad default ``serve.py`` keeps in order to refuse it) and missed
a token written in a known format without a keyword. Every value here is
built, so no test file carries a credential-shaped literal, and it is the
same on every run, so no value is one that the scan rightly ignores.
"""

from __future__ import annotations

import base64
import re
import string
from pathlib import Path

import pytest
from kazma_core.security.secret_scan import _PLACEHOLDER_WORDS, find_credentials

_ALNUM = string.ascii_letters + string.digits


def _mixed(n: int, chars: str = _ALNUM) -> str:
    """*n* distinct characters that look random and are the same on every run.

    Distinct characters give the most entropy a value of that length can have
    (the scan's floor is 3.0 bits a character). 23 has no divisor in common
    with 62 or 36, so the steps reach every character once.
    """
    assert n <= len(chars) in (62, 36)
    return "".join(chars[(5 + 23 * i) % len(chars)] for i in range(n))


def _hex(n: int) -> str:
    """*n* bytes in hex: digits and letters, a digit first."""
    return ("9f4e2b7d1c6a8053" * 4)[:2 * n]


def _kinds(text: str, *, bare: bool = False) -> list[str]:
    return [f.kind for f in find_credentials(text, bare_values=bare)]


_BODY = base64.b64encode(bytes(range(120))).decode()

FOUND = {
    "quoted api key": (lambda: f'api_key = "{_mixed(32)}"', False, "credential"),
    "quoted password": (lambda: f'DB_PASSWORD = "{_mixed(12)}"', False, "password"),
    "json key": (lambda: f'{{"client_secret": "{_mixed(40)}"}}', False, "credential"),
    "yaml value": (lambda: f"  api_key: {_mixed(32)}", True, "credential"),
    "env line": (lambda: f"export SLACK_TOKEN={_mixed(30)}", True, "credential"),
    "uuid key": (lambda: f'api_key = "{_hex(4)}-{_hex(2)}-{_hex(2)}-{_hex(2)}-{_hex(6)}"', False, "credential"),
    "hex secret": (lambda: f'secret = "{_hex(16)}"', False, "credential"),
    "url password": (lambda: f'url = "postgresql://kazma:{_mixed(18)}@db:5432/kazma"', False, "password in a URL"),
    "github token in a url": (lambda: f"https://x-access-token:ghp_{_mixed(36)}@github.com/o/r", False, "GitHub token"),
    "aws key id": (lambda: "AKIA" + _mixed(16, string.ascii_uppercase + string.digits), False, "AWS access key id"),
    "pem block": (lambda: "-----BEGIN RSA PRIVATE KEY-----\n" + _BODY[:64] + "\n" + _BODY[64:128], False, "private key"),
    "pem in one string": (lambda: 'KEY = "-----BEGIN PRIVATE KEY-----' + chr(92) + "n" + _BODY[:64] + '"',
                          False, "private key"),
}

NOT_FOUND = {
    "an environment variable's name": ('token = "KAZMA_X_TOKEN"', False),
    "a settings key": ('key = "connectors.telegram.bot_token"', False),
    "an identifier": ('token_kind = "default_token_v2"', False),
    "serve.py's known-bad default": ('_KNOWN_BAD_SECRET = "kazma-local-dev-secret"', False),
    "a token endpoint": ('TOKEN_URL = "https://oauth2.googleapis.com/token"', False),
    "a weak local default in a url": ('url = "postgresql://kazma:kazma@localhost/kazma"', False),
    "an f-string": ('token = f"kazma_{secrets.token_hex(32)}"', False),
    "AWS's documented example": ("AKIAIOSFODNN7EXAMPLE", False),
    "an ellipsis": ('token: "123456:ABC-DEF..."', False),
    "a demo placeholder": ('token = "demo-ab12cd34ef-token"', False),
    "a mask": ('password = "********"', False),
    "a template": ("api_key: ${DEEPSEEK_API_KEY}", True),
    "a vault pointer": ("api_key: vault://cfg:providers.x", True),
    "code checking for a pem header": ('if "-----BEGIN PRIVATE KEY-----" in text:', False),
    "a call in a config-looking line": ("token = compute_ab12cd34ef56()", True),
    "an unquoted value in code": ("api_key = ab12cd34ef56gh78ij90", False),
}


@pytest.mark.parametrize("name", sorted(FOUND))
def test_a_credential_is_found(name: str) -> None:
    make, bare, kind = FOUND[name]
    text = make()
    assert _kinds(text, bare=bare) == [kind], name


@pytest.mark.parametrize("name", sorted(NOT_FOUND))
def test_a_stand_in_is_not_a_credential(name: str) -> None:
    text, bare = NOT_FOUND[name]
    assert _kinds(text, bare=bare) == [], name


def test_findings_name_the_line_and_never_the_value() -> None:
    key = _mixed(32)
    text = f"# config\nname = 'kazma'\napi_key = \"{key}\"\n"
    findings = find_credentials(text)
    assert [(f.line, f.kind) for f in findings] == [(3, "credential")]
    assert key not in repr(findings)


def test_password_encryption_names_a_method_and_a_real_password_is_still_found() -> None:
    """``password_encryption = 'scram-sha-256'`` is the method, not a password.

    The line is the one in ``postgres_service.py``. A real password on the
    next lines is still found: the control that the exemption is the method.
    """
    source = (
        Path(__file__).resolve().parents[1] / "kazma-core" / "kazma_core" / "postgres_service.py"
    ).read_text(encoding="utf-8")
    assert find_credentials(source) == []
    method = next(
        line.strip()
        for line in source.splitlines()
        if "password_encryption" in line and "scram-sha-256" in line
    )
    real = _mixed(16)
    text = "\n".join([
        method,
        "password_encryption = 'md5'",
        f"password_encryption = '{real}'",
        f'DB_PASSWORD = "{real}"',
    ])
    findings = find_credentials(text)
    assert [(f.line, f.kind) for f in findings] == [(3, "password"), (4, "password")]
    assert real not in repr(findings)


def test_the_old_keyword_patterns_flagged_the_stand_ins() -> None:
    """Negative control: the hardening module's patterns before 2026-10-02
    flag stand-ins this detector leaves alone."""
    old = [
        re.compile(r"""(?:api[_-]?key|apikey)\s*[=:]\s*['"][A-Za-z0-9_\-]{16,}['"]""", re.I),
        re.compile(r"""(?:secret|secret[_-]?key)\s*[=:]\s*['"][A-Za-z0-9_\-]{16,}['"]""", re.I),
        re.compile(r"""(?:token|access[_-]?token|auth[_-]?token)\s*[=:]\s*['"][A-Za-z0-9_\-]{16,}['"]""", re.I),
        re.compile(r"""(?:password|passwd|pwd)\s*[=:]\s*['"][^'"]{8,}['"]""", re.I),
    ]
    flagged = [
        name for name, (text, _bare) in NOT_FOUND.items()
        if any(p.search(text) for p in old)
    ]
    assert {"serve.py's known-bad default", "a demo placeholder", "a mask"} <= set(flagged)
    assert all(_kinds(NOT_FOUND[n][0], bare=NOT_FOUND[n][1]) == [] for n in flagged)


@pytest.mark.parametrize("bare", [False, True])
def test_assignment_name_variants(bare):
    names = {"secret", "token", "credential", "credentials"}
    names.update(prefix + sep + "key" for prefix in ("api", "private", "access", "auth")
                 for sep in ("", "_", "-", "."))
    passwords = {"password", "passwd", "pwd"}
    value = _mixed(32)
    for name in names | passwords | {"passw"}:
        text = f"{name}={value}" if bare else f'{name}="{value}"'
        expected = "password" if name in passwords else "credential"
        assert _kinds(text, bare=bare) == ([] if name == "passw" else [expected]), name


def test_the_built_values_are_no_stand_ins() -> None:
    """Each length and set of characters the cases use, without the scan's own answer."""
    values = [_mixed(n) for n in (12, 16, 18, 30, 32, 36, 40)]
    values += [_mixed(16, string.ascii_uppercase + string.digits), _hex(16)]
    for value in values:
        assert not any(word in value.lower() for word in _PLACEHOLDER_WORDS), value
        assert any(c.isdigit() for c in value) and any(c.isalpha() for c in value), value
        assert len(set(value)) >= min(len(value), 16), value
