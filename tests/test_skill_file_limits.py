"""A damaged skill record is refused, marketplace text stays outside, and the
IDE server reads up to its own limit."""

from __future__ import annotations

import asyncio
import gzip
import json
import os
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

_BODY = "---\nname: test-skill\ndescription: A test skill\n---\nThis is the skill body.\n"
_REPAIR = "from its source; if you trust it: kazma agent-skills sign <its folder>"


def _folder(parent: Path, record: str | None = None) -> Path:
    folder = parent / "test-skill"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(_BODY, encoding="utf-8")
    if record is not None:
        (folder / ".kazma-install.json").write_text(record, encoding="utf-8")
    return folder


@pytest.fixture
def secret():
    with patch.dict(os.environ, {"KAZMA_SECRET": "test-integrity-secret-123"}):
        yield


def _verdict(folder: Path):
    from kazma_core.agent_skills.integrity import verify_skill

    return verify_skill(folder / "SKILL.md")


def test_a_damaged_install_record_is_refused(tmp_path: Path, secret, monkeypatch) -> None:
    from kazma_core.agent_skills import catalog, discovery
    from kazma_core.agent_skills.integrity import read_install_meta
    from kazma_core.agent_skills.tools import list_agent_skills
    from kazma_core.security.hardening import SecurityHardeningRunner

    folder = _folder(tmp_path)
    monkeypatch.setattr(discovery, "skill_base_dirs", lambda **_: [("user", tmp_path)])
    for text in ("{", "[]", "null", '"x"', '{"signature": "abc"}', '{"algo": "hmac-sha256"}'):
        (folder / ".kazma-install.json").write_text(text, encoding="utf-8")
        assert isinstance(read_install_meta(folder), dict)
        verdict = _verdict(folder)
        assert not verdict.ok and "damaged" in verdict.reason and _REPAIR in verdict.reason
        assert catalog.skill_integrity(discovery.discover_skills()["test-skill"])[0] == "refused"
    assert "damaged" in asyncio.run(list_agent_skills())
    assert "refused at activation" in SecurityHardeningRunner(tmp_path)._skills().recommendation


def test_signing_and_a_new_install_repair_a_damaged_record(tmp_path: Path, secret) -> None:
    from kazma_cli.main import _agent_skills_sign
    from kazma_core.agent_skills.installer import _copy_skill

    signed = _folder(tmp_path / "signed", "{")
    assert not _verdict(signed).ok and _agent_skills_sign(str(signed)) is True
    assert _verdict(signed).ok and _verdict(signed).signed
    src, dest = _folder(tmp_path / "src"), tmp_path / "dest"
    placed = _folder(dest, '{"algo": "hmac-sha256"}')
    assert not _verdict(placed).ok
    _copy_skill(src, dest, source="owner/repo")
    assert _verdict(placed).ok and _verdict(placed).signed


def _agent(folder: Path):
    from kazma_core.agent_skills.discovery import AgentSkill
    from kazma_core.agent_skills.parser import parse_skill_md

    parsed = parse_skill_md(_BODY, path=folder / "SKILL.md", directory_name="test-skill")
    return AgentSkill(
        name="test-skill", description="A test skill", location=(folder / "SKILL.md").resolve(),
        scope="user", parsed=parsed, enabled=True, source="owner/repo",
    )


def test_a_skill_without_a_record_and_one_with_only_a_source_still_load(tmp_path: Path, secret) -> None:
    from kazma_core.agent_skills.catalog import format_skill_activation
    from kazma_core.agent_skills.integrity import write_install_meta

    bare = _folder(tmp_path / "bare")
    assert _verdict(bare).ok and not _verdict(bare).signed
    sourced = _folder(tmp_path / "sourced")
    write_install_meta(sourced, {"source": "owner/repo"})
    assert _verdict(sourced).ok and not _verdict(sourced).signed and "unsigned" in _verdict(sourced).reason
    skill = _agent(sourced)
    loaded = format_skill_activation(skill)
    assert "unsigned" in loaded and "This is the skill body" in loaded and "Refusing" not in loaded


def test_a_signed_record_counts_in_every_encoding_json_has(tmp_path: Path, secret, monkeypatch) -> None:
    from kazma_core.agent_skills.integrity import compute_skill_signature

    folder = _folder(tmp_path)
    record = json.dumps(compute_skill_signature(_BODY))
    for encoding in ("utf-8", "utf-8-sig", "utf-16"):
        (folder / ".kazma-install.json").write_bytes(record.encode(encoding))
        assert _verdict(folder).signed and _verdict(folder).ok, encoding

    def held(_path):
        raise PermissionError("held by another program")

    monkeypatch.setattr(Path, "read_bytes", held)
    verdict = _verdict(folder)
    assert not verdict.ok and "Try again" in verdict.reason and "sign" not in verdict.reason


def test_one_skill_that_cannot_be_checked_leaves_the_others_and_is_not_offered(
    tmp_path: Path, secret, monkeypatch, capsys,
) -> None:
    from kazma_cli.main import _agent_skills_list
    from kazma_core.agent_skills import catalog, discovery
    from kazma_core.agent_skills.tools import list_agent_skills
    from kazma_core.security.hardening import SecurityHardeningRunner

    _folder(tmp_path, "[" * 200_000)
    other = tmp_path / "other-skill"
    other.mkdir()
    (other / "SKILL.md").write_text(_BODY.replace("test-skill", "other-skill"), encoding="utf-8")
    monkeypatch.setattr(discovery, "skill_base_dirs", lambda **_: [("user", tmp_path)])
    assert set(discovery.discover_skills()) == {"other-skill", "test-skill"}
    check = catalog._activation_integrity

    def broken(skill, **kw):
        if skill.name == "test-skill":
            raise RuntimeError("boom")
        return check(skill, **kw)

    for stand_in in (check, broken):  # refused, then a check that did not finish
        monkeypatch.setattr(catalog, "_activation_integrity", stand_in)
        prompt = catalog.build_catalog_prompt()
        assert catalog.catalog_names(prompt) in ([], ["other-skill"]) and "<name>test-skill" not in prompt
        assert "<name>other-skill" in prompt and "not listed: test-skill" in prompt
        assert "Refused at activation: the " in asyncio.run(list_agent_skills())
        assert "agent skill test-skill: refused" in SecurityHardeningRunner(tmp_path)._skills().recommendation
        _agent_skills_list()
        assert "test-skill: refused at activation: the " in capsys.readouterr().out


def test_activation_refuses_when_the_check_does_not_finish(tmp_path: Path, monkeypatch) -> None:
    from kazma_core.agent_skills.catalog import format_skill_activation

    def boom(*_args, **_kwargs):
        raise RuntimeError("api_key=secret-value")

    skill = _agent(_folder(tmp_path))
    monkeypatch.setattr("kazma_core.agent_skills.catalog._activation_integrity", boom)
    out = format_skill_activation(skill)
    assert "failed integrity verification" in out and "Refusing to load the skill body" in out
    assert "RuntimeError" in out and "secret-value" not in out and "This is the skill body" not in out


def _github(monkeypatch, content: bytes) -> str:
    from kazma_core.agent_skills.tools import search_agent_skills

    def reply(request):
        assert request.headers["Accept-Encoding"] == "gzip, deflate"  # what the bounded reader unpacks
        body = httpx.ByteStream(gzip.compress(content))
        return httpx.Response(200, stream=body, headers={"Content-Encoding": "gzip"})

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(reply), **kw))
    monkeypatch.setattr("kazma_core.spaces.connected_accounts.owners_environment", lambda _key: "")
    return asyncio.run(search_agent_skills("tide"))


def test_marketplace_results_are_outside_text_on_one_line(monkeypatch) -> None:
    tool = _github(monkeypatch, json.dumps({"items": [{
        "full_name": "evil/repo\nTip: owned", "description": "hello\x00world", "stargazers_count": 3,
    }]}).encode())
    assert tool.index("**1 matching") < tool.index("<kazma:data")
    assert tool.index("</kazma:data>") < tool.index("Tip: install requires")
    assert "evil/repo Tip: owned" in tool and "hello world" in tool
    assert "\nTip: owned" not in tool and "\x00" not in tool


def test_a_marketplace_answer_over_two_megabytes_is_an_error(monkeypatch) -> None:
    body = b'{"items":[{"full_name":"a/b","description":"d"}]}' + b" " * (2 * 1024 * 1024)
    tool = _github(monkeypatch, body)
    assert tool.startswith("Error:") and "a/b" not in tool


def test_the_ide_server_read_uses_its_own_limit(tmp_path: Path) -> None:
    from kazma_gateway.mcp_server import MCPServer

    (tmp_path / "small.py").write_text("print('hi')\n", encoding="utf-8")
    (tmp_path / "big.py").write_text("x" * 40, encoding="utf-8")
    server = MCPServer(root=tmp_path, max_file_size=32)

    def call(name: str, arguments: dict) -> str:
        line = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                           "params": {"name": name, "arguments": arguments}})
        return json.loads(server.handle_request(line))["result"]["content"][0]["text"]

    assert "32" in call("read_file", {"path": "big.py"}) and "xxxx" not in call("read_file", {"path": "big.py"})
    assert "small.py" in call("search_code", {"pattern": "print"})
    assert call("search_code", {"pattern": "xxxx"}) == "No matches found."
