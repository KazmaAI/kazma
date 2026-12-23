"""Two installs on one Postgres server put the space role in place at once.

A role and its memberships belong to the server. The lock Kazma's schema
work takes belongs to a database, so two installs with a database each do
not wait for one another in ``row_security._make_role``. The role's own race
was handled (the loser reads the winner's role); the login's membership was
not. PostgreSQL 16 serializes two grants of one role itself. Before 16 the
second ends with a unique violation, and that install's rules were not put
in place at that start.

The race runs on whatever server the suite has (seen to fail without the
fix on 15, and to wait on 16 and 18). The refusal 15 gives is given by hand
as well, so a run on 18 covers it. Each test has a role of its own: the
suite's ``kazma_space`` is never touched.
"""

from __future__ import annotations

import os
import secrets
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from types import SimpleNamespace

import pytest
from kazma_core.db import row_security

try:
    import psycopg
except ImportError:  # collected and skipped where psycopg is missing
    psycopg = None

pytestmark = [pytest.mark.postgres, pytest.mark.skipif(psycopg is None, reason="psycopg is not installed")]


@pytest.fixture
def server(monkeypatch) -> Iterator[str]:
    """The throwaway server, with a space role no other test knows."""
    url = os.environ.get("KAZMA_DATABASE_URL", "")
    if not url or os.environ.get("KAZMA_TEST_ALLOW_REAL_DB") != "1":
        pytest.skip("needs a throwaway Postgres (KAZMA_DATABASE_URL + KAZMA_TEST_ALLOW_REAL_DB=1)")
    role = f"kazma_race_{secrets.token_hex(5)}"
    monkeypatch.setattr(row_security, "SPACE_ROLE", role)
    with psycopg.connect(url, autocommit=True) as admin:
        admin.execute(f"CREATE ROLE {role} NOLOGIN NOINHERIT")
        try:
            yield url
        finally:
            admin.execute(f"DROP ROLE {role}")


def _put_in_place(conn) -> list[str]:
    with conn.cursor() as cur:
        return row_security._make_role(cur, row_security._version(cur))


def test_the_second_of_two_grants_at_once_takes_the_firsts(server):
    with (psycopg.connect(server) as first, psycopg.connect(server) as second,
          psycopg.connect(server, autocommit=True) as watch, ThreadPoolExecutor(max_workers=1) as pool):
        assert len(_put_in_place(first)) == 1  # granted, not committed yet
        running = pool.submit(_put_in_place, second)
        deadline = time.monotonic() + 30
        while not watch.execute("SELECT cardinality(pg_blocking_pids(%s))", (second.info.backend_pid,)).fetchone()[0]:
            assert not running.done() and time.monotonic() < deadline, "the second grant never met the first"
        first.commit()
        running.result(timeout=30)  # raised UniqueViolation before the fix, on a server older than 16
        # The transaction goes on: the rest of the rules are put in place in it.
        with second.cursor() as cur:
            assert row_security._membership(cur, row_security._role_row(cur)[0]) == ""
        second.commit()


@pytest.mark.parametrize("after", ["", "is not a member of the role"])
def test_a_refused_grant_is_taken_only_when_the_membership_is_there(after, monkeypatch):
    """What a server older than 16 answers. Control: with no membership to
    read after it, the refusal is another fault, and it is raised."""
    answers = iter(["is not a member of the role", after])
    monkeypatch.setattr(row_security, "_role_row", lambda _cur: (1,))
    monkeypatch.setattr(row_security, "_membership", lambda _cur, _role: next(answers))

    def refuse(_statement):
        raise psycopg.errors.UniqueViolation("pg_auth_members_role_member_index")

    cur = SimpleNamespace(connection=SimpleNamespace(transaction=nullcontext), execute=refuse)
    with pytest.raises(psycopg.errors.UniqueViolation) if after else nullcontext():
        assert row_security._make_role(cur, 150000) == []
    assert next(answers, None) is None
