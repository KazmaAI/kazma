"""Every night Kazma removes the old backups from the owner's encrypted cloud copy.

The bucket may hold the only copy that survives this machine, and a removed backup never comes back.
Removing the wrong ones loses the chats, the memory and the vault. Removing none lets the bucket grow
until the copies stop.

The rule that picks what goes has its own test (``test_encrypted_cloud_copy.py``). Here the removal
itself runs (``encrypted_cloud.apply_retention``, ``restic_repo.forget_ids``) with the real restic on
a folder, and the repository is asked afterwards which backups are still there. Where restic must
answer something it does not answer here, a stand-in takes its place at ``subprocess.run``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from kazma_core.backup import encrypted_cloud as ec
from kazma_core.backup import restic_repo as rr
from kazma_core.backup import restore
from kazma_core.config_store import get_config_store

_PW = "test-passphrase-not-a-real-secret"
_KEEP = "backups.offsite.keep"
_SIZE = 200_000

needs_restic = pytest.mark.skipif(not rr.restic_available(), reason="restic is not installed")


@pytest.fixture
def keep():
    """Set the count of cloud copies to keep (Settings, Backup)."""
    store = get_config_store()
    store.delete(_KEEP)
    yield lambda value: store.set(_KEEP, value, category="backups")
    store.delete(_KEEP)


@pytest.fixture(scope="module")
def nightly_backups(tmp_path_factory) -> tuple[Path, dict[str, str]]:
    """A repository after nine nights, and each backup's name by its short id.

    ``day1``-``day9`` are this computer's universal backups, complete until day 3 (a database failed
    since), copied in a mixed order. The others are older than all of them: a Postgres dump, two
    universal backups of the owner's old computer and one the owner made by hand."""
    folder = tmp_path_factory.mktemp("cloud")
    repo, payload = folder / "kazma-restic", folder / "dump.bin"
    assert rr.init_repo(str(repo), _PW).ok
    nights = [(f"day{n}", f"2026-12-{n:02d}", "this-pc", ["kazma", "universal", ec.COMPLETE if n <= 3 else ec.INCOMPLETE])
              for n in (5, 1, 9, 3, 7, 2, 8, 4, 6)]
    nights += [("pg", "2026-11-05", "this-pc", ["kazma", "pg"]),
               ("old1", "2026-11-01", "old-pc", ["kazma", "universal", ec.COMPLETE]),
               ("old2", "2026-11-02", "old-pc", ["kazma", "universal", ec.INCOMPLETE]),
               ("by-hand", "2026-11-03", "this-pc", ["before-the-move"])]
    names = {}
    for number, (name, day, host, tags) in enumerate(nights):
        payload.write_bytes(random.Random(number).randbytes(_SIZE))
        args = ["backup", "--json", "--host", host, "--time", f"{day} 03:00:00"]
        made = rr._run([*args, *(part for tag in tags for part in ("--tag", tag)), str(payload)],
                       str(repo), _PW, action="backup")
        assert made.ok, made.error
        names[json.loads(made.stdout.splitlines()[-1])["snapshot_id"][:8]] = name
    return repo, names


@pytest.fixture
def cloud(nightly_backups, tmp_path):
    """This test's own copy of the repository, and what is in it now."""
    source, names = nightly_backups
    repo = tmp_path / "kazma-restic"
    shutil.copytree(source, repo)

    def held() -> set[str]:
        listed = rr.snapshots(str(repo), _PW)
        assert listed.ok, listed.error
        return {names.get(snap["short_id"], "new") for snap in json.loads(listed.stdout)}

    return str(repo), held


_OTHERS = {"pg", "old1", "old2", "by-hand"}
_ALL = {f"day{n}" for n in range(1, 10)} | _OTHERS


@needs_restic
def test_only_this_kinds_old_backups_go_and_the_rest_still_restores(cloud, keep, tmp_path):
    """Four are kept: the newest four and the newest complete one. A dump, another computer's
    backups and one made by hand are neither counted with them nor removed, however old."""
    repo, held = cloud
    keep(4)

    def size() -> int:
        return sum(f.stat().st_size for f in (Path(repo) / "data").rglob("*") if f.is_file())

    before = size()
    done = ec.apply_retention(repo, _PW)
    assert done.ok and not done.skipped, done.error
    assert held() == {"day9", "day8", "day7", "day6", "day3"} | _OTHERS
    assert before - size() >= 4 * _SIZE, "the removed backups still take their room in the bucket"
    assert rr.check(repo, _PW, read_data=True).ok, "the backups that stay can no longer be read"
    assert ec.apply_retention(repo, _PW) is None, "nothing is left to remove"


@needs_restic
@pytest.mark.parametrize(("count", "gone"), [
    (1, "1245678"),                                 # the newest, and day 3: the newest complete one
    (0, ""), (-3, ""),                              # zero keeps every copy
    ("many", "12"), ("", "12"), (True, "12"),       # not a count: the default seven
])
def test_no_count_removes_the_newest_or_the_newest_complete_backup(cloud, keep, count, gone):
    repo, held = cloud
    keep(count)
    ec.apply_retention(repo, _PW)
    assert held() == _ALL - {f"day{n}" for n in gone}


@needs_restic
def test_a_repository_that_cannot_be_opened_loses_nothing_and_says_why(cloud, keep):
    repo, held = cloud
    keep(1)
    failed = ec.apply_retention(repo, "another-passphrase-entirely")
    assert failed and not failed.ok and "wrong password" in failed.error.lower()
    assert held() == _ALL


@needs_restic
def test_a_removal_that_fails_is_told_and_the_next_night_does_it(cloud, keep, monkeypatch, caplog):
    """Another computer is copying into the bucket, so restic refuses to remove. Kazma says it in the
    log, does not call that night's maintenance good, and removes the old ones the night after."""
    from kazma_core.memory import worker_bootstrap

    repo, held = cloud
    keep(4)
    monkeypatch.setenv("KAZMA_RESTIC_PASSWORD", _PW)
    monkeypatch.setattr(rr, "_RETRY_LOCK", "1s")
    monkeypatch.setattr(rr, "repo_paths", lambda: {"cloud": repo})
    caplog.set_level(logging.INFO, logger=worker_bootstrap.logger.name)
    copying = subprocess.Popen(["restic", "backup", "--stdin", "--host", "old-pc"], stdin=subprocess.PIPE,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=rr.child_env(repo, _PW))
    try:
        deadline = time.monotonic() + 60
        while not any((Path(repo) / "locks").iterdir()):
            assert copying.poll() is None and time.monotonic() < deadline, "the other copy did not start"
            time.sleep(0.05)
        asyncio.run(worker_bootstrap._handle_restic_maintenance({}))
        told = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
        assert any("forget cloud" in line and "lock" in line for line in told), told
        assert "maintenance ok" not in caplog.text and "check FAILED" not in caplog.text, "busy is not damaged"
        assert held() == _ALL
    finally:
        copying.communicate(b"done", timeout=60)
    asyncio.run(worker_bootstrap._handle_restic_maintenance({}))
    assert "maintenance ok: cloud" in caplog.text
    assert held() == _ALL - {"day1", "day2", "day4", "day5"} | {"new"}, "the other computer's copy stays too"


# What restic does not answer here, or not on every computer: a stand-in where Kazma starts it.


class _Restic:
    """Answers the listing with *listing* and keeps every other command it was given."""

    def __init__(self, monkeypatch, listing: str) -> None:
        self.listing, self.commands, self.fail_from = listing, [], None
        monkeypatch.setattr(rr, "restic_available", lambda: True)
        monkeypatch.setattr(rr.subprocess, "run", self)

    def __call__(self, command, **_kw):
        args = command[command.index("--retry-lock") + 2:]
        if args[0] == "snapshots":
            return subprocess.CompletedProcess(command, 0, self.listing, "")
        self.commands.append(args)
        failed = self.fail_from is not None and len(self.commands) >= self.fail_from
        return subprocess.CompletedProcess(command, int(failed), "", "Fatal: the bucket is gone" if failed else "")

    def forgotten(self) -> list[str]:
        assert all(args[0] == "forget" for args in self.commands)
        return [part for args in self.commands for part in args[1:] if not part.startswith("--")]


def _listed(*snapshots: tuple[str, str]) -> str:
    return json.dumps([{"id": name, "time": when, "hostname": "pc", "tags": ["kazma", "pg"], "short_id": name[:8],
                        "paths": ["/data/backups/universal/1765000000"]} for name, when in snapshots])


@pytest.mark.parametrize("answer", ["[{\"id\": \"cut o", "restic: a new version is out", "{\"error\": \"busy\"}"])
def test_a_list_that_cannot_be_read_removes_nothing_and_is_a_failure(tmp_path, keep, monkeypatch, answer):
    keep(1)
    restic = _Restic(monkeypatch, answer)
    result = ec.apply_retention(str(tmp_path), _PW)
    assert restic.commands == []
    assert result is not None and not result.ok and "could not be read" in result.error


#: The night the clocks go back: ``later`` was made 20 minutes after ``earlier`` and its clock shows less.
_CLOCKS_BACK = (("earlier", "2026-10-25T02:50:00.5+02:00"), ("later", "2026-10-25T02:10:00.5+01:00"))


def test_the_newest_backup_is_kept_when_the_clocks_go_back(tmp_path, keep, monkeypatch):
    keep(1)
    restic = _Restic(monkeypatch, _listed(*_CLOCKS_BACK, ("no-time", "soon"), ("no-zone", "0001-01-01")))
    assert ec.apply_retention(str(tmp_path), _PW).ok
    assert restic.forgotten() == ["earlier"], "a backup whose moment is not known is kept"


def test_a_restore_takes_the_newer_copy_of_the_night_the_clocks_went_back(monkeypatch):
    for order in (1, -1):
        _Restic(monkeypatch, _listed(*_CLOCKS_BACK[::order]))
        assert [point.snapshot_id for point in restore.list_restore_points("repo", _PW)] == ["later"]


def test_more_old_backups_than_one_command_can_name_all_go(tmp_path, keep, monkeypatch):
    """The database's log is copied every 15 minutes. After a week without a good night there are 700,
    and Windows refuses a command longer than 32,767 characters: the bucket was never cleaned again."""
    keep(7)
    ids = [f"{n:064x}" for n in range(700)]
    restic = _Restic(monkeypatch, _listed(*((sid, f"2026-12-{1 + n // 96:02d}T{n % 96 // 4:02d}:{n % 4 * 15:02d}:00Z")
                                            for n, sid in enumerate(ids))))
    assert ec.apply_retention(str(tmp_path), _PW).ok
    assert sorted(restic.forgotten()) == ids[:-7]
    assert max(len(" ".join(args)) for args in restic.commands) < 30_000
    assert ["--prune" in args for args in restic.commands][-1], "their room in the bucket is never freed"

    restic.commands, restic.fail_from = [], 2
    failed = ec.apply_retention(str(tmp_path), _PW)
    assert not failed.ok and "the bucket is gone" in failed.error
    assert len(restic.commands) == 2, "it went on after a refusal"
