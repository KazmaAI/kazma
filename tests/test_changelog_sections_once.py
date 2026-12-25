"""Each CHANGELOG section appears once.

2026-11-26: a merge that took both sides of CHANGELOG.md kept a section
twice. The branch had merged main, so the Spaces "whose each database
statement is, counted" entry stood on both sides of the conflict, and the
union kept both copies. A reader sees the same news twice, and the website's
release notes would too.
"""

from __future__ import annotations

import collections
import re
from pathlib import Path

import pytest

from scripts import refresh_repository as refresh

CHANGELOG = Path(__file__).resolve().parents[1] / "CHANGELOG.md"


def _repeated_headings(text: str) -> list[str]:
    heads = re.findall(r"^## [^\n]*$", text.replace("\r\n", "\n"), re.M)
    return sorted(h for h, n in collections.Counter(heads).items() if n > 1)


def test_no_changelog_section_appears_twice():
    assert _repeated_headings(CHANGELOG.read_text(encoding="utf-8")) == []


def test_control_a_section_kept_twice_is_found():
    twice = (
        "# CHANGELOG\n\n## Spaces: counted (2026-11-26)\n\n- a\n\n"
        "## Adding a provider (2026-11-25)\n\n- b\n\n## Spaces: counted (2026-11-26)\n\n- a\n"
    )
    assert _repeated_headings(twice) == ["## Spaces: counted (2026-11-26)"]
    assert _repeated_headings(twice.replace("\n", "\r\n")) == ["## Spaces: counted (2026-11-26)"]


BODY = "# CHANGELOG\n\n**December 2026**\n\n## First (2026-12-10)\n\nOld details\n\n"
NAME = "changelog.d/entry.md"
ENTRY = "## Next (2026-12-11)\n\n**Developer** · One sentence.\n\nMore details.\n"


def test_pending_entries_and_history_have_unique_headings():
    """What is here, not what HEAD has: reading HEAD, a bad entry that was staged
    passed this test, and failed it in CI once it was committed."""
    result = refresh.compile_entries(CHANGELOG.read_text(encoding="utf-8"), refresh.fragments_here())
    assert _repeated_headings(result) == []


@pytest.mark.parametrize(("bad", "at"), [
    ("", 1), ("\n\n# Next\n", 3), (ENTRY.replace("## Next", "## v2 -"), 0), (ENTRY.replace("12-11", "02-30"), 1),
    (ENTRY.replace("**Developer** · ", ""), 3), (ENTRY.replace("Developer", "Unknown"), 3),
    (ENTRY.replace("More details.\n", ""), 4), (ENTRY + "\n## Second\n", 7), (ENTRY + "\n**January 2027**\n", 7),
])
def test_a_refusal_names_the_line_and_the_shape(bad, at):
    if not at:  # control: any words make a heading
        assert refresh.parse_entry(NAME, bad)[1] == "## v2 - (2026-12-11)"
        return
    with pytest.raises(ValueError) as said:
        refresh.parse_entry(NAME, bad)
    assert str(said.value).startswith(f"{NAME}:{at}: expected ")
    assert "**Area** · One sentence." in str(said.value) and "Developer" in str(said.value)


@pytest.mark.parametrize("state", ["committed", "staged", "edited"])
@pytest.mark.parametrize("bad", [None, "wrong\n", ENTRY.replace("Next (2026-12-11)", "First (2026-12-10)")])
def test_every_check_gives_one_verdict_whether_an_entry_is_committed_staged_or_edited(history, tmp_path, monkeypatch, state, bad):
    """The handoff, the pull request's check, this file's own and the commit
    hook read the same words from different places."""
    import importlib
    import importlib.util

    spec = importlib.util.spec_from_file_location("prepush_changelog", Path(__file__).parents[1] / "scripts/prepush.py")
    prepush = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(prepush)
    monkeypatch.setattr(prepush, "REPO", tmp_path)
    monkeypatch.setattr(importlib.import_module("refresh_repository"), "ROOT", tmp_path)
    base = history(BODY, None)
    refresh.git("update-ref", "refs/remotes/origin/main", base)
    if state == "edited":
        history(BODY, ENTRY)
    text = bad or ENTRY.replace("More", "Other")
    if state == "committed":
        history(BODY, text)
    else:
        (tmp_path / NAME).write_text(text, encoding="utf-8")
        if state == "staged":
            refresh.git("add", "-A")

    def verdict(check):
        try:
            check()
        except ValueError:
            return "refused"
        return "accepted"

    here = verdict(lambda: refresh.compile_entries((tmp_path / "CHANGELOG.md").read_text(encoding="utf-8"), refresh.fragments_here()))
    handoff = verdict(lambda: prepush.check_changelog(prepush.candidate("origin/main")))
    refresh.git("add", "-A")
    hook = refresh.main(["--check-staged"])
    pushed = refresh.main(["--check-pr", base, history(BODY, text) if state != "committed" else "HEAD"])
    expected = "refused" if bad else "accepted"
    assert (here, handoff, hook, pushed) == (expected, expected, int(bool(bad)), int(bool(bad)))


def test_the_commit_hook_refuses_a_change_to_an_entry_main_has_and_lets_a_merge_bring_mains(history, tmp_path, capsys):
    base = history(BODY, ENTRY)
    refresh.git("update-ref", "refs/remotes/origin/main", base)
    other = tmp_path / "changelog.d/other.md"
    other.write_text(ENTRY.replace("Next", "Another"), encoding="utf-8")
    refresh.git("add", "-A")
    assert refresh.main(["--check-staged"]) == 0  # an entry of its own
    (tmp_path / NAME).write_text(ENTRY.replace("More", "Other"), encoding="utf-8")
    refresh.git("add", "-A")
    assert refresh.main(["--check-staged"]) == 1
    assert NAME in capsys.readouterr().err
    # main moves on: it changes that entry itself, and this branch merges it.
    theirs = history(BODY, ENTRY.replace("More", "Other"))
    refresh.git("update-ref", "refs/remotes/origin/main", theirs)
    refresh.git("reset", "-q", "--soft", base)
    assert refresh.main(["--check-staged"]) == 1  # control: the same tree with no merge under way
    (tmp_path / ".git/MERGE_HEAD").write_text(theirs + "\n", encoding="utf-8")
    assert refresh.main(["--check-staged"]) == 0


def test_the_commit_hook_is_the_one_validator():
    import yaml

    config = yaml.safe_load((CHANGELOG.parent / ".pre-commit-config.yaml").read_text(encoding="utf-8"))
    hook, = (h for repo in config["repos"] for h in repo["hooks"] if h["id"] == "changelog-entry")
    assert hook["entry"] == "python scripts/refresh_repository.py --check-staged" and "stages" not in hook
    assert re.search(hook["files"], NAME) and re.search(hook["files"], "changelog.d/Bad Name.txt")
    assert not re.search(hook["files"], "docs/changelog.d.md")


def test_compiler_preserves_release_and_sorts_across_months():
    body = BODY.replace("**December", "## v1.2.3 (2026-12-12)\n\n- Release\n\n**December")
    fragments = {
        NAME: ENTRY,
        "changelog.d/earlier.md": ENTRY.replace("12-11", "12-01"),
        "changelog.d/another.md": ENTRY.replace("Next", "Another"),
        "changelog.d/new.md": ENTRY.replace("2026-12-11", "2027-01-01"),
    }
    actual = refresh.compile_entries(body, fragments)
    assert actual.startswith(body.split("**December")[0] + "**January 2027**\n\n")
    assert actual.count("**December 2026**") == 1
    assert [line for line in actual.splitlines() if line.startswith("## ")] == [
        "## v1.2.3 (2026-12-12)", "## Next (2027-01-01)", "## Another (2026-12-11)",
        "## Next (2026-12-11)", "## First (2026-12-10)", "## Next (2026-12-01)",
    ]
    assert refresh.compile_entries(actual, {}) == actual


@pytest.mark.parametrize("bad", [
    ENTRY.replace("12-11", "02-30"), ENTRY.replace("Developer", "Unknown"),
    ENTRY.replace("More details.", ""), ENTRY.replace("One sentence.", ""),
    ENTRY + "\n## Second\n", ENTRY + "\n**January 2027**\n",
    ENTRY.replace("Next (2026-12-11)", "First (2026-12-10)"),
])
def test_invalid_entries_are_rejected(bad):
    with pytest.raises(ValueError):
        refresh.compile_entries(BODY, {NAME: bad})


def test_repeated_pending_heading_is_rejected():
    with pytest.raises(ValueError, match="repeated"):
        refresh.compile_entries(BODY, {NAME: ENTRY, "changelog.d/other.md": ENTRY})


@pytest.fixture
def history(tmp_path, monkeypatch):
    monkeypatch.setattr(refresh, "ROOT", tmp_path)
    for name, value in (("ROOT", tmp_path), ("CHANGELOG", tmp_path / "CHANGELOG.md"),
                        ("PYPROJECT", tmp_path / "pyproject.toml"), ("KAZMA_YAML", tmp_path / "kazma.yaml")):
        monkeypatch.setattr(refresh.release, name, value)
    refresh.git("init", "-q")
    (tmp_path / "pyproject.toml").write_text('[project]\nversion = "1.0.0"\n', encoding="utf-8")
    (tmp_path / "kazma.yaml").write_text("agent:\n  version: 1.0.0\n", encoding="utf-8")
    (tmp_path / NAME).parent.mkdir()

    def commit(body, entry):
        (tmp_path / "CHANGELOG.md").write_text(body, encoding="utf-8")
        if entry is None:
            (tmp_path / NAME).unlink(missing_ok=True)
        else:
            (tmp_path / NAME).write_text(entry, encoding="utf-8")
        refresh.git("add", "-A")
        refresh.git("-c", "user.name=Test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false",
                    "commit", "-qm", "fixture")
        return refresh.git("rev-parse", "HEAD").strip()

    return commit


def test_gate_compares_git_trees_and_requires_matching_deletions(history, capsys):
    start = history(BODY, None)
    base = history(BODY, ENTRY)
    assert refresh.main(["--check-pr", start, base]) == 0
    compiled = refresh.compile_entries(BODY, {NAME: ENTRY})
    for body, entry in ((BODY + "edit", ENTRY), (compiled, ENTRY), (BODY, None), (compiled + "edit", None)):
        assert refresh.main(["--check-pr", base, history(body, entry)]) == 1
        assert "changelog.d/<short-slug>.md" in capsys.readouterr().err
    assert refresh.main(["--check-pr", base, history(compiled, None)]) == 0


def test_gate_recognizes_actual_release_but_no_extra_edit(history):
    base = history(BODY, None)
    assert refresh.release.main(["--write", "--confirm", "CONFIRM"]) == 0
    body = refresh.release.CHANGELOG.read_text(encoding="utf-8")
    assert refresh.main(["--check-pr", base, history(body, None)]) == 0
    assert refresh.main(["--check-pr", base, history(body + "extra", None)]) == 1


def test_failed_collection_leaves_pending_entries_and_history(history, monkeypatch, tmp_path):
    history(BODY, ENTRY)
    seen = []
    monkeypatch.setattr(refresh.metrics, "main", lambda args: seen.append(args) or 1)
    assert refresh.main(["--keep-durations"]) == 1
    assert seen == [["--write", "--require-collected"]]
    assert (tmp_path / NAME).read_text(encoding="utf-8") == ENTRY
    assert (tmp_path / "CHANGELOG.md").read_text(encoding="utf-8") == BODY
