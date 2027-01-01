"""A file shared by several processes changes nothing of the server they share.

``scripts/postgres_suite.py`` runs a :data:`SPLIT` file as several processes
on one Postgres, each with a database of its own. A database keeps their
tables, functions and advisory locks apart. Roles, settings of the server,
the names of databases and other sessions are the whole server's: a test
that changes one of those fails its neighbours, at random and far from the
cause.

The rule, read from the source of each split file and of every test helper
it reaches (:func:`reached`): no statement that changes the server, but for
the ones of :data:`CHECKED`, each held to the one way it is safe --

* a database is made under a name from ``secrets``. Not from ``uuid``: the
  matrix makes ``uuid.uuid4`` count from a seed (``points.same_ids``), so
  two processes would make the same name;
* only a database this file made is dropped;
* only a session is ended whose id was read from a connection of the test's.

The space role is made once, before the processes start; that is
``postgres_suite.armed_role_problem``'s to check, not this file's.
"""

from __future__ import annotations

import ast
import importlib.util
import re
import sys
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MATRIX = "tests/test_document_failure_matrix.py"
POINTS = "tests/_document_failure_points.py"
#: The product code each split file runs as its subject.
SUBJECTS = {MATRIX: ("kazma-core/kazma_core/documents", "kazma-core/kazma_core/migration")}

#: What changes, or reaches past, a session's own database.
_SERVER_WIDE = [re.compile(pattern, re.I) for pattern in (
    r"\b(?:CREATE|ALTER|DROP)\s+(?:ROLE|USER(?!\s+MAPPING)|GROUP|DATABASE|TABLESPACE|SUBSCRIPTION)\b",
    r"\bALTER\s+SYSTEM\b",
    r"\b(?:REASSIGN|DROP)\s+OWNED\b",
    r"\b(?:COMMENT|SECURITY\s+LABEL)\b[^;]*\bON\s+(?:ROLE|DATABASE|TABLESPACE)\b",
    r"\b(?:GRANT|REVOKE)\b[^;]*\bON\s+(?:DATABASE|TABLESPACE|PARAMETER)\b",
    r"\bCOPY\b[^;]*\b(?:TO|FROM)\s+(?:PROGRAM\b|')",
    r"\bpg_(?:terminate|cancel)_backend\b",
    r"\bpg_(?:reload_conf|rotate_logfile|promote|switch_wal|create_restore_point|stat_reset_shared)\b",
    r"\bpg_(?:create|drop|copy)_\w*replication_slot\b",
    r"\blo_export\b",
    r"^[\w./-]+\.sql$",  # a SQL file: read it and say here what it does
)]
#: A membership: ``GRANT a TO b``, with no ``ON``. Capitals: these are words of prose as well.
_MEMBERSHIP = re.compile(r"\b(?:GRANT|REVOKE)\s(?![^;]*\bON\b)[^;]*\b(?:TO|FROM)\b")


def server_wide(text: str) -> str:
    """The words of *text* that change the server, or ""."""
    for pattern in (*_SERVER_WIDE, _MEMBERSHIP):
        if hit := pattern.search(text):
            return " ".join(hit[0].split())
    return ""


# ── the code a split file reaches ────────────────────────────────────────


@dataclass(frozen=True)
class Piece:
    """One top-level statement of a module (a function, a class, an assignment)."""

    path: str
    name: str
    node: ast.stmt


Read = Callable[[str], str]


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def _names(node: ast.stmt) -> set[str]:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return {node.name}
    if isinstance(node, (ast.Assign, ast.AnnAssign)):
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        return {n.id for t in targets for n in ast.walk(t) if isinstance(n, ast.Name)}
    return set()


def _imports(node: ast.AST) -> Iterator[tuple[str, str]]:
    """``(module file, name)`` of each import from ``tests``; name "" is the whole module."""
    for sub in ast.walk(node):
        if isinstance(sub, ast.Import):
            yield from ((a.name.replace(".", "/") + ".py", "") for a in sub.names if a.name.startswith("tests."))
        elif isinstance(sub, ast.ImportFrom) and sub.module == "tests":
            yield from ((f"tests/{a.name}.py", "") for a in sub.names)
        elif isinstance(sub, ast.ImportFrom) and (sub.module or "").startswith("tests."):
            yield from ((sub.module.replace(".", "/") + ".py", a.name) for a in sub.names)


def reached(rel: str, read: Read = _read) -> list[Piece]:
    """Every top-level statement of *rel*, and of the test helpers it uses:
    a helper imported by name brings that name, what it uses in its own
    module, and what the module does when it is imported."""
    modules: dict[str, list[tuple[ast.stmt, set[str], list[tuple[str, str]]]]] = {}
    out: dict[tuple[str, int], Piece] = {}
    waiting, seen = [(rel, "")], set()
    while waiting:
        path, wanted = asked = waiting.pop()
        if asked in seen:
            continue
        seen.add(asked)
        if path not in modules:
            body = ast.parse(read(path)).body
            defined = set().union(*map(_names, body))
            # Each statement: the names it gives, and what it leads to.
            modules[path] = [(node, _names(node), [*_imports(node), *{
                (path, n.id) for n in ast.walk(node) if isinstance(n, ast.Name) and n.id in defined}]) for node in body]
        for node, names, leads in modules[path]:
            if not wanted or not names or wanted in names:
                out[path, node.lineno] = Piece(path, min(names, default=""), node)
                waiting += leads
    return sorted(out.values(), key=lambda piece: (piece.path, piece.node.lineno))


# ── the statements in it ─────────────────────────────────────────────────


def _text(node: ast.AST) -> str | None:
    """A string expression as written, each value put into it in braces."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(v.value if isinstance(v, ast.Constant) else "{" + ast.unparse(v.value) + "}" for v in node.values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _text(node.left), _text(node.right)
        if left is not None or right is not None:
            return (left if left is not None else "{...}") + (right if right is not None else "{...}")
    return None


def statements(node: ast.AST) -> Iterator[str]:
    """Each string in *node* once, joined ones whole; docstrings are not statements."""
    if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
        return
    if (text := _text(node)) is not None:
        yield text
        return
    for child in ast.iter_child_nodes(node):
        yield from statements(child)


# ── the ones allowed, and what each is held to ───────────────────────────


def _assigned(node: ast.AST, name: str) -> list[ast.expr]:
    return [n.value for n in ast.walk(node) if isinstance(n, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == name for t in n.targets)]


def _calls(node: ast.AST, name: str) -> list[ast.Call]:
    return [n for n in ast.walk(node) if isinstance(n, ast.Call)
            and (n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", "")) == name]


def _last(node: ast.expr) -> str:
    return node.attr if isinstance(node, ast.Attribute) else getattr(node, "id", "")


def _unique_name(piece: Piece, text: str, _pieces: list[Piece]) -> str:
    named = re.search(r'CREATE DATABASE "\{(\w+)\}"', text)
    values = _assigned(piece.node, named[1]) if named else []
    unique = values and all(any(ast.unparse(c.func) == "secrets.token_hex" for c in ast.walk(v) if isinstance(c, ast.Call))
                            for v in values)
    return "" if unique else "the database's name does not come from secrets.token_hex"


def _made_here(piece: Piece, _text: str, pieces: list[Piece]) -> str:
    """Each address given to the dropping helper is a name the making helper's answer was put in."""
    made = {_last(t) for p in pieces if p.path == piece.path for n in ast.walk(p.node) if isinstance(n, ast.Assign)
            and _calls(n.value, "_new_database") for t in n.targets}
    given = [c.args[1] for p in pieces if p.path == piece.path for c in _calls(p.node, piece.name)]
    other = sorted({ast.unparse(a) for a in given if _last(a) not in made})
    return f"drops {', '.join(other)}, which _new_database did not make" if other or not given else ""


def _own_session(piece: Piece, text: str, _pieces: list[Piece]) -> str:
    """One id, read from the connection the helper was given."""
    [sent] = [n for n in ast.walk(piece.node) if isinstance(n, ast.Call) and any(_text(a) == text for a in n.args)]
    ids = _assigned(piece.node, "pid")
    safe = (re.fullmatch(r"SELECT pg_catalog\.pg_terminate_backend\(%s, \d+\)", text)
            and ast.unparse(sent.args[-1]) == "(pid,)" and ids and all(_last(v) == "backend_pid" for v in ids))
    return "" if safe else "ends a session other than the one whose connection it was given"


CHECKED: dict[tuple[str, str, str], Callable[[Piece, str, list[Piece]], str]] = {
    (MATRIX, "_new_database", "CREATE DATABASE"): _unique_name,
    (MATRIX, "_drop_database", "DROP DATABASE"): _made_here,
    (POINTS, "_lose", "pg_terminate_backend"): _own_session,
}


def problems(pieces: list[Piece]) -> tuple[list[str], set[tuple[str, str, str]]]:
    """What of *pieces* changes the server, and which of :data:`CHECKED` were met."""
    found, met = [], set()
    for piece in pieces:
        for text in statements(piece.node):
            if not (words := server_wide(text)):
                continue
            key = (piece.path, piece.name, words)
            met.add(key)
            why = CHECKED[key](piece, text, pieces) if key in CHECKED else "changes the server the parts share"
            if why:
                found.append(f"{piece.path}: {piece.name or 'at import'}: {words}: {why}")
    return found, met


# ── the gate ─────────────────────────────────────────────────────────────


def _split() -> Iterable[str]:
    name = "_kazma_postgres_suite"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / "postgres_suite.py")
        sys.modules[name] = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sys.modules[name])
    return sys.modules[name].SPLIT


def test_the_split_files_change_nothing_of_the_server():
    assert set(_split()) == set(SUBJECTS), "say in SUBJECTS which product code this split file runs"
    met: set[tuple[str, str, str]] = set()
    for rel in _split():
        found, here = problems(reached(rel))
        met |= here
        assert not found, ("a file run by several processes on one server may not change it. Move the test to a file "
                           "of its own (AFTER_SPLIT, if it changes a role):\n" + "\n".join(found))
    assert met == set(CHECKED), "CHECKED names a statement that is gone"


def test_what_they_run_changes_nothing_of_the_server():
    """The documents and migration code never makes a role or a database."""
    files = [path for folders in SUBJECTS.values() for folder in folders for path in (ROOT / folder).rglob("*.py")]
    assert len(files) > 40
    pieces = [Piece(path.relative_to(ROOT).as_posix(), "", node) for path in files
              for node in ast.parse(path.read_text(encoding="utf-8")).body]
    assert problems(pieces)[0] == []


def test_the_helpers_it_reaches_are_read():
    pieces = {(p.path, p.name) for p in reached(MATRIX)}
    assert {(POINTS, "_lose"), ("tests/_pg_child.py", "use_database"), ("tests/_second_lock_armed.py", "_in_place_and_armed"),
            ("tests/test_pg_app_role.py", "_every_store_set_up"), ("tests/_documents_seed.py", "seeded_service")} <= pieces
    # A helper's own module is read as far as it is used: this one also drops roles.
    assert ("tests/test_pg_app_role.py", "drill") not in pieces


# ── negative controls ────────────────────────────────────────────────────


def _planted(where: str, old: str, new: str) -> list[str]:
    source = _read(where)
    assert source.count(old) == 1, old
    return problems(reached(MATRIX, lambda rel: source.replace(old, new) if rel == where else _read(rel)))[0]


@pytest.mark.parametrize(("where", "old", "new", "says"), [
    # The name the seeded uuid4 would make the same in two processes.
    (MATRIX, "{prefix}_{secrets.token_hex(5)}", "{prefix}_{uuid.uuid4().hex[:10]}", "does not come from secrets"),
    (MATRIX, 'f\'CREATE DATABASE "{name}"\'', "'CREATE DATABASE kazma_matrix'", "does not come from secrets"),
    # The part's own database, or the server's.
    (MATRIX, "_drop_database(base, dsn)", "_drop_database(base, base)", "drops base"),
    # Every session of the server, or one read from it.
    (POINTS, "pg_terminate_backend(%s, 10000)", "pg_terminate_backend(pid) FROM pg_stat_activity", "ends a session"),
    (POINTS, "pid = conn.info.backend_pid", "pid = _ADMIN['pid']", "ends a session"),
    # A role, in a helper two imports away.
    ("tests/test_pg_app_role.py", "    make(dsn)\n", "    make(dsn)\n    run('ALTER ROLE kazma_space NOLOGIN')\n",
     "tests/test_pg_app_role.py: _every_store_set_up: ALTER ROLE"),
    ("tests/_pg_child.py", "    reset_postgres_pool()\n", "    run('ALTER SYSTEM SET fsync = off')\n", "ALTER SYSTEM"),
])
def test_control_a_leak_put_into_the_matrix_is_found(where, old, new, says):
    found = _planted(where, old, new)
    assert len(found) == 1 and says in found[0], found


def test_control_each_kind_of_statement_is_seen():
    for text in ("CREATE ROLE x", "alter  role x", "DROP USER x", "ALTER DATABASE x SET y = 1", "DROP OWNED BY x",
                 "ALTER SYSTEM SET x = 1", "GRANT kazma_space TO kazma", "REVOKE a FROM b", "GRANT CONNECT ON DATABASE x TO y",
                 "COMMENT ON ROLE x IS 'y'", "SELECT pg_reload_conf()", "SELECT pg_cancel_backend(1)",
                 "SELECT pg_drop_replication_slot('x')", "COPY t TO PROGRAM 'x'", "COPY t FROM '/x'", "deploy/x.sql"):
        assert server_wide(text), text
    for text in ("CREATE TABLE document_acl (id integer)", "GRANT SELECT ON t TO kazma_space", "DROP TABLE roles",
                 "COPY t TO STDOUT", "SELECT pg_advisory_lock(1)", "CREATE USER MAPPING FOR x SERVER y",
                 "the login may not grant itself a role: ask the owner to"):
        assert not server_wide(text), text


def test_control_a_statement_is_read_whole_and_a_docstring_is_not():
    tree = ast.parse('def f(x):\n    "DROP ROLE a"\n    run("DROP " + "ROLE " + x)\n    run(f"DROP ROLE {x}" + tail)\n')
    assert [server_wide(text) for text in statements(tree)] == ["DROP ROLE", "DROP ROLE"]
