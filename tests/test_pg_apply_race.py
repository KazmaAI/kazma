"""Two passes that put the second lock's rules in one new database at once.

``row_security.apply`` made the policies' function in a transaction that
took no lock: of two passes on a database that lacked it, one ended with a
unique violation on ``pg_proc`` (20 rounds of 20, 2026-12-23), and that
install started without its second lock. What Kazma makes in a database's
schema is made under one lock (``pg_schema.SCHEMA_LOCK_KEY``). The role is
the server's: it is made before the lock is taken, so a pass that waits for
another install's grant holds up no store of this database.

Each test has a database and a space role of its own.
"""

from __future__ import annotations

import os
import secrets
import time
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from threading import Barrier
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import pytest
from kazma_core.db import pg_schema, row_security

try:
    import psycopg
except ImportError:  # collected and skipped where psycopg is missing
    psycopg = None

pytestmark = [pytest.mark.postgres, pytest.mark.skipif(psycopg is None, reason="psycopg is not installed")]

NEVER_FINISHED = 30


@pytest.fixture
def database(monkeypatch) -> Iterator[Callable[[], str]]:
    """Makes new databases, dropped with the test's own role after it."""
    base = os.environ.get("KAZMA_DATABASE_URL", "")
    if not base or os.environ.get("KAZMA_TEST_ALLOW_REAL_DB") != "1":
        pytest.skip("needs a throwaway Postgres (KAZMA_DATABASE_URL + KAZMA_TEST_ALLOW_REAL_DB=1)")
    role = f"kazma_race_{secrets.token_hex(5)}"
    monkeypatch.setattr(row_security, "SPACE_ROLE", role)
    made: list[str] = []

    def new() -> str:
        made.append(f"kazma_race_{secrets.token_hex(5)}")
        admin.execute(f"CREATE DATABASE {made[-1]}")
        return urlunsplit(urlsplit(base)._replace(path=f"/{made[-1]}"))

    with psycopg.connect(base, autocommit=True) as admin:
        try:
            yield new
        finally:
            for name in made:
                admin.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
            admin.execute(f"DROP ROLE IF EXISTS {role}")


def _pass(url: str, **kw: Any) -> row_security.Applied:
    return row_security.apply(url, tables=[], vector_table="", mark=False, **kw)


def _waiting_for_the_schema_lock(watch: Any, running: Future) -> bool:
    """Whether a session of *watch*'s database comes to wait for an advisory lock."""
    deadline = time.monotonic() + NEVER_FINISHED
    while not running.done() and time.monotonic() < deadline:
        if watch.execute("SELECT 1 FROM pg_locks l JOIN pg_database d ON d.oid = l.database "
                         "WHERE d.datname = current_database() AND l.locktype = 'advisory' AND NOT l.granted").fetchone():
            return True
    return False


def test_two_passes_at_once_on_a_new_database_both_complete(database):
    for _round in range(5):
        url, together = database(), Barrier(2)

        def one(address: str = url, start: Barrier = together) -> row_security.Applied:
            start.wait(NEVER_FINISHED)
            return _pass(address)

        with ThreadPoolExecutor(max_workers=2) as pool:
            done = [f.result(timeout=NEVER_FINISHED) for f in [pool.submit(one), pool.submit(one)]]
        assert all(d.complete for d in done), done


def test_a_pass_waits_for_a_store_that_is_making_its_schema(database):
    """The lock itself, whatever the timing: held elsewhere, the pass stands
    still with the role already made and committed, and nothing in the schema."""
    url = database()
    with (psycopg.connect(url) as store, psycopg.connect(url, autocommit=True) as watch,
          ThreadPoolExecutor(max_workers=1) as pool):
        pg_schema.take_schema_lock(store.cursor())
        running = pool.submit(_pass, url)
        assert _waiting_for_the_schema_lock(watch, running), "the pass did not wait for the schema lock"
        assert watch.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (row_security.SPACE_ROLE,)).fetchone()
        assert watch.execute("SELECT to_regprocedure('public.kazma_space_id()')").fetchone()[0] is None
        store.commit()
        assert running.result(timeout=NEVER_FINISHED).complete


def test_a_pass_that_never_gets_the_lock_says_so_and_changes_nothing(database):
    url = database()
    with psycopg.connect(url) as store:
        pg_schema.take_schema_lock(store.cursor())
        done = _pass(url, budget_s=1.0)
        assert not done.complete and "schema" in done.refused and "another" in done.refused
        assert not any("kazma_space_id" in line for line in done.changed)
        assert store.execute("SELECT to_regprocedure('public.kazma_space_id()')").fetchone()[0] is None
    assert _pass(url).complete  # the next pass


def test_a_pass_that_waits_too_long_for_the_servers_role_says_so(database):
    """Another install's grant, not committed: this one is refused in its
    time, and it held no lock of its database meanwhile."""
    url = database()
    with (psycopg.connect(url) as other, psycopg.connect(url, autocommit=True) as watch,
          ThreadPoolExecutor(max_workers=1) as pool):
        with other.cursor() as cur:
            row_security._make_role(cur, row_security._version(cur))
        running = pool.submit(_pass, url, budget_s=2.0)
        while not running.done():
            assert not watch.execute("SELECT 1 FROM pg_locks l JOIN pg_database d ON d.oid = l.database "
                                     "WHERE d.datname = current_database() AND l.locktype = 'advisory'").fetchone()
        done = running.result()
        assert not done.complete and "another install" in done.refused and done.changed == []
        other.commit()
    assert _pass(url).complete


@pytest.mark.parametrize("makes", ["a restore", "a copy"])
def test_a_restore_makes_kazmas_functions_under_the_same_lock(makes, database):
    """``pg_bridge`` makes them in its target before ``pg_restore``; after a
    whole copy PUBLIC's right to run them is taken away."""
    from kazma_core.db import pg_backup
    from kazma_core.migration import pg_bridge

    url = database()
    if makes == "a copy":
        pg_bridge._create_kazma_functions(url)
    step = pg_bridge._create_kazma_functions if makes == "a restore" else pg_backup.revoke_public_execute
    with (psycopg.connect(url) as store, psycopg.connect(url, autocommit=True) as watch,
          ThreadPoolExecutor(max_workers=1) as pool):
        pg_schema.take_schema_lock(store.cursor())
        running = pool.submit(step, url)
        assert _waiting_for_the_schema_lock(watch, running), f"{makes} changed them without the schema lock"
        store.commit()
        assert not running.result(timeout=NEVER_FINISHED)
        assert watch.execute("SELECT to_regprocedure('public.kazma_space_id()')").fetchone()[0]
