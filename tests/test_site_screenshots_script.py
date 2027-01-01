"""Exercise the website runner with tiny captures in a disposable checkout."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from PIL import Image

from scripts import site_screenshots as shots

MAIN = "tests/site/test_site_screenshots.py"
SPACES = "tests/site/test_site_screenshots_spaces.py"
VIEWS = {
    MAIN: ("chat-approval", "chat-answer", "ide", "connectors", "memory",
           "nav-account-menu", "nav-chat-details", "nav-account-menu-phone", "nav-chat-details-phone"),
    SPACES: ("spaces", "spaces-people", "spaces-shared"),
}


@pytest.fixture
def captures(tmp_path, monkeypatch):
    out = tmp_path / "public" / "screenshots"
    out.mkdir(parents=True)
    monkeypatch.setattr(shots, "SIZE", (8, 6))
    monkeypatch.setattr(shots, "PHONE_SIZE", (4, 8))
    calls = []
    sizes = {}

    def capture(cmd, *, env, **kwargs):
        assert env["KAZMA_TEST_EGRESS_GUARD"] == "1"
        lang, theme = env["SHOT_LANG"], env["SHOT_THEME"]
        for file in (a for a in cmd if a.endswith(".py")):
            calls.append((file, lang, theme))
            for view in VIEWS[file]:
                size = shots.PHONE_SIZE if view.endswith("-phone") else shots.SIZE
                suffix = "-light" if theme == "light" else ""
                image = Image.new("RGB", sizes.get(view, size))
                image.save(Path(env["KAZMA_SITE_SHOTS_DIR"]) / f"{view}-{lang}{suffix}.png")
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(shots.subprocess, "run", capture)
    return out, calls, sizes


@pytest.mark.parametrize("only", [None, "main", "spaces"])
def test_every_selected_view_in_each_language_and_theme(tmp_path, captures, only):
    out, calls, _ = captures
    assert shots.main(["--site", str(tmp_path)] + (["--only", only] if only else [])) == 0
    files = [MAIN, SPACES] if not only else [MAIN if only == "main" else SPACES]
    assert sorted(calls) == sorted((f, lang, theme) for f in files
                                   for lang in ("en", "ar") for theme in ("dark", "light"))
    assert {p.name for p in out.iterdir()} == {
        f"{v}-{suffix}.webp" for f in files for v in VIEWS[f]
        for suffix in ("en", "ar", "en-light", "ar-light")
    }


def test_bad_last_image_leaves_site_intact(tmp_path, captures):
    out, _, sizes = captures
    original = out / "chat-answer-en.webp"
    original.write_bytes(b"original")
    sizes["spaces-shared"] = (1, 1)
    with pytest.raises(ValueError, match="spaces-shared"):
        shots.main(["--site", str(tmp_path), "--langs", "en", "--themes", "dark"])
    assert list(out.iterdir()) == [original]
    assert original.read_bytes() == b"original"


def test_failed_spaces_run_leaves_site_intact(tmp_path, captures, monkeypatch):
    out, _, _ = captures
    original = out / "chat-answer-en.webp"
    original.write_bytes(b"original")
    capture = shots.subprocess.run

    def fail_last(cmd, *, env, **kwargs):
        if SPACES in cmd and env["SHOT_LANG"] == "ar" and env["SHOT_THEME"] == "light":
            return subprocess.CompletedProcess(cmd, 3)
        return capture(cmd, env=env, **kwargs)

    monkeypatch.setattr(shots.subprocess, "run", fail_last)
    assert shots.main(["--site", str(tmp_path)]) == 3
    assert list(out.iterdir()) == [original]
    assert original.read_bytes() == b"original"
