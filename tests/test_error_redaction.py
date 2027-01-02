"""The shared error redactor strips secrets and paths -- and nothing else.

``kazma_core.errors`` redacts every message that reaches a client or an ops
alert. On 2026-09-25 the Postgres-dump alert started carrying its reason,
which made two gaps matter: a password inside a connection string
(``postgresql://user:secret@host``) passed straight through, and the
Windows-path rule matched the ``s://`` of every URL, so ``https://docs`` came
out as ``http<redacted>`` -- a redactor that eats the useful half of a message.
"""

from __future__ import annotations

import errno
import re
import sqlite3

import pytest
from kazma_core.errors import _REDACT, validation_error


@pytest.mark.parametrize("kind", ["space", "quota", "win112", "win39", "sqlite", "text", "sqlstate", "pgcode"])
def test_disk_full_code(kind):
    from kazma_core.errors import described_error, safe_error

    if kind in ("space", "quota"):
        exc = OSError(errno.ENOSPC if kind == "space" else errno.EDQUOT, "private")
    elif kind.startswith("win"):
        exc = OSError("private")
        exc.winerror = int(kind[3:])
    elif kind in ("sqlite", "text"):
        exc = sqlite3.OperationalError("database or disk is full" if kind == "text" else "private")
        if kind == "sqlite":
            exc.sqlite_errorcode = sqlite3.SQLITE_FULL
    else:
        exc = RuntimeError("private")
        setattr(exc, kind, "53100")
    outer = ValueError("wrapper")
    outer.__cause__ = exc
    assert safe_error(exc, log=False).code == "disk_full"
    assert described_error("Save failed", outer).code == "disk_full"
    outer.__cause__ = outer
    assert safe_error(outer, log=False).code == "invalid_input"
    assert safe_error(OSError("disk full"), log=False).code == "io_error"
    busy = sqlite3.OperationalError("database or disk is full")
    busy.sqlite_errorcode = sqlite3.SQLITE_BUSY
    assert safe_error(busy, log=False).code == "database_unavailable"


@pytest.mark.parametrize("path", [
    r"C:\\Users\\Private\\file.txt", r"'C:\Users\Some Private\file.txt'",
    r"\\Private\share\file.txt", '"/tmp/Some Private/file.txt"',
    *[f"/{root}/Private/file.txt" for root in ("srv", "mnt", "tmp", "data", "app", "usr", "run", "custom")],
])
def test_private_paths(path, monkeypatch):
    from kazma_core.errors import described_error, redact_secrets, safe_error, tool_error_reason

    monkeypatch.setenv("KAZMA_VERBOSE_ERRORS", "1")
    exc = ValueError(f"cannot open {path} today")
    assert validation_error(exc) == "cannot open <redacted> today"
    assert "Private" not in safe_error(exc, log=False)
    assert "Private" not in described_error("Open failed", exc)
    assert redact_secrets(path) == path
    assert tool_error_reason(path).strip("'\"") == "file.txt"


@pytest.mark.parametrize("path", [
    "file:///home/private", "sqlite:////home/private", "sqlite+aiosqlite:///db/private",
    "//home/private", "-I/OPT/private", "في/Users/private", "/api/../home/private",
    "/api/../custom/private", "/api/etc/private", "/.hidden/private", "/~/private",
    r'''"C:\\Users\\O'Neil\\private.txt"''', """'/tmp/a"b/private'""",
])
def test_repair_private_path(path):
    assert "private" not in validation_error(ValueError(path))


@pytest.mark.parametrize("words", [
    "https://example.com/home/name http://example.com/var/x", "/ or /)",
    "/v1/chat /v1beta/models /v2/messages /openai/models /health/live /settings/hub",
    '"/swarm status" \x60/swarm\x60 /swarm، /swarm؛ /swarm؟',
    *(f"{mark}/swarm{mark}" for mark in "\u200e\u200f\u2066\u2067\u2068\u2069"),
])
def test_repair_readable(words):
    assert validation_error(ValueError(words)) == words


@pytest.mark.parametrize("lang", ["en", "ar"])
def test_repair_projects_refusal(lang):
    from kazma_core.errors import refusal_message
    from kazma_core.workspace.projects_folder import ProjectsFolderRefused, problem_words

    exc = ProjectsFolderRefused("relative")
    exc.message = exc.message.replace(problem_words("relative"), problem_words("relative", lang))
    assert refusal_message(exc) == exc.message


def test_repair_provider_sentence():
    import httpx
    from kazma_core.provider_check import failure_sentence

    words = "Invalid URL (POST /v1/v1/chat/completions)"
    response = httpx.Response(404, json={"error": {"message": words}})
    exc = httpx.HTTPStatusError("missing", request=httpx.Request("POST", "https://example.org"), response=response)
    assert failure_sentence(exc, key="", address="") == (
        "The provider has no such model, or the address is wrong (HTTP 404): " + words
    )


@pytest.mark.parametrize("words", ["No such file: report.txt", "sqlite: database is locked"])
def test_a_word_before_a_colon_is_no_path(words):
    assert validation_error(ValueError(words)) == words


@pytest.mark.parametrize("glue", ["?file=", "?a=1&f=", ","])
def test_a_private_path_inside_an_address(glue):
    words = f"see https://example.com/users/list{glue}/home/private/x"
    assert validation_error(ValueError(words)) == words.replace("/home/private/x", "<redacted>")


def test_a_relative_path_keeps_its_name_for_the_model():
    from kazma_core.errors import tool_error_reason

    words = "bad JSON path: 'src/home/page.tsx' in shop/users/list"
    assert tool_error_reason(words) == words


@pytest.mark.parametrize("words,said", [
    ("No such file: b'/home/sara/private.db'", "No such file: b'private.db'"),
    ("see https://h.io/a?file=/home/sara/f.txt", "see https://h.io/a?file=f.txt"),
])
def test_the_model_gets_the_name_of_a_private_file_only(words, said):
    from kazma_core.errors import tool_error_reason

    assert tool_error_reason(words) == said


def test_validation_instructions_survive():
    words = ("chat_id must be an integer, use either a/b or c/d, 24/7 and/or 27/12/2026. "
             "See https://example.com/a/b or /api/chat/stream and try /swarm.")
    assert validation_error(ValueError(words)) == words


@pytest.mark.parametrize("raw,gone,kept", [
    ("connect postgresql://kazma:s3cr3t@localhost:5433/kazma failed", "s3cr3t", "localhost:5433"),
    (r"cannot open C:\Users\balfa\kazma\kazma-data\x.db", r"C:\Users", "cannot open"),
    ("cannot open C:/Users/balfa/x.db", "C:/Users", "cannot open"),
    ("password=hunter2 in the payload", "hunter2", "payload"),
    ("token: ghp_abcdefghijkl1234", "ghp_abcdefghijkl1234", ""),
])
def test_secrets_and_paths_are_redacted(raw, gone, kept):
    out = validation_error(RuntimeError(raw))
    assert gone not in out
    assert kept in out


@pytest.mark.parametrize("url", [
    "https://docs.example.com/guide",
    "http://127.0.0.1:9090/health/ready",
    "see https://github.com/KazmaAI/kazma/actions for the run",
])
def test_a_url_without_credentials_survives(url):
    assert validation_error(RuntimeError(url)) == url


def test_negative_control_the_old_path_rule_ate_urls():
    """The previous Windows-path alternative, on its own, mangles a URL."""
    old = re.compile(r"""[A-Za-z]:[\\/][^\s'"]*""")
    assert old.sub("<redacted>", "see https://docs.example.com") == "see http<redacted>"
    assert _REDACT.sub("<redacted>", "see https://docs.example.com") == "see https://docs.example.com"
