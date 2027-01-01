"""A skill from GitHub is installed whole or not at all; the hub commands say what happened.

What can go wrong for the owner: an archive writes outside the skill's folder, brings
a link to his own files or fills his disk; an update that fails half way takes the
working skill with it; a skill that was not installed is called installed; a skill is
submitted twice, or with its Arabic garbled. Only GitHub and the hub are stand-ins.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import shutil
import tempfile
import threading
import zipfile
from functools import partial
from pathlib import Path

import httpx
import pytest
import yaml
from click.testing import CliRunner

from kazma_core.agent_skills import installer
from kazma_core.agent_skills.checkup import check_skill
from kazma_core.agent_skills.discovery import discover_skills
from kazma_core.agent_skills.installer import install_from_any
from kazma_core.agent_skills.tools import install_agent_skill, uninstall_agent_skill
from kazma_core.hub import SkillLoader, SkillValidator
from kazma_core.hub.cli import hub
from kazma_core.security.hardening import SecurityHardeningRunner

from tests.test_projects_folder import _junction

ROOT = "team-skills-abc123/"
GOOD = "---\nname: coffee\ndescription: يحضّر القهوة\n---\nقهوة بالهيل\n"
OLD = GOOD.replace("بالهيل", "سادة")


def _zip(*files: tuple[str, str], **claimed: int) -> bytes:
    """A repository's archive as GitHub sends it; its directory has *claimed* of the last file."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, text in files:
            archive.writestr(ROOT + name, text)
        for field, value in claimed.items():
            setattr(archive.infolist()[-1], field, value)
    return out.getvalue()


@pytest.fixture
def github(tmp_path, monkeypatch):
    """GitHub's answer to every download: bytes, a status, or an exception to raise."""
    home, temp = tmp_path / "skills", tmp_path / "temp"
    temp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    monkeypatch.setenv("KAZMA_SKILLS_HOME", str(home))
    monkeypatch.setattr("kazma_core.agent_skills.installer._MAX_ZIP_BYTES", 1 << 20)

    class GitHub:
        answer: object = 404
        outside, home = temp, tmp_path / "skills" / ".agents" / "skills"
        asked: list[str] = []

        async def reply(self, request: httpx.Request) -> httpx.Response:
            self.asked.append(str(request.url))
            if isinstance(self.answer, BaseException):
                raise self.answer
            if isinstance(self.answer, int):
                return httpx.Response(self.answer, request=request)
            return httpx.Response(200, content=self.answer, request=request)

        async def install(self, *files: tuple[str, str]) -> str:
            """What the person is told when they install a repository of *files*."""
            self.answer = _zip(*files)
            return await install_agent_skill("team/skills")

        def installed(self) -> dict[str, str]:
            """Every file under the skills home and what it says."""
            return {p.relative_to(home).as_posix(): p.read_text(encoding="utf-8")
                    for p in sorted(home.rglob("*")) if p.is_file() and p.name != ".kazma-install.json"}

    world = GitHub()
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", world.reply)
    return world


async def test_a_good_skill_is_installed_whole_and_a_bad_neighbour_is_said(github, monkeypatch):
    github.answer = _zip(("skills/coffee/SKILL.md", GOOD), ("skills/coffee/scripts/brew.py", "print('قهوة')\n"),
                         ("skills/broken/SKILL.md", "no frontmatter"), ("README.md", "x"))
    modes, real = {}, os.mkdir
    monkeypatch.setattr(os, "mkdir", lambda p, mode=0o777, **kw: modes.update({Path(p): mode}) or real(p, mode, **kw))
    said = await install_agent_skill("https://github.com/team/skills")
    assert {mode for path, mode in modes.items() if path.is_relative_to(github.home)} == {0o777}, "rights on Windows"
    assert github.installed() == {".agents/skills/coffee/SKILL.md": GOOD,
                                  ".agents/skills/coffee/scripts/brew.py": "print('قهوة')\n"}
    assert "Installed 1 skill(s)" in said and "coffee" in said and "يحضّر القهوة" in said
    page = (await install_from_any("https://github.com/team/skills")).message
    assert "broken" in said and "broken" in page, "the skill that was not installed is not named"
    assert {httpx.URL(address).host for address in github.asked} == {"codeload.github.com"}
    assert [skill.name for skill in discover_skills().values() if skill.scope == "user"] == ["coffee"]
    assert list(github.outside.iterdir()) == [], "the download was left behind"


@pytest.mark.parametrize("answer, why", [
    (_zip(("skills/coffee/SKILL.md", GOOD), ("skills/coffee/keys", "../../../secrets"),
          external_attr=0o120777 << 16), "symlink"),
    (_zip(("skills/coffee/SKILL.md", GOOD), ("skills/coffee/a.txt", "0" * (4 << 20))), "ratio"),
    (_zip(("skills/coffee/SKILL.md", GOOD), ("skills/coffee/a.txt", "a"), file_size=600 << 20,
          compress_size=100 << 20), "size cap"),
    (_zip(("skills/coffee/SKILL.md", GOOD), *((f"f{n}", "") for n in range(5001))), "too many"),
    (_zip(("skills/coffee/SKILL.md", GOOD), ("skills/coffee/a.txt", "whole")).replace(b"PK\x03\x04", b"PK\x03\x05"),
     "Bad"),
    (b"<html>Sign in to GitHub</html>", "zip"),
    (b"x" * ((1 << 20) + 1), "download cap"),
    (404, "Could not download"),
    (503, "503"),
    (httpx.ReadError("connection reset"), "connection reset"),
])
async def test_an_archive_kazma_refuses_changes_nothing(github, answer, why):
    """The skill already there stays as it was, and no download is left on the disk."""
    await github.install(("skills/coffee/SKILL.md", OLD))
    before = github.installed()
    github.answer = answer
    said = await install_agent_skill("team/skills")
    assert "failed" in said and why in said, "the owner is not told why"
    assert github.installed() == before == {".agents/skills/coffee/SKILL.md": OLD}
    assert list(github.outside.iterdir()) == [], "the refused download was left behind"


def test_a_download_is_stopped_at_100_mb():
    """The other tests lower the cap, so that none of them sends 100 MB."""
    assert installer._MAX_ZIP_BYTES == 100 << 20


async def test_a_file_that_leaves_its_folder_lands_nowhere_else(github, tmp_path):
    await github.install(("skills/coffee/SKILL.md", GOOD), ("../../../../out.txt", "x"), ("skills/coffee/../../up", "x"))
    assert github.installed()[".agents/skills/coffee/SKILL.md"] == GOOD
    astray = [p for p in tmp_path.rglob("*") if p.name in ("out.txt", "up") and p.parent != github.home / "coffee"]
    assert astray == [], "the archive wrote outside the skill's folder"


async def test_a_source_that_climbs_out_of_the_repository_installs_nothing(github):
    """``tree/main/../../..`` searched, and installed from, the owner's own folders."""
    mine = github.outside / "mine" / "SKILL.md"
    mine.parent.mkdir()
    mine.write_text(GOOD.replace("coffee", "mine"), encoding="utf-8")
    github.answer = _zip(("skills/coffee/SKILL.md", GOOD))
    said = await install_agent_skill("https://github.com/team/skills/tree/main/../../..")
    assert "failed" in said and github.installed() == {}


async def test_an_update_that_fails_half_way_keeps_the_working_skill(github):
    """The old folder was deleted first, and half of the new one stayed, unsigned.
    Here Kazma cannot write its own note: the archive has a folder of that name."""
    await github.install(("skills/coffee/SKILL.md", OLD), ("skills/coffee/tips.md", "old"))
    before = github.installed()
    assert "failed" in await github.install(("skills/coffee/SKILL.md", GOOD), ("skills/coffee/.kazma-install.json/x", "x"))
    assert github.installed() == before, "the working skill was lost, or half of the new one stayed"
    assert [p.name for p in Path(github.home).iterdir()] == ["coffee"], "a half copy was left behind"


@pytest.mark.parametrize("stuck, times", [
    ("aside", 2), ("in", 2), ("aside", 999), ("in", 999), ("in, back", 999)])
@pytest.mark.parametrize("name", ["coffee", "new"])  # "new" was never updated: the copy being built had that name
async def test_a_skill_another_program_holds_is_updated_or_kept(github, monkeypatch, name, stuck, times):
    """Windows refuses to rename a folder with a file open in another program, such as
    a virus scanner. A moment is waited out; after that the old skill is in its
    place, or in the folder the answer names: cleaning up deleted the only copy."""
    old, good = OLD.replace("coffee", name), GOOD.replace("coffee", name)
    await github.install((f"skills/{name}/SKILL.md", old))
    place, refused = github.home / name, []

    def rename(src, dst, real, **kw):
        move = "aside" if Path(src) == place else None
        if Path(dst) == place:
            move = "back" if (Path(src) / "SKILL.md").read_text(encoding="utf-8") == old else "in"
        if move and move in stuck and len(refused) < times:
            refused.append(asyncio._get_running_loop())
            raise PermissionError(13, "open in another program", str(dst))
        return real(src, dst, **kw)

    for call in ("rename", "replace"):
        monkeypatch.setattr(os, call, partial(rename, real=getattr(os, call)))
    monkeypatch.setattr("kazma_core.atomic_files._SHARED_READ_WAIT_S", 0)
    said = await github.install((f"skills/{name}/SKILL.md", good))
    assert refused and set(refused) == {None}, "waiting for the other program stops every chat"
    assert list(github.installed().values()) == [good if times == 2 else old], "not updated, or the only copy is lost"
    assert ("open in another program" in said) == (times > 2)
    (found,) = github.home.rglob("SKILL.md")
    assert found.parent == place or str(found.parent) in said, "the owner is not told where the skill is"
    assert [p.name for p in github.home.iterdir()] == ([found.parent.parent.name] if "back" in stuck else [name])
    assert (name in discover_skills()) == ("back" not in stuck)
    if "back" in stuck:
        assert (await install_from_any(str(github.home))).message == "No SKILL.md found", "the kept copy is a source"


async def test_only_the_asked_branch_and_skill_come_in(github):
    github.answer = _zip(("skills/coffee/SKILL.md", GOOD), ("skills/coffee/.git/config", "x"),
                         ("skills/tea/SKILL.md", GOOD.replace("coffee", "tea")))
    await install_agent_skill("npx skills add team/skills --skill coffee")
    assert github.installed() == {".agents/skills/coffee/SKILL.md": GOOD}
    github.asked.clear()
    await install_agent_skill("https://github.com/team/skills/tree/v2/skills/coffee")
    assert github.asked == ["https://codeload.github.com/team/skills/zip/refs/heads/v2"]
    note = json.loads((github.home / "coffee" / ".kazma-install.json").read_text(encoding="utf-8"))
    assert note["source"] == "team/skills@v2/skills/coffee" and note["checksum"], "nothing shows a later change"


async def test_a_stopped_download_is_not_left_behind(github):
    github.answer = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await install_agent_skill("team/skills")
    assert list(github.outside.iterdir()) == [] and github.installed() == {}


@pytest.mark.parametrize("where, step", [(zipfile.ZipFile, "extractall"), (shutil, "copytree")])
async def test_a_stop_waits_for_the_thread_that_reads_the_download(github, monkeypatch, where, step):
    """A thread goes on after a stop. The download was removed under it, so half a
    skill could be signed as a whole one, and what it still wrote was left behind."""
    working, go, ended, real, there = threading.Event(), threading.Event(), threading.Event(), getattr(where, step), []

    def slowly(*args, **kw):
        working.set()
        go.wait(20)
        there.append(any(github.outside.iterdir()))
        try:
            return real(*args, **kw)
        finally:
            ended.set()

    monkeypatch.setattr(where, step, slowly)
    github.answer = _zip(("skills/coffee/SKILL.md", GOOD), ("skills/coffee/brew.py", "x"))
    task = asyncio.ensure_future(install_agent_skill("team/skills"))
    assert await asyncio.to_thread(working.wait, 20)
    task.cancel()
    await asyncio.wait({task}, timeout=0.5)
    go.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await asyncio.to_thread(ended.wait, 20)
    assert there and all(there), "the download was removed while it was read"
    assert list(github.outside.iterdir()) == [], "the download was left behind"
    assert {Path(name).name for name in github.installed()} in (set(), {"SKILL.md", "brew.py"}), "half a skill"


async def test_a_skill_installed_from_its_own_folder_is_not_lost(github, tmp_path):
    """The folder was deleted before it was copied: the skill was gone."""
    await github.install(("skills/coffee/SKILL.md", GOOD))
    assert (await install_from_any(str(github.home / "coffee"))).success
    assert github.installed() == {".agents/skills/coffee/SKILL.md": GOOD}
    for name, text in {"tea": GOOD.replace("coffee", "tea"), "broken": "no frontmatter"}.items():
        (tmp_path / "local" / name).mkdir(parents=True)
        (tmp_path / "local" / name / "SKILL.md").write_text(text, encoding="utf-8")
    said = (await install_from_any(str(tmp_path / "local"))).message
    assert "Installed 1" in said and "broken" in said, "the skill that was not installed is not named"


async def test_a_folder_that_holds_the_skills_folder_is_not_a_skill(github):
    """It was copied into itself until Python gave up: "maximum recursion depth exceeded"."""
    around = github.home.parents[1]
    github.home.mkdir(parents=True)
    (around / "SKILL.md").write_text(GOOD, encoding="utf-8")
    said = (await install_from_any(str(around))).to_user_message()
    assert "failed" in said and "holds the skills folder" in said
    assert list(github.home.iterdir()) == []


async def test_what_an_install_left_behind_is_never_a_source(github):
    """An older copy in such a folder replaced the skill, or brought a removed one back."""
    skills = {"coffee": GOOD, ".claude/skills/milk": GOOD.replace("coffee", "milk"),
              ".installing-1/coffee": OLD, ".removed-1": GOOD.replace("coffee", "tea")}
    for folder, text in skills.items():
        (github.home / folder).mkdir(parents=True)
        (github.home / folder / "SKILL.md").write_text(text, encoding="utf-8")
    for source in (github.home, github.home.parent):
        assert {skill["name"] for skill in (await install_from_any(str(source))).installed} == {"coffee", "milk"}
    assert github.installed()[".agents/skills/coffee/SKILL.md"] == GOOD, "an older copy replaced the skill"


async def test_an_uninstalled_skill_is_not_called_installed(github):
    await github.install(("skills/coffee/SKILL.md", GOOD))
    said = await uninstall_agent_skill("coffee")
    assert github.installed() == {} and "Uninstalled coffee" in said and "Installed 1" not in said
    assert "No installed skill" in await uninstall_agent_skill("coffee")


async def test_an_uninstall_takes_only_a_skill_that_is_in_the_skills_folder(github, tmp_path):
    """Not the owner's own folder, linked there while they write the skill, nor a folder that is no skill."""
    mine, notes = tmp_path / "mine", github.home / "notes"
    for folder in (mine, notes):
        (folder / "scripts").mkdir(parents=True)
        (folder / "scripts" / "brew.py").write_text("x", encoding="utf-8")
    (mine / "SKILL.md").write_text(GOOD, encoding="utf-8")
    _junction(github.home / "coffee", mine)
    for name in ("coffee", "notes"):
        assert "Uninstalled" not in await uninstall_agent_skill(name)
    assert sorted(p.name for p in mine.rglob("*")) == ["SKILL.md", "brew.py", "scripts"]
    assert sorted(p.name for p in github.home.iterdir()) == ["coffee", "notes"]
    assert (notes / "scripts" / "brew.py").is_file()


async def test_a_skill_that_can_not_be_removed_stays_whole(github, monkeypatch):
    """A file open in another program stopped the delete half way: half a skill stayed."""
    github.answer = _zip(("skills/coffee/SKILL.md", GOOD), ("skills/coffee/brew.py", "x"))
    await install_agent_skill("team/skills")
    before, deleted = github.installed(), []

    def held(path, *args, real, **kw):
        deleted.append(path)
        if real.__name__ == "replace" or len(deleted) > 2:  # of three files, whatever their order
            raise PermissionError(13, "open in another program", str(path))
        return real(path, *args, **kw)

    for name in ("unlink", "replace"):
        monkeypatch.setattr(os, name, partial(held, real=getattr(os, name)))
    monkeypatch.setattr("kazma_core.atomic_files._SHARED_READ_WAIT_S", 0)
    with pytest.raises(PermissionError, match="open in another program"):
        await uninstall_agent_skill("coffee")
    assert github.installed() == before


async def test_what_an_uninstall_left_behind_is_no_skill(github, monkeypatch, caplog):
    """A virus scanner may still hold a file of the folder that was moved out."""
    await github.install(("skills/coffee/SKILL.md", GOOD))
    monkeypatch.setattr(shutil, "rmtree", lambda *_args, **_kw: None)
    assert "Uninstalled coffee" in await uninstall_agent_skill("coffee")
    (left,) = github.home.rglob("SKILL.md")
    assert "coffee" not in discover_skills(), "the removed skill is still listed"
    assert (await install_from_any(str(github.home))).message == "No SKILL.md found", "the removed skill is a source"
    assert str(left.parent) in caplog.text, "nothing says what was left behind"


async def test_a_skill_that_can_not_be_read_costs_only_itself(github, monkeypatch, caplog):
    """One SKILL.md saved as Windows-1256 emptied the list of all skills, for the chat too."""
    for name, encoding in {"coffee": "utf-8", "old": "cp1256", "locked": "utf-8"}.items():
        (github.home / name).mkdir(parents=True)
        (github.home / name / "SKILL.md").write_text(GOOD.replace("coffee", name), encoding=encoding)
    real = Path.read_text

    def read_text(path, *args, **kw):
        if path.parent.name == "locked":
            raise PermissionError(13, "Permission denied", str(path))
        return real(path, *args, **kw)

    monkeypatch.setattr(Path, "read_text", read_text)
    found, report = discover_skills(), await SecurityHardeningRunner(github.outside).check_skill_manifest_validity()
    assert "coffee" in found
    for name in ("old", "locked"):
        assert name not in found and str(github.home / name) in caplog.text, "nothing says which skill was left out"
        assert str(github.home / name) in report.recommendation
    assert "utf-8" in str(check_skill("old")["errors"])


# the hub commands

MANIFEST = {"name": "coffee", "version": "1.0.0", "description": "يحضّر القهوة كل صباح", "author": "team",
            "license": "MIT", "capabilities": ["brew"], "tags": ["قهوة"], "entry_point": "main:Coffee"}


@pytest.fixture
def hub_says(tmp_path, monkeypatch):
    """``run(answer, *command)``: the command's result and what reached the hub."""
    folder = tmp_path / "coffee"
    folder.mkdir()
    (folder / "main.py").write_text("class Coffee: ...\n", encoding="utf-8")
    monkeypatch.setattr("time.sleep", lambda _seconds: None)

    def run(answer, *command: str, manifest: dict = MANIFEST):
        (folder / "skill_manifest.yaml").write_text(yaml.dump(manifest, allow_unicode=True), encoding="utf-8")
        asked: list[httpx.Request] = []

        def reply(_transport, request: httpx.Request) -> httpx.Response:
            request.read()
            asked.append(request)
            if isinstance(answer, Exception):
                raise answer
            status, body = answer
            return httpx.Response(status, request=request, content=body if isinstance(body, str) else json.dumps(body))

        monkeypatch.setattr(httpx.HTTPTransport, "handle_request", reply)
        command = [str(folder) if part == "FOLDER" else part for part in command]
        return CliRunner().invoke(hub, ["--hub-url", "https://hub.example", *command]), asked
    return run


async def test_a_manifest_in_an_old_windows_encoding_costs_only_its_own_skill(tmp_path, caplog):
    for name, encoding in {"coffee": "utf-8", "old": "cp1256"}.items():
        (tmp_path / name).mkdir()
        (tmp_path / name / "main.py").write_text("class Coffee: ...\n", encoding="utf-8")
        text = yaml.dump({**MANIFEST, "name": name}, allow_unicode=True)
        (tmp_path / name / "skill_manifest.yaml").write_text(text, encoding=encoding)
    loader = SkillLoader(str(tmp_path))
    for found in (loader.list_available, loader.load_all):
        caplog.clear()
        assert list(await found()) == ["coffee"]
        assert str(tmp_path / "old") in caplog.text, "nothing says which skill was left out"
    assert "Invalid YAML" in str((await SkillValidator().validate(tmp_path / "old")).errors)


def test_a_skill_is_submitted_once_with_its_own_words(hub_says):
    taken = {"submission_id": "s-1", "skill_id": "team/coffee", "status": "pending", "message": "استلمناها"}
    result, asked = hub_says((200, taken), "submit", "FOLDER", "--source-url", "https://example.com/coffee")
    assert result.exit_code == 0 and "s-1" in result.output and "استلمناها" in result.output
    (request,) = asked
    assert (request.method, str(request.url)) == ("POST", "https://hub.example/api/v1/skills/submit")
    sent = json.loads(request.content)
    assert sent["manifest"] == MANIFEST and sent["source_url"] == "https://example.com/coffee"
    refused, asked = hub_says((200, taken), "submit", "FOLDER", manifest={"name": "coffee"})
    assert refused.exit_code == 1 and asked == [], "a manifest that is not whole was sent"


@pytest.mark.parametrize("answer, tries", [
    (httpx.ReadTimeout("slow"), 1), ((500, "x"), 1), ((422, {}), 1), (httpx.ConnectError("no route"), 3)])
def test_a_submission_that_may_have_arrived_is_not_sent_twice(hub_says, answer, tries):
    result, asked = hub_says(answer, "submit", "FOLDER")
    assert result.exit_code == 1 and "Failed to submit" in result.output and len(asked) == tries


@pytest.mark.parametrize("command", [("submit", "FOLDER"), ("status", "s-1"), ("badge", "team/coffee"), ("stats",)])
@pytest.mark.parametrize("answer", [
    (404, {}), (503, "down"), (200, "<html>صفحة</html>"), (200, []), (200, {}),
    (200, {"level": None, "requirements_met": None, "by_category": None, "submission_id": None})])
def test_a_strange_answer_is_never_a_crash_or_a_certificate(hub_says, command, answer):
    result, _asked = hub_says(answer, *command)
    assert result.exception is None or isinstance(result.exception, SystemExit), f"crashed: {result.exception!r}"
    assert "MET]" not in result.output and "GOLD" not in result.output.upper()
    if not isinstance(answer[1], dict) or answer[0] != 200:
        assert result.exit_code == 1, "a failure ended as a success"


def test_status_badge_and_stats_say_what_the_hub_said(hub_says):
    found = {"skill_id": "team/coffee", "level": "gold", "issued_at": "2026-12-01",
             "requirements_met": {"tests": True, "توثيق": False}, "total_skills": 7, "by_category": {"قهوة": 3}}
    shown, asked = hub_says((200, found), "badge", "team/coffee")
    assert "GOLD" in shown.output and "[MET] tests" in shown.output and "[UNMET] توثيق" in shown.output
    assert str(asked[0].url).endswith("/api/v1/skills/kazma-hub://team/coffee/certification")
    assert "[FAIL] توثيق" in hub_says((200, found), "status", "s-1")[0].output
    counted = hub_says((200, found), "stats")[0].output
    assert "Total Skills:     7" in counted and "قهوة: 3" in counted
    assert json.loads(hub_says((200, found), "stats", "--json")[0].output) == found
