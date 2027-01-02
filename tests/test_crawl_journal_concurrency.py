"""Writers of one crawl job in one process take turns (2026-10-31).

Every live deep research failed right after its searches with "Durable crawl
journal is busy": the pipeline fetches four pages at once and each records its
start, its receipt and its end on the job's row; the row's compare-and-set
retried 8 times with no wait, and the writers starved each other (on Postgres
16% of writes gave up with 4 writers, 35% with 8; on SQLite 7% and 22%). A
job's writers in one process now hold its lock; the compare-and-set is left
for other processes, with a random pause between attempts.
"""
from __future__ import annotations

import os
import threading

import pytest

from kazma_core import config_store
from kazma_core.config_store import ConfigRevisionConflict
from kazma_core.web_acquire import crawl_jobs
from kazma_core.web_acquire.result import AcquisitionError

POLICY = dict(mode="local_only", robots=True, max_pages=10, scope="tree", delay_ms=0)


@pytest.fixture
def journal(tmp_path, monkeypatch):
    store = config_store.ConfigStore(str(tmp_path / "journal.db"))
    monkeypatch.setattr(config_store, "get_config_store", lambda: store)
    yield store
    store.close()


def _counting_conflicts(store, monkeypatch) -> list[int]:
    conflicts = [0]
    real = store.batch_set

    def batch_set(items, *, expected=None):
        try:
            return real(items, expected=expected)
        except ConfigRevisionConflict:
            conflicts[0] += 1
            raise

    monkeypatch.setattr(store, "batch_set", batch_set)
    return conflicts


def _storm(job, writers: int, each: int) -> list[str]:
    failures: list[str] = []

    def write(n: int) -> None:
        for i in range(each):
            try:
                job.update(lambda row, n=n, i=i: row["progress"].update(**{f"w{n}": i}))
            except AcquisitionError as exc:
                failures.append(str(exc))

    threads = [threading.Thread(target=write, args=(n,)) for n in range(writers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return failures


def test_only_a_recovery_that_changes_a_job_writes(journal, monkeypatch):
    crawl_jobs.recover()
    conn = journal._get_conn()
    before = conn.total_changes
    crawl_jobs.recover()
    assert conn.total_changes == before
    crawl_jobs.start("docs", "https://docs.example.test/", POLICY, job_id="quiet")
    before = conn.total_changes
    monkeypatch.setattr(crawl_jobs, "_owner_gone", lambda row, now: True)
    crawl_jobs.recover()
    assert conn.total_changes > before
    before = conn.total_changes
    crawl_jobs.recover()
    assert conn.total_changes == before
    assert crawl_jobs.inspect_jobs("quiet")["status"] == "interrupted"


def test_writers_in_one_process_never_collide(journal, monkeypatch):
    job = crawl_jobs.start("docs", "https://docs.example.test/", POLICY, job_id="storm")
    conflicts = _counting_conflicts(journal, monkeypatch)
    assert _storm(job, writers=8, each=25) == []
    assert conflicts[0] == 0
    progress = crawl_jobs.inspect_jobs("storm")["progress"]
    assert all(progress[f"w{n}"] == 24 for n in range(8))  # every writer's last write landed


def test_without_the_lock_a_writer_loses_its_turn(journal, monkeypatch):
    """Negative control: each writer its own lock (none shared), and a writer
    that reads, then waits while another writes, conflicts every time."""
    monkeypatch.setattr(crawl_jobs, "_job_lock", lambda job_id: threading.Lock())
    monkeypatch.setattr(crawl_jobs, "_retry_pause", lambda attempt: None)
    job = crawl_jobs.start("docs", "https://docs.example.test/", POLICY, job_id="race")
    conflicts = _counting_conflicts(journal, monkeypatch)
    real_read = crawl_jobs._read_job
    other_wrote = threading.Event()
    first = threading.Event()

    def read_then_let_the_other_write(store, job_id, *, hot=False):
        answer = real_read(store, job_id, hot=hot)
        if threading.current_thread().name == "slow" and not first.is_set():
            first.set()
            other_wrote.wait(timeout=5)
        return answer

    monkeypatch.setattr(crawl_jobs, "_read_job", read_then_let_the_other_write)
    slow = threading.Thread(target=lambda: job.update(lambda row: row["progress"].update(slow=1)), name="slow")
    slow.start()
    first.wait(timeout=5)
    job.update(lambda row: row["progress"].update(fast=1))
    other_wrote.set()
    slow.join()
    assert conflicts[0] >= 1


def _crawl(library: str, pages: int, *, job_id: str | None = None):
    job = crawl_jobs.start(library, f"https://{library}.example.test/", POLICY, job_id=job_id)
    urls = [f"https://{library}.example.test/p{n}" for n in range(pages)]
    job.frontier(urls)
    return job, urls


def _between_read_and_write(monkeypatch, act) -> None:
    """Run *act* once, after a registry change read every row and before it writes."""
    real, waiting = crawl_jobs._read_all, [act]

    def read_then_act(store):
        answer = real(store)
        if waiting:
            waiting.pop()()
        return answer

    monkeypatch.setattr(crawl_jobs, "_read_all", read_then_act)


def _a_start_beside_a_finishing_crawl(monkeypatch) -> tuple[str, int, int]:
    """One crawl counts its last pages and ends while another start holds the old copy of its row."""
    job, urls = _crawl("first", 5)

    def the_first_crawl_ends():
        for url in urls:
            job.begin_page(url)
            job.end_page(url, new=1)
        job.finish("completed")

    _between_read_and_write(monkeypatch, the_first_crawl_ends)
    other = crawl_jobs.start("second", "https://second.example.test/", POLICY)
    ended = crawl_jobs.inspect_jobs(job.job_id)
    started = crawl_jobs.inspect_jobs(other.job_id)
    other.finish("completed")
    return ended["status"], ended["fetched"], int(started["status"] == "running")


def test_a_start_keeps_the_crawl_that_ended_meanwhile(journal, monkeypatch):
    """The start took the old copy for a crawl whose process was gone and
    wrote it back over the finished row: "interrupted", its pages lost."""
    assert _a_start_beside_a_finishing_crawl(monkeypatch) == ("completed", 5, 1)


def test_with_the_registry_revision_alone_the_finished_crawl_was_lost(journal, monkeypatch):
    """Negative control: the write as it was, checked by the registry's revision only."""
    real = journal.batch_set

    def registry_only(items, *, expected=None):
        if isinstance(expected, dict):
            expected = (crawl_jobs._REVISION, expected[crawl_jobs._REVISION])
        return real(items, expected=expected)

    monkeypatch.setattr(journal, "batch_set", registry_only)
    assert _a_start_beside_a_finishing_crawl(monkeypatch) == ("interrupted", 0, 1)


def test_a_purge_keeps_a_row_that_moved_after_it_was_read(journal, monkeypatch):
    """The same for a row that is removed. A made-up change of the row alone:
    a real resume moves the registry's revision too, which always stopped it."""
    job, _urls = _crawl("first", 2)
    job.finish("completed")
    row, revision = crawl_jobs._read_job(journal, job.job_id)
    row.update(status="running", claim="b" * 32)
    items = [(crawl_jobs._job_key(job.job_id), row, crawl_jobs._CATEGORY),
             (crawl_jobs._rev_key(job.job_id), revision + 1, crawl_jobs._CATEGORY)]
    monkeypatch.setattr(crawl_jobs, "_owner_gone", lambda row, now: False)
    _between_read_and_write(monkeypatch, lambda: journal.batch_set(items))
    assert crawl_jobs.purge_terminal() == 0
    assert crawl_jobs.inspect_jobs(job.job_id)["status"] == "running"


def test_a_new_crawl_never_takes_an_id_that_is_in_use(journal, monkeypatch):
    """Another install's crawl, and one whose keys its removal still deletes."""
    monkeypatch.setattr(crawl_jobs, "_retry_pause", lambda attempt: None)
    _crawl("first", 1, job_id="taken")
    here = crawl_jobs._identity()
    with monkeypatch.context() as elsewhere:
        elsewhere.setattr(crawl_jobs, "_identity", lambda: ("another-install", here[1]))
        with pytest.raises(AcquisitionError, match="already exists"):
            _crawl("second", 1, job_id="taken")
    assert crawl_jobs.inspect_jobs("taken")["library_id"] == "first"
    crawl_jobs._mutate(lambda jobs: jobs["taken"].update(status="completed", owner=None))
    monkeypatch.setattr(crawl_jobs, "_forget_job_keys", lambda store, job_id: None)
    assert crawl_jobs.purge_terminal() == 1
    with pytest.raises(AcquisitionError, match="busy"):
        _crawl("second", 1, job_id="taken")


@pytest.mark.postgres
@pytest.mark.skipif(os.environ.get("KAZMA_DB_BACKEND") != "postgres", reason="needs the Postgres test database")
def test_writers_never_collide_on_postgres(tmp_path, monkeypatch):
    store = config_store.ConfigStore(str(tmp_path / "unused.db"))
    assert store._use_postgres()
    monkeypatch.setattr(config_store, "get_config_store", lambda: store)
    job_id = "storm-" + os.urandom(4).hex()
    job = crawl_jobs.start("docs-" + job_id, "https://docs.example.test/", POLICY, job_id=job_id)
    try:
        conflicts = _counting_conflicts(store, monkeypatch)
        assert _storm(job, writers=8, each=10) == []
        assert conflicts[0] == 0
    finally:
        job.finish("completed")
        crawl_jobs.purge_terminal()
        store.close()


@pytest.mark.postgres
@pytest.mark.skipif(os.environ.get("KAZMA_DB_BACKEND") != "postgres", reason="needs the Postgres test database")
def test_a_start_keeps_the_crawl_that_ended_meanwhile_on_postgres(tmp_path, monkeypatch):
    store = config_store.ConfigStore(str(tmp_path / "unused.db"))
    assert store._use_postgres()
    monkeypatch.setattr(config_store, "get_config_store", lambda: store)
    try:
        assert _a_start_beside_a_finishing_crawl(monkeypatch) == ("completed", 5, 1)
    finally:
        crawl_jobs._mutate(lambda jobs: [jobs.pop(i) for i, job in list(jobs.items())
                                         if job.get("library_id") in ("first", "second")])  # running ones too
        store.close()
