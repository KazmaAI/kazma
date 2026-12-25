"""Debt that cannot grow: counts that may only go down.

The 2026-09-22 audit found 3,846 ``except Exception``/bare ``except`` handlers
in product code, 577 of them with a body of just ``pass``. Nobody is going to
rewrite 3,846 handlers in one change, and a gate that is red on day one gets
ignored (docs/KNOWN_GAPS.md). So this is a ratchet:

* a change that ADDS debt fails, and the failure names the entries it added,
  measured against the merge base with main. Room below the stored limit is
  not room to add: the count at the merge base is the bar;
* a change that REMOVES debt passes. The run says so and names the command
  that lowers the stored limit: ``python tests/_debt_scan.py --lower``;
* the stored limits (``tests/debt_limits.json``) may never go up;
* a count over its limit that a branch did not cause fails main's own run,
  not the branch.

The kinds, and the fix for each:

* ``blind_except`` -- ``except Exception``, ``except BaseException`` or a bare
  ``except``, any body; ``silent_except`` -- one whose body is only ``pass``.
* ``module_local_public_symbols`` — public (no ``_``), undecorated top-level
  functions and classes named in no other product file, script or config.
  Either dead or private-by-use; the fix is a ``_`` prefix or deletion. Not
  swept: skills and plugins reach code a scanner cannot see (a "remove unused
  imports" pass once broke every native skill). Broader than the 2026-09-16
  audit's 175 "unreferenced" symbols: it also counts helpers used only
  inside their own module.
* ``patched_value_imports`` — module-level ``from a.b import name`` where a
  test patches ``a.b.name``: the importer keeps the original object, so the
  patch misses it — or captures the fake forever (the ``_streaming``
  ``persist_reply`` failure, 2026-09-21).
* ``sleep_then_assert`` — a test that sleeps under two seconds and asserts
  within the next few statements: a bet on timing (both flakes fixed that
  day were this shape). Some are correct; each one needs reading.
* ``bare_module_attr_assignments`` (2026-09-26) -- a test that sets an
  attribute of something imported from Kazma by plain assignment. Nothing
  restores it, so every later test in the process sees the fake:
  ``rs._db_path = ...`` hid another file's check once a new test shifted the
  chunk boundaries. Some restore it in ``finally``; ``monkeypatch.setattr``
  is the fix either way. All 138 were converted on 2026-09-26, so the
  baseline is zero: a new one fails here, whoever wrote it
  (tests/test_order_independence.py has the other two routes).
* ``shared_temp_names`` (2026-09-26, zero from the start) -- a test that names
  a fixed path under the machine's temp directory, or lists it. Every process
  on the machine shares that directory: the other fast_test chunks, a second
  suite run, the live server. A listing counts their files as the test's own
  (``test_python_exec_cleanup`` failed whenever another chunk ran
  ``python_exec``), and a fixed name can be someone else's file
  (``test_path_anchoring`` unlinked ``%TEMP%/test.txt``, whoever made it).
  Use ``tmp_path``, ``mkdtemp``/``mkstemp``, or a uuid in the name.
* ``async_inline_db_calls`` (2026-09-27) -- an ``async def`` that makes a
  DB-API call (``execute``, ``executemany``, ``executescript``, ``commit``)
  itself, not awaited: the statement runs on the loop that serves every SSE
  and WebSocket stream, and a lock wait stalls them all. §26E's gate catches
  a ``sqlite3.connect`` in async code; opening the connection in a thread
  and then executing on the loop passed it -- the memory admin API did that
  in 17 routes. Fix: the body in a ``_..._sync`` function run with
  ``asyncio.to_thread`` (``memory_api.py`` shows the shape).
* ``async_tools_never_await`` (2026-09-27) -- a registered agent tool that is
  ``async def`` but never awaits. The registry runs an async tool ON the
  loop and threads only sync ones, so all of its work blocks every stream:
  ``memory_search`` embedded the query and searched SQLite there. Fix:
  ``await asyncio.to_thread(...)`` around the work (``memory_store`` shows
  it); a plain ``def`` only when nothing in it needs the loop
  (``spawn_background``, ``create_task``, loop-bound state).
* ``functions_over_complexity_50`` (2026-09-30) -- product functions with
  more than 50 decision points of their own (``if``/loop/``except``/
  conditional expression/``case``/comprehension, each extra ``and``/``or``
  operand; a nested function counts on its own). The full audit found 33 over
  50 (AUD-026): the two chat transports' routers held the same protocol twice
  at 277 and 272. Removing the WebSocket's copy took its router to 45; the
  count only goes down, so a split is locked in and a new god function fails.
"""

from __future__ import annotations

import ast
import json
import warnings

import pytest

from tests import _debt_scan as debt

BLIND_FIX = "catch the exception you expect, or log it (logger.exception / exc_info=True) instead of passing"
#: One fix for each kind; the module docstring says why it is debt.
FIXES = {
    "blind_except": BLIND_FIX,
    "silent_except": BLIND_FIX,
    "module_local_public_symbols": "start the name with _ if only its own file uses it, or delete it",
    "patched_value_imports": "import the module and call through it, so a test's patch reaches the caller",
    "sleep_then_assert": "wait for the condition with a deadline instead of sleeping and hoping",
    "bare_module_attr_assignments": "use monkeypatch.setattr, which puts the original back",
    "shared_temp_names": "use tmp_path, mkdtemp/mkstemp, or a uuid in the name",
    "async_inline_db_calls": "move the body to a _..._sync function and run it with asyncio.to_thread",
    "async_tools_never_await": "await asyncio.to_thread(...) around the work",
    "functions_over_complexity_50": "split the function until it has at most 50 decision points",
}


def _hold(kinds: tuple[str, ...]) -> None:
    report = debt.report()
    failures: list[str] = []
    for kind in kinds:
        failure, note = debt.verdict(
            kind, report.scan, report.limits[kind], fix=FIXES[kind], base=str(report.base),
            on_main=bool(report.base and report.base.on_main), new_lines=report.new_lines)
        if failure:
            failures.append(failure)
        if note:
            warnings.warn(note, stacklevel=2)
    if failures:
        pytest.fail("\n".join(failures), pytrace=False)


def test_exception_debt_only_goes_down():
    _hold(debt.EXCEPTION_KINDS)


def test_structural_debt_only_goes_down():
    _hold(debt.STRUCTURAL_KINDS)


def test_the_limits_only_go_down():
    report = debt.report()
    assert set(report.limits) == set(debt.KINDS) == set(FIXES), (
        f"{debt.LIMITS_NAME} holds one limit for each kind the scan counts, and FIXES its fix")
    raised = debt.raised(report.limits, report.old_limits)
    assert not raised, (
        f"{debt.LIMITS_NAME} went UP since {report.base}: {'; '.join(raised)}. A limit is never raised: "
        f"remove the debt the change added. After a bad merge, {debt.LOWER_COMMAND} writes the right numbers.")


# ── negative controls (§28): the rule ───────────────────────────────────────

_BLIND = "try:\n        a()\n    except Exception:\n        log()\n"
_OLD = {
    "kazma-core/kazma_core/a.py": f"def old():\n    {_BLIND}",
    "kazma-core/kazma_core/x_reply_api.py": "class Zeta:\n    pass\n",
    "kazma-core/kazma_core/m.py": "def helper():\n    pass\n",
    "kazma-core/kazma_core/n.py": "from kazma_core.m import helper\n",
}


def _verdict(kind: str, now: dict[str, str], *, limit: int, before: dict | None = _OLD, **kw) -> tuple[str, str]:
    old = None if before is None else {
        path: before.get(path) for path in {*now, *before} if now.get(path) != before.get(path)}
    return debt.verdict(kind, debt.scan(now, old), limit, fix="FIX", base="BASE", **kw)


def test_the_failure_names_what_the_change_added_not_the_last_names():
    """Four unrelated runs once blamed the same three classes of
    x_reply_api.py: the list was the last three entries by file name."""
    now = _OLD | {"kazma-core/kazma_core/b.py": f"def _new():\n    x = 1\n    {_BLIND}\nclass Lonely:\n    pass\n"}
    failure, note = _verdict("module_local_public_symbols", now, limit=2)
    assert "went UP by 1" in failure and "b.py:8 Lonely" in failure and not note
    assert "Zeta" not in failure and "a.py" not in failure
    failure, _ = _verdict("blind_except", now, limit=1)
    assert "went UP by 1, from 1 at BASE to 2" in failure and "b.py:5 _new" in failure and "a.py" not in failure


def test_room_below_the_limit_is_not_room_to_add():
    now = _OLD | {"kazma-core/kazma_core/b.py": f"def _new():\n    {_BLIND}"}
    assert "went UP by 1" in _verdict("blind_except", now, limit=99)[0]
    assert _verdict("blind_except", _OLD, limit=99)[0] == ""


def test_debt_that_falls_passes_and_says_how_to_lower_the_limit():
    now = _OLD | {"kazma-core/kazma_core/a.py": "def old():\n    a()\n"}
    failure, note = _verdict("blind_except", now, limit=1)
    assert not failure and "went DOWN to 0" in note and debt.LOWER_COMMAND in note


def test_a_symbol_that_lost_its_last_caller_says_where_that_was():
    now = _OLD | {"kazma-core/kazma_core/n.py": "x = 1\n"}
    failure, _ = _verdict("module_local_public_symbols", now, limit=1)
    assert "m.py:1 helper (its last mention outside its file was in kazma-core/kazma_core/n.py)" in failure


def test_an_import_a_new_patch_misses_names_the_test_that_patches_it():
    now = _OLD | {"tests/test_p.py": "patch('kazma_core.m.helper')\n"}
    failure, _ = _verdict("patched_value_imports", now, limit=0)
    assert "n.py:1 kazma_core.m.helper (patched by tests/test_p.py)" in failure


def test_code_that_only_moved_is_not_new():
    moved = {path: text for path, text in _OLD.items() if not path.endswith("/a.py")}
    moved["kazma-core/kazma_core/z.py"] = "\n\n" + _OLD["kazma-core/kazma_core/a.py"]
    assert _verdict("blind_except", moved, limit=1) == ("", "")
    moved["kazma-core/kazma_core/z.py"] += f"def _more():\n    {_BLIND}"
    failure, _ = _verdict("blind_except", moved, limit=1)
    assert "_more" in failure and " old" not in failure


def test_in_one_function_the_handler_on_a_written_line_is_the_new_one():
    now = _OLD | {"kazma-core/kazma_core/a.py": f"def old():\n    {_BLIND}    {_BLIND}"}
    for line in (4, 8):
        failure, _ = _verdict("blind_except", now, limit=1, new_lines={"kazma-core/kazma_core/a.py": {line}})
        assert f"a.py:{line} old" in failure and failure.count("a.py:") == 1


def test_debt_main_already_had_fails_main_and_only_tells_the_branch():
    failure, note = _verdict("blind_except", _OLD, limit=0)
    assert not failure and "this change did not add it" in note
    failure, _ = _verdict("blind_except", _OLD, limit=0, on_main=True)
    assert "over its limit of 0; BASE already had 1" in failure


def test_without_a_merge_base_the_limit_still_holds():
    failure, _ = _verdict("blind_except", _OLD, limit=0, before=None)
    assert "went UP: 1, over its limit of 0; there is no merge base" in failure
    assert _verdict("blind_except", _OLD, limit=1, before=None) == ("", "")


def test_the_limits_never_rise():
    assert debt.lowered({"a": 5, "b": 3}, {"a": 4, "b": 9}) == {"a": 4, "b": 3}
    assert debt.raised({"a": 5, "b": 3, "new": 7}, {"a": 4, "b": 3}) == ["a: 4 to 5"]
    assert debt.raised({"a": 5}, None) == []


def test_the_command_lowers_the_file_and_never_raises_it(monkeypatch, tmp_path):
    (tmp_path / "tests").mkdir()
    limits = tmp_path / debt.LIMITS_NAME
    limits.write_text(json.dumps(dict.fromkeys(debt.KINDS, 0) | {"blind_except": 7}), encoding="utf-8")
    monkeypatch.setattr(debt, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(debt, "tracked", lambda patterns: _OLD)
    assert debt.main(["--lower"]) == 0
    written = json.loads(limits.read_text(encoding="utf-8"))
    # The counts are 1 blind handler and 2 lonely names: the first is brought
    # down, and the second's limit of 0 stays.
    assert written == dict.fromkeys(debt.KINDS, 0) | {"blind_except": 1}


@pytest.fixture
def repository(tmp_path, monkeypatch):
    """A real repository with a main branch and a branch cut from it."""
    monkeypatch.setattr(debt, "REPO_ROOT", tmp_path)
    monkeypatch.delenv("GITHUB_BASE_REF", raising=False)

    def git(*args: str) -> str:
        return debt._git("-c", "user.name=t", "-c", "user.email=t@example.invalid",
                         "-c", "commit.gpgsign=false", *args).decode().strip()

    def write(texts: dict[str, str]) -> None:
        for path, text in texts.items():
            (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / path).write_text(text, encoding="utf-8", newline="\n")

    git("init", "-q", "-b", "main")
    write(_OLD)
    git("add", "-A")
    git("commit", "-q", "--no-verify", "-m", "one")
    return git, write


def test_the_old_debt_is_read_from_the_merge_base(repository, tmp_path):
    git, write = repository
    start = git("rev-parse", "HEAD")
    git("checkout", "-q", "-b", "work")
    write({"kazma-core/kazma_core/a.py": _OLD["kazma-core/kazma_core/a.py"] + f"def _b():\n    {_BLIND}"})
    write({"kazma-core/kazma_core/untracked.py": f"def _c():\n    {_BLIND}"})
    (tmp_path / "kazma-core/kazma_core/n.py").unlink()
    base = debt.find_base()
    assert base == debt.Base(start, False)
    old = debt._old_texts(base.commit)
    assert old == {"kazma-core/kazma_core/a.py": _OLD["kazma-core/kazma_core/a.py"],
                   "kazma-core/kazma_core/n.py": _OLD["kazma-core/kazma_core/n.py"],
                   "kazma-core/kazma_core/untracked.py": None}
    assert debt._new_lines(base.commit) == {"kazma-core/kazma_core/a.py": {6, 7, 8, 9, 10}}
    scanned = debt.scan(debt.tracked(debt.PATTERNS), old)
    assert [e.what for e in debt.added(scanned.now["blind_except"], scanned.before["blind_except"])] == ["_b", "_c"]


def test_main_is_compared_with_the_commit_before_it(repository):
    git, write = repository
    start = git("rev-parse", "HEAD")
    write({"kazma-core/kazma_core/b.py": f"def _new():\n    {_BLIND}"})
    git("add", "-A")
    git("commit", "-q", "--no-verify", "-m", "two")
    assert debt.find_base() == debt.Base(start, True)


# ── negative controls (§28): each scanner ───────────────────────────────────

def _product(source: str) -> dict[str, list[str]]:
    found = debt.product_entries("kazma-core/kazma_core/m.py", ast.parse(source))
    return {kind: [e.what for e in sorted(entries)] for kind, entries in found.items()}


def test_ratchet_counts_what_it_says():
    """One of each handler: the narrow one is not debt, the documented one is."""
    source = '''
try:
    a()
except Exception:
    pass
class C:
    def f(self):
        try:
            b()
        except:
            log()
        try:
            c()
        except ValueError:
            pass
        try:
            d()
        except BaseException:
            "documented, still silent"
'''
    found = _product(source)
    assert found["blind_except"] == ["the module's own code", "C.f", "C.f"]
    assert found["silent_except"] == ["the module's own code", "C.f"]


def _found(kind: str, sources: dict[str, str]) -> list[str]:
    return [str(entry) for entry in debt.scan(sources).now[kind]]


def test_structural_scanners_count_what_they_say():
    """Negative controls (§28): one planted instance of each kind, and its fix."""
    db = (
            "async def a():\n    conn = await asyncio.to_thread(_conn)\n    conn.execute('x')\n"
            "async def b():\n    await db.execute('x')\n    await db.commit()\n"
            "async def c():\n    return await asyncio.to_thread(_c_sync)\n"
            "async def d():\n    async with db.execute('x') as cur:\n        pass\n"
            "async def e():\n    def inner():\n        conn.commit()\n    return await asyncio.to_thread(inner)\n"
            "async def f():\n    rows = (await db.execute('x')).fetchall()\n    conn.commit()\n"
            "async def g():\n    return await asyncio.wait_for(executor.execute(name, args), 5)\n"
            "async def h():\n    await asyncio.to_thread(process, conn.execute('x'))\n"
    )
    # g hands a coroutine to wait_for (the tool executor); h runs the
    # statement on the loop to build to_thread's argument.
    assert _product(db)["async_inline_db_calls"] == ["a", "f", "h"]

    tools = (
            "@registry.register(description='x')\nasync def a(q):\n    return search(q)\n"
            "@registry.register(description='x')\nasync def b(q):\n    return await asyncio.to_thread(search, q)\n"
            "@registry.register(description='x')\ndef c(q):\n    return search(q)\n"
            "async def d(q):\n    return search(q)\n"
    )
    assert _product(tools)["async_tools_never_await"] == ["a"]

    product = {
        "kazma-core/kazma_core/m.py": "def used():\n    pass\ndef lonely():\n    pass\n"
        "@router.get('/x')\ndef routed():\n    pass\ndef _private():\n    pass\n",
        "kazma-core/kazma_core/n.py": "from kazma_core.m import used\n",
    }
    assert _found("module_local_public_symbols", product) == ["kazma-core/kazma_core/m.py:3 lonely"]
    called = product | {"setup.sh": "python -c 'lonely()'\n"}
    assert _found("module_local_public_symbols", called) == []

    tests = {"tests/test_t.py": "monkeypatch.setattr('kazma_core.a.helper', fake)\n"}
    product2 = {
        "kazma-core/kazma_core/b.py": "from kazma_core.a import helper\nfrom kazma_core.a import other\n",
        "kazma-core/kazma_core/c.py": "def f():\n    from kazma_core.a import helper\n",
    }
    assert _found("patched_value_imports", product2 | tests) == [
        "kazma-core/kazma_core/b.py:1 kazma_core.a.helper (patched by tests/test_t.py)"]

    sleepy = {
        "tests/test_s.py": (
            "def test_a():\n    start()\n    time.sleep(0.2)\n    assert done()\n"
            "async def test_b():\n    await asyncio.sleep(0.05)\n    x = 1\n    assert x\n"
            "def test_c():\n    time.sleep(5)\n    assert done()\n"
            "def test_d():\n    time.sleep(0.2)\n    a()\n    b()\n    c()\n    assert done()\n"
        )
    }
    assert _found("sleep_then_assert", sleepy) == ["tests/test_s.py:3 test_a", "tests/test_s.py:6 test_b"]

    leaky = {
        "tests/test_l.py": (
            "from kazma_core.tools import research_session as rs\n"
            "def test_a():\n    rs._db_path = lambda: 1\n"
            "def test_b(monkeypatch):\n    monkeypatch.setattr(rs, '_db_path', lambda: 1)\n"
            "def test_c():\n    import kazma_core.paths as paths\n    paths.data_dir = None\n"
            "def test_d():\n    local = object()\n    local.x = 1\n"
            "class TestE:\n    if True:\n        def test_e(self):\n            def fake():\n                rs.slow = 1\n"
        )
    }
    assert _found("bare_module_attr_assignments", leaky) == [
        "tests/test_l.py:3 rs._db_path", "tests/test_l.py:8 paths.data_dir", "tests/test_l.py:16 rs.slow",
    ]

    shared = {
        "tests/test_tmp.py": (
            "import os, tempfile, uuid\nfrom pathlib import Path\n"
            "def test_a():\n    Path(tempfile.gettempdir()) / 'fixed.txt'\n"
            "def test_b():\n    base = tempfile.gettempdir()\n    os.listdir(base)\n"
            "def test_c():\n    os.path.join(tempfile.gettempdir(), 'x')\n"
            "def test_d():\n    Path(tempfile.gettempdir()).resolve().iterdir()\n"
            "def test_ok(tmp_path):\n    Path(tempfile.gettempdir()) / f'x-{uuid.uuid4().hex}'\n"
            "    root = Path(tempfile.gettempdir()).resolve()\n    tempfile.mkstemp()\n"
            "    os.listdir(tmp_path)\n"
        )
    }
    assert [e.split()[0] for e in _found("shared_temp_names", shared)] == [
        "tests/test_tmp.py:4", "tests/test_tmp.py:7", "tests/test_tmp.py:9", "tests/test_tmp.py:11",
    ]


def test_every_scan_of_a_file_shares_one_parse(monkeypatch):
    """What keeps the real scan far under the time one test may take."""
    parsed: list[str] = []
    parse = ast.parse
    monkeypatch.setattr(ast, "parse", lambda text, *args, **kw: parsed.append(text) or parse(text, *args, **kw))
    files = {f"kazma-core/kazma_core/{n}.py": f"async def f{n}():\n    conn.execute('register')\n" for n in "ab"}
    files["tests/test_c.py"] = (
        "import kazma_core as k\ndef test_c():\n    k.x = tempfile.gettempdir()\n    time.sleep(1)\n    assert k\n")
    debt.tree_of.cache_clear()
    found = debt.scan(files).now
    monkeypatch.undo()
    assert [e.what for e in found["async_inline_db_calls"]] == ["fa", "fb"]
    assert len(found["sleep_then_assert"]) == len(found["bare_module_attr_assignments"]) == 1
    assert parsed == list(files.values())


def test_the_complexity_count_counts_what_it_says():
    """Negative control: 51 branches of its own count, a nested function
    counts alone, and 10 branches do not."""
    big = "def big(x):\n" + "".join(f"    if x == {i}:\n        return {i}\n" for i in range(51))
    small = "def small(x):\n" + "".join(f"    if x == {i}:\n        return {i}\n" for i in range(10))
    nested = (
        "def outer(x):\n"
        "    def inner(y):\n"
        + "".join(f"        if y == {i}:\n            return {i}\n" for i in range(51))
        + "    return inner\n"
    )
    path = "kazma-core/kazma_core/{}.py".format
    found = _found("functions_over_complexity_50", {path("a"): big, path("b"): small, path("c"): nested})
    assert found == ["kazma-core/kazma_core/a.py:1 big (complexity 52)",
                     "kazma-core/kazma_core/c.py:2 outer.inner (complexity 52)"]
