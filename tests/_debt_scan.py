"""What the debt ratchet counts, where each entry is, and what a change added.

``tests/test_debt_ratchet.py`` holds the rule and describes each kind. This
module finds the entries of the working tree and of the merge base with main,
so the rule can name what a change added instead of the whole list, and it
keeps the stored limits (``tests/debt_limits.json``).

Lower the stored limits to today's counts, never raise them::

    python tests/_debt_scan.py --lower

It uses the standard library only.
"""

from __future__ import annotations

import ast
import contextlib
import functools
import gc
import json
import os
import re
import subprocess
import sys
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
LIMITS_NAME = "tests/debt_limits.json"
LOWER_COMMAND = "python tests/_debt_scan.py --lower"

#: Counted by ``test_exception_debt_only_goes_down``.
EXCEPTION_KINDS = ("blind_except", "silent_except")
#: Counted by ``test_structural_debt_only_goes_down``.
STRUCTURAL_KINDS = (
    "module_local_public_symbols",
    "patched_value_imports",
    "sleep_then_assert",
    "bare_module_attr_assignments",
    "shared_temp_names",
    "async_inline_db_calls",
    "async_tools_never_await",
    "functions_over_complexity_50",
)
KINDS = (*EXCEPTION_KINDS, *STRUCTURAL_KINDS)

COMPLEXITY_LIMIT = 50


@dataclass(frozen=True, order=True)
class Entry:
    """One counted thing. ``what`` names it without its line, so an entry that
    only moved is the same entry."""

    path: str
    line: int
    what: str
    note: str = field(default="", compare=False)

    def __str__(self) -> str:
        return f"{self.path}:{self.line} {self.what}" + (f" ({self.note})" if self.note else "")


def is_test_path(name: str) -> bool:
    return "_tests" in name or "/tests/" in name or name.startswith("tests/")


@functools.lru_cache(maxsize=1)
def tree_of(text: str) -> ast.Module | None:
    """*text* parsed, or None. The last file is kept, not all 4,000: the scans
    of one file share its tree, and it is freed after."""
    try:
        return ast.parse(text)
    except SyntaxError:
        return None


# ── product files: one walk finds every kind ────────────────────────────────

#: Calls that run a statement on a sync DB-API connection or cursor.
_DB_API_CALLS = frozenset({"execute", "executemany", "executescript", "commit"})
#: Functions whose arguments are coroutines: ``wait_for(executor.execute(...))``
#: is an async tool executor, not a database.
_COROUTINE_CONSUMERS = frozenset({
    "wait_for", "gather", "shield", "create_task", "ensure_future",
    "spawn_background", "run_coroutine_threadsafe",
})
#: Decision points the complexity count adds one for each.
_BRANCH_NODES = (
    ast.If, ast.For, ast.AsyncFor, ast.While, ast.ExceptHandler, ast.IfExp,
    ast.match_case,
)
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


def _is_blind(handler: ast.ExceptHandler) -> bool:
    t = handler.type
    return t is None or (isinstance(t, ast.Name) and t.id in ("Exception", "BaseException"))


def _is_silent(handler: ast.ExceptHandler) -> bool:
    return all(
        isinstance(s, ast.Pass)
        or (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant))
        for s in handler.body
    )


def _called_name(node: ast.Call) -> str:
    return node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")


def _is_tool_registration(decorator: ast.expr) -> bool:
    target = decorator.func if isinstance(decorator, ast.Call) else decorator
    name = target.attr if isinstance(target, ast.Attribute) else getattr(target, "id", "")
    return name in ("register", "register_tool")


@dataclass
class _Function:
    """What one function's own body holds: a nested function, lambda or class
    runs elsewhere and is not part of it."""

    node: ast.FunctionDef | ast.AsyncFunctionDef
    name: str
    complexity: int = 1
    awaits: bool = False
    awaited: set[int] = field(default_factory=set)
    db_calls: list[ast.Call] = field(default_factory=list)

    def take(self, node: ast.AST) -> None:
        if isinstance(node, _BRANCH_NODES):
            self.complexity += 1
        elif isinstance(node, ast.BoolOp):
            self.complexity += len(node.values) - 1
        elif isinstance(node, ast.comprehension):
            self.complexity += 1 + len(node.ifs)
        if isinstance(node, ast.Call):
            self._take_call(node)
        elif isinstance(node, ast.Await):
            self.awaits = True
            self.awaited.add(id(node.value))  # an async driver's call
        elif isinstance(node, ast.AsyncWith):
            self.awaits = True
            self.awaited.update(id(i.context_expr) for i in node.items)  # `async with db.execute(...)`
        elif isinstance(node, ast.AsyncFor):
            self.awaits = True

    def _take_call(self, node: ast.Call) -> None:
        if isinstance(node.func, ast.Attribute) and node.func.attr in _DB_API_CALLS:
            self.db_calls.append(node)
        elif _called_name(node) in _COROUTINE_CONSUMERS:
            self.awaited.update(id(a) for a in node.args)

    def findings(self, path: str) -> Iterator[tuple[str, Entry]]:
        entry = Entry(path, self.node.lineno, self.name)
        if self.complexity > COMPLEXITY_LIMIT:
            yield "functions_over_complexity_50", Entry(
                path, self.node.lineno, self.name, f"complexity {self.complexity}")
        if not isinstance(self.node, ast.AsyncFunctionDef):
            return
        inline = [call for call in self.db_calls if id(call) not in self.awaited]
        if inline:
            first = min(inline, key=lambda call: call.lineno)
            yield "async_inline_db_calls", Entry(
                path, first.lineno, self.name, f"calls {_called_name(first)}() on the loop")
        if not self.awaits and any(_is_tool_registration(d) for d in self.node.decorator_list):
            yield "async_tools_never_await", entry


#: Nodes with nothing below them that any count asks about.
_LEAVES = (ast.Name, ast.Constant, ast.expr_context, ast.operator, ast.boolop, ast.unaryop,
           ast.cmpop, ast.alias, ast.Pass, ast.Global, ast.Nonlocal)


def _children(node: ast.AST) -> Iterator[ast.AST]:
    for name in node._fields:
        value = getattr(node, name, None)
        if isinstance(value, list):
            for item in value:
                if isinstance(item, ast.AST) and not isinstance(item, _LEAVES):
                    yield item
        elif isinstance(value, ast.AST) and not isinstance(value, _LEAVES):
            yield value


def _below(node: ast.AST) -> list[ast.AST]:
    """*node* and everything below it but the leaves: ``ast.walk`` in half the time."""
    nodes = [node]
    for one in nodes:  # it grows as it is read
        nodes.extend(_children(one))
    return nodes


def product_entries(path: str, tree: ast.Module) -> dict[str, list[Entry]]:
    """Every kind a product file is read for on its own, in one walk."""
    found: dict[str, list[Entry]] = defaultdict(list)
    functions: list[_Function] = []
    # node, the function whose own body holds it, and the name around it.
    stack: list[tuple[ast.AST, _Function | None, str]] = [(c, None, "") for c in _children(tree)]
    while stack:
        node, owner, scope = stack.pop()
        if isinstance(node, _FUNCTIONS):
            scope = f"{scope}.{node.name}" if scope else node.name
            owner = _Function(node, scope)
            functions.append(owner)
        elif isinstance(node, ast.ClassDef):
            scope = f"{scope}.{node.name}" if scope else node.name
            owner = None
        elif isinstance(node, ast.Lambda):
            owner = None
        elif owner is not None:
            owner.take(node)
        if isinstance(node, ast.ExceptHandler) and _is_blind(node):
            entry = Entry(path, node.lineno, scope or "the module's own code")
            found["blind_except"].append(entry)
            if _is_silent(node):
                found["silent_except"].append(entry)
        stack.extend([(child, owner, scope) for child in _children(node)])
    for function in functions:
        for kind, entry in function.findings(path):
            found[kind].append(entry)
    return found


# ── test files ──────────────────────────────────────────────────────────────

_SHORT_SLEEP_S = 2.0
_ASSERT_WINDOW = 3


def _short_sleep(node: ast.AST) -> bool:
    call = node.value if isinstance(node, ast.Expr) else None
    if isinstance(call, ast.Await):
        call = call.value
    if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)):
        return False
    if call.func.attr != "sleep" or not call.args:
        return False
    arg = call.args[0]
    return (
        isinstance(arg, ast.Constant)
        and isinstance(arg.value, (int, float))
        and 0 < float(arg.value) < _SHORT_SLEEP_S
    )


def sleep_then_assert(path: str, tree: ast.Module) -> list[Entry]:
    found: list[Entry] = []
    stack: list[tuple[ast.AST, str]] = [(tree, "")]
    while stack:
        node, scope = stack.pop()
        if isinstance(node, (*_FUNCTIONS, ast.ClassDef)):
            scope = f"{scope}.{node.name}" if scope else node.name
        body = getattr(node, "body", None)
        if isinstance(body, list):
            for i, stmt in enumerate(body):
                if _short_sleep(stmt) and any(
                    isinstance(nxt, ast.Assert) for nxt in body[i + 1 : i + 1 + _ASSERT_WINDOW]
                ):
                    found.append(Entry(path, stmt.lineno, scope or "the module's own code"))
        stack.extend([(child, scope) for child in _children(node)])
    return sorted(found)


def _kazma_aliases(nodes: Iterable[ast.AST]) -> set[str]:
    """Names bound by importing from a Kazma package."""
    out: set[str] = set()
    for node in nodes:
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("kazma_"):
            out.update(a.asname or a.name for a in node.names)
        elif isinstance(node, ast.Import):
            out.update(
                a.asname or a.name.split(".")[0]
                for a in node.names
                if a.name.startswith("kazma_")
            )
    return out


def _outermost_functions(tree: ast.Module) -> Iterator[ast.AST]:
    """Every function, methods included, that is not inside another."""
    stack: list[ast.AST] = [tree]
    while stack:
        node = stack.pop()
        if isinstance(node, _FUNCTIONS):
            yield node
        elif not isinstance(node, ast.expr):
            stack.extend(ast.iter_child_nodes(node))


def bare_module_attr_assignments(path: str, tree: ast.Module) -> list[Entry]:
    """``alias.attr = value`` on something imported from Kazma, inside a test."""
    found: set[Entry] = set()
    module_level = _kazma_aliases(tree.body)
    for fn in _outermost_functions(tree):  # a nested one is in its outer one's walk
        nodes = _below(fn)
        aliases = module_level | _kazma_aliases(nodes)
        for node in nodes:
            if not isinstance(node, ast.Assign):
                continue
            for tgt in node.targets:
                if (
                    isinstance(tgt, ast.Attribute)
                    and isinstance(tgt.value, ast.Name)
                    and tgt.value.id in aliases
                ):
                    found.add(Entry(path, node.lineno, f"{tgt.value.id}.{tgt.attr}"))
    return sorted(found)


_LISTING_CALLS = frozenset({"listdir", "scandir", "walk", "glob", "iglob"})
_LISTING_METHODS = frozenset({"iterdir", "glob", "rglob"})


def _temp_root(node: ast.AST, names: set[str]) -> bool:
    """``gettempdir()``, a Path or str around it, its resolve(), or a name bound to one."""
    if isinstance(node, ast.Name):
        return node.id in names
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    callee = _called_name(node)
    if callee == "gettempdir":
        return True
    if isinstance(func, ast.Attribute) and callee in ("resolve", "absolute"):
        return _temp_root(func.value, names)
    return callee in ("Path", "PurePath", "str") and bool(node.args) and _temp_root(node.args[0], names)


def _names_or_lists_temp(node: ast.AST, names: set[str]) -> bool:
    if isinstance(node, ast.BinOp):
        return (isinstance(node.op, ast.Div) and _temp_root(node.left, names)
                and isinstance(node.right, ast.Constant) and isinstance(node.right.value, str))
    if not isinstance(node, ast.Call):
        return False
    callee = _called_name(node)
    if node.args and _temp_root(node.args[0], names):
        if callee in _LISTING_CALLS:
            return True
        if callee == "join" and any(
            isinstance(a, ast.Constant) and isinstance(a.value, str) for a in node.args[1:]
        ):
            return True
    return (isinstance(node.func, ast.Attribute) and callee in _LISTING_METHODS
            and _temp_root(node.func.value, names))


def shared_temp_names(path: str, tree: ast.Module) -> list[Entry]:
    """A fixed name under, or a listing of, the machine's temp directory."""
    found: set[Entry] = set()
    for scope in [tree, *(n for n in ast.walk(tree) if isinstance(n, _FUNCTIONS))]:
        nodes = _below(scope)
        names: set[str] = set()
        grew = True
        while grew:  # a = gettempdir(); b = Path(a) -- both are the temp root
            grew = False
            for node in nodes:
                if (isinstance(node, ast.Assign) and len(node.targets) == 1
                        and isinstance(node.targets[0], ast.Name)
                        and node.targets[0].id not in names and _temp_root(node.value, names)):
                    names.add(node.targets[0].id)
                    grew = True
        found.update(
            Entry(path, node.lineno, "the machine's temp directory")
            for node in nodes if _names_or_lists_temp(node, names)
        )
    return sorted(found)


#: ``name.attr =``: without it a file has no assignment to read for.
_ATTRIBUTE_ASSIGNED = re.compile(r"\w[ \t\\\n)]*\.[ \t\\\n]*\w+[ \t\\\n)]*=(?!=)")


def test_entries(path: str, text: str) -> dict[str, list[Entry]]:
    scans = {}
    if "sleep" in text and "assert" in text:
        scans["sleep_then_assert"] = sleep_then_assert
    if "kazma_" in text and _ATTRIBUTE_ASSIGNED.search(text):
        scans["bare_module_attr_assignments"] = bare_module_attr_assignments
    if "gettempdir" in text:  # every finding starts at that call
        scans["shared_temp_names"] = shared_temp_names
    tree = tree_of(text) if scans else None
    return {} if tree is None else {kind: scan(path, tree) for kind, scan in scans.items()}


test_entries.__test__ = False  # a scan, not a test


# ── the two kinds that need every file at once ──────────────────────────────

_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_PATCH_TARGET = re.compile(
    r"""(?:setattr|patch)\(\s*['"]((?:kazma_[a-z_]+)(?:\.[A-Za-z_][A-Za-z0-9_]*)+)['"]"""
)


@dataclass
class FileFacts:
    """What one file adds to the counts."""

    entries: dict[str, list[Entry]] = field(default_factory=dict)
    #: Public, undecorated top-level functions and classes: name -> line.
    public: list[tuple[str, int]] = field(default_factory=list)
    #: Module-level ``from a.b import name``: ("a.b.name", line).
    imports: list[tuple[str, int]] = field(default_factory=list)
    #: ``a.b.name`` a test patches.
    patched: frozenset[str] = frozenset()


def facts_of(path: str, text: str) -> FileFacts:
    """Decorated definitions are not counted as public symbols: routes, tool
    registrations and CLI commands are reached through their decorator."""
    if is_test_path(path):
        if not path.endswith(".py"):
            return FileFacts()
        return FileFacts(test_entries(path, text), patched=frozenset(_PATCH_TARGET.findall(text)))
    if not is_product(path):
        return FileFacts()
    tree = tree_of(text)
    if tree is None:
        return FileFacts()
    facts = FileFacts(product_entries(path, tree))
    for node in tree.body:
        if (isinstance(node, (*_FUNCTIONS, ast.ClassDef))
                and not node.name.startswith("_") and not node.decorator_list):
            facts.public.append((node.name, node.lineno))
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            facts.imports += [(f"{node.module}.{alias.name}", node.lineno) for alias in node.names]
    return facts


def is_product(path: str) -> bool:
    return path.startswith("kazma-") and path.endswith(".py") and not is_test_path(path)


def _words_kept(texts: dict[str, str], names: set[str]) -> dict[str, set[str]]:
    """Which files outside the tests hold each of *names* as a whole word."""
    seen_in: dict[str, set[str]] = defaultdict(set)
    for path, text in texts.items():
        if not is_test_path(path):
            for name in names.intersection(_IDENT.findall(text)):
                seen_in[name].add(path)
    return seen_in


def _joined(facts: dict[str, FileFacts], seen_in: dict[str, set[str]]) -> dict[str, list[Entry]]:
    found: dict[str, list[Entry]] = {kind: [] for kind in KINDS}
    patched_by: dict[str, list[str]] = defaultdict(list)
    for path, one in facts.items():
        for kind, entries in one.entries.items():
            found[kind] += entries
        for target in one.patched:
            patched_by[target].append(path)
    for path, one in facts.items():
        found["module_local_public_symbols"] += [
            Entry(path, line, name) for name, line in one.public
            if not seen_in.get(name, set()) - {path}
        ]
        found["patched_value_imports"] += [
            Entry(path, line, name, f"patched by {min(patched_by[name])}")
            for name, line in one.imports if name in patched_by
        ]
    return {kind: sorted(entries) for kind, entries in found.items()}


@contextlib.contextmanager
def _no_cycle_collection() -> Iterator[None]:
    """A syntax tree has no cycles: looking for them in millions of nodes is
    a third of the scan's time and frees nothing."""
    was_on = gc.isenabled()
    gc.disable()
    try:
        yield
    finally:
        if was_on:
            gc.enable()


@dataclass
class Scan:
    """The debt of the files as they are, and as they were before a change."""

    now: dict[str, list[Entry]]
    #: None when there is nothing to compare with.
    before: dict[str, list[Entry]] | None = None
    #: Public names that had a mention outside their file before: name -> files.
    lost_callers: dict[str, set[str]] = field(default_factory=dict)


def scan(texts: dict[str, str], old_texts: dict[str, str | None] | None = None) -> Scan:
    """The debt in *texts*. *old_texts* holds what the changed files were
    (None: the file did not exist), and gives the debt before the change."""
    with _no_cycle_collection():
        facts = {path: facts_of(path, text) for path, text in texts.items()}
        old_facts = None
        names = {name for one in facts.values() for name, _line in one.public}
        if old_texts is not None:
            old_facts = {path: one for path, one in facts.items() if path not in old_texts}
            old_facts |= {path: facts_of(path, text) for path, text in old_texts.items() if text is not None}
            names |= {name for one in old_facts.values() for name, _line in one.public}
        seen_in = _words_kept(texts, names)
        now = _joined(facts, seen_in)
        if old_texts is None or old_facts is None:
            return Scan(now)
        old_seen = _words_kept({p: t for p, t in old_texts.items() if t is not None}, names)
        before_in = {
            name: {p for p in seen_in.get(name, set()) if p not in old_texts} | old_seen.get(name, set())
            for name in names
        }
        return Scan(now, _joined(old_facts, before_in), before_in)


# ── what a change added ─────────────────────────────────────────────────────

def added(now: list[Entry], before: list[Entry], new_lines: dict[str, set[int]] | None = None) -> list[Entry]:
    """The entries of *now* that *before* did not have.

    An entry is known by its file and its name, not its line. One that moved to
    another file is not new. Where a function had two and has three, the one on
    a line the change wrote is the new one.
    """
    extra = Counter((e.path, e.what) for e in now)
    extra.subtract(Counter((e.path, e.what) for e in before))
    gone = Counter()
    for (_path, what), n in extra.items():
        if n < 0:
            gone[what.rpartition(".")[2]] -= n
    found: list[Entry] = []
    for (path, what), n in sorted(extra.items()):
        moved = min(max(n, 0), gone[what.rpartition(".")[2]])
        gone[what.rpartition(".")[2]] -= moved
        n -= moved
        if n <= 0:
            continue
        written = (new_lines or {}).get(path, set())
        same = [e for e in now if (e.path, e.what) == (path, what)]
        same.sort(key=lambda e: (e.line not in written, -e.line))
        found += sorted(same[:n])
    return found


def verdict(kind: str, scanned: Scan, limit: int, *, fix: str, base: str = "",
            on_main: bool = False, new_lines: dict[str, set[int]] | None = None) -> tuple[str, str]:
    """``(failure, note)`` for one kind, either of them empty.

    * More than the merge base: this change's fault, and its entries are named.
    * More than the limit without a merge base to ask: the count is all there is.
    * More than the limit, and the merge base had it too: main's fault. Main's
      own run fails; a branch that added nothing is told and passes.
    * Below the limit: passes, with the command that lowers the limit.
    """
    count = len(scanned.now[kind])
    if scanned.before is not None:
        old = len(scanned.before[kind])
        if count > old:
            entries = added(scanned.now[kind], scanned.before[kind], new_lines)
            lines = [f"{e}{_why_lonely(kind, e, scanned)}" for e in entries]
            return (f"{kind} went UP by {count - old}, from {old} at {base} to {count}. This change added:\n    "
                    + "\n    ".join(lines) + f"\n  Fix: {fix}"), ""
        if count > limit and not on_main:
            return "", (f"{kind} is {count}, over its limit of {limit}, and {base} already had {old}: "
                        "this change did not add it. Main's own run fails until it is fixed there.")
    if count > limit:
        where = (f"{base} already had {len(scanned.before[kind])}" if scanned.before is not None else
                 "there is no merge base with main here to name the new entries from (git fetch origin main)")
        return f"{kind} went UP: {count}, over its limit of {limit}; {where}.\n  Fix: {fix}", ""
    if count < limit:
        return "", f"{kind} went DOWN to {count} (the limit is {limit}). Lower the limit: {LOWER_COMMAND}"
    return "", ""


def _why_lonely(kind: str, entry: Entry, scanned: Scan) -> str:
    if kind != "module_local_public_symbols":
        return ""
    had = sorted(scanned.lost_callers.get(entry.what, set()) - {entry.path})
    return f" (its last mention outside its file was in {', '.join(had[:3])})" if had else ""


# ── the limits ──────────────────────────────────────────────────────────────

def read_limits() -> dict[str, int]:
    return json.loads((REPO_ROOT / LIMITS_NAME).read_text(encoding="utf-8"))


def lowered(limits: dict[str, int], counts: dict[str, int]) -> dict[str, int]:
    """*limits* brought down to *counts*, and never up."""
    return {kind: min(limit, counts.get(kind, limit)) for kind, limit in limits.items()}


def raised(limits: dict[str, int], old: dict[str, int] | None) -> list[str]:
    """Each limit that is above what it was, in words."""
    return [f"{kind}: {old[kind]} to {limits[kind]}"
            for kind in limits if old and kind in old and limits[kind] > old[kind]]


# ── the repository ──────────────────────────────────────────────────────────

#: Shell scripts are callers too: setup.ps1 and setup.sh call
#: kazma_cli.update.extras_in_this_environment by name.
PATTERNS = ("*.py", "*.yaml", "*.yml", "*.toml", "*.json", "*.ps1", "*.sh")


def _git(*args: str, stdin: bytes | None = None) -> bytes:
    return subprocess.run(["git", *args], cwd=REPO_ROOT, input=stdin, capture_output=True, check=True).stdout


def _text(raw: bytes) -> str:
    return raw.decode("utf-8", errors="replace").replace("\r\n", "\n")


def tracked(patterns: Iterable[str]) -> dict[str, str]:
    """The working tree's files. A new file counts before it is committed:
    a tracked-only listing let a local run pass that CI then failed."""
    names = _git("ls-files", "-z", "--cached", "--others", "--exclude-standard", *patterns).decode("utf-8").split("\0")

    def read(name: str) -> str | None:
        try:
            return _text((REPO_ROOT / name).read_bytes())
        except (FileNotFoundError, IsADirectoryError):
            return None  # deleted, and not staged yet

    wanted = sorted({name for name in names if name})
    with ThreadPoolExecutor(max_workers=4) as pool:  # the reads wait on the disk
        return {name: text for name, text in zip(wanted, pool.map(read, wanted)) if text is not None}


@dataclass(frozen=True)
class Base:
    commit: str
    #: The run is main's own, compared with the commit before it.
    on_main: bool

    def __str__(self) -> str:
        return f"{'the previous main' if self.on_main else 'the merge base with main'} ({self.commit[:9]})"


def find_base() -> Base | None:
    """What this tree is compared with, or None in a checkout without main."""
    target = os.environ.get("GITHUB_BASE_REF", "").strip()
    for ref in (*([f"origin/{target}"] if target else []), "origin/main", "main"):
        try:
            head = _git("rev-parse", "HEAD").decode().strip()
            start = _git("merge-base", ref, "HEAD").decode().strip()
            if start == head and not _git("status", "--porcelain").strip():
                return Base(_git("rev-parse", "HEAD^1").decode().strip(), True)
            return Base(start, False)
        except (subprocess.CalledProcessError, FileNotFoundError):
            continue
    return None


def _old_texts(commit: str) -> dict[str, str | None]:
    """What each file that differs from *commit* was there."""
    names = _git("diff", "--name-only", "-z", "--no-renames", commit, "--", *PATTERNS).decode("utf-8").split("\0")
    names += _git("ls-files", "-z", "--others", "--exclude-standard", "--", *PATTERNS).decode("utf-8").split("\0")
    changed = sorted({name for name in names if name})
    out = _git("cat-file", "--batch", stdin="".join(f"{commit}:{n}\n" for n in changed).encode("utf-8"))
    texts: dict[str, str | None] = {}
    at = 0
    for name in changed:
        end = out.index(b"\n", at)
        header = out[at:end]
        at = end + 1
        if header.endswith(b" missing"):
            texts[name] = None
            continue
        size = int(header.rsplit(b" ", 1)[1])
        texts[name] = _text(out[at:at + size])
        at += size + 1
    return texts


_HUNK = re.compile(r"^@@ -\S+ \+(\d+)(?:,(\d+))? @@")


def _new_lines(commit: str) -> dict[str, set[int]]:
    """The lines this change wrote in each file git already knew."""
    lines: dict[str, set[int]] = defaultdict(set)
    path = ""
    for line in _git("-c", "core.quotePath=false", "diff", "-U0", "--no-renames", "--no-color", "--no-ext-diff",
                     "--dst-prefix=b/", commit, "--", "*.py").decode("utf-8", "replace").split("\n"):
        if line.startswith("+++ "):
            path = line[6:].rstrip("\t\r")
        elif (hunk := _HUNK.match(line)) and hunk.group(2) != "0":
            start = int(hunk.group(1))
            lines[path].update(range(start, start + int(hunk.group(2) or 1)))
    return lines


@dataclass
class Report:
    scan: Scan
    base: Base | None
    limits: dict[str, int]
    old_limits: dict[str, int] | None
    new_lines: dict[str, set[int]]


@functools.cache
def report() -> Report:
    """This checkout's debt, read once for every test of a run."""
    base = find_base()
    old_texts = _old_texts(base.commit) if base else None
    old_limits = None
    if base:
        with contextlib.suppress(subprocess.CalledProcessError):  # the file is newer than the base
            old_limits = json.loads(_git("show", f"{base.commit}:{LIMITS_NAME}"))
    return Report(
        scan(tracked(PATTERNS), old_texts), base, read_limits(), old_limits,
        _new_lines(base.commit) if base else {},
    )


def main(argv: list[str]) -> int:
    counts = {kind: len(entries) for kind, entries in scan(tracked(PATTERNS)).now.items()}
    limits = read_limits()
    if argv == ["--lower"]:
        new = lowered(limits, counts)
        (REPO_ROOT / LIMITS_NAME).write_text(json.dumps(new, indent=2) + "\n", encoding="utf-8", newline="\n")
        for kind in limits:
            if new[kind] != limits[kind]:
                print(f"{kind}: {limits[kind]} -> {new[kind]}")
        limits = new
    elif argv:
        print(__doc__)
        return 2
    for kind in limits:
        print(f"{kind}: {counts[kind]} (limit {limits[kind]})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
