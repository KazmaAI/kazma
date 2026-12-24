"""Which test functions read the checkout or a register: the rule checks a handoff runs.

A rule check fails when something new breaks a rule, wherever the new thing
is, so it is near no changed file. A file of tests often holds one beside
many ordinary tests: of the 6,695 test functions in the files that walk the
source, 827 do. The handoff (``prepush.py``) runs those functions, and CI runs
the files.

A test is selected by what it does, itself or through what it uses: a helper,
a fixture, a constant, a parametrize list, a function of another test module
or of a script. Names are followed through the module's syntax tree, not its
lines, so a decorator counts and a test written inside a string does not.
Where that cannot tell, the test is selected: one test too many costs a
second, and one too few a red pull request.

What it does not see. Names are matched, never run: a path put together in a
form not listed at ``DataFile`` and ``Scan._by_path`` (``python -m
scripts.x``, ``import_module``, a folder kept under an unusual name), and a
mark or a name given at run time, are missed. A miss is no unseen fault: the
merge queue, a push to main and the nightly run every test, so it costs a red
queue after a green pull request. Add a form here when a real test uses it, not
for completeness. ``tests/test_gate_scan.py`` runs scripts and compares the
files they open with what is found here.

Standard library only: CI's plan job runs this before it installs anything.
"""
from __future__ import annotations

import ast
import fnmatch
import functools
import hashlib
import json
import os
import re
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path

#: A word a text holds, and the pattern that must then match. The word first:
#: one pattern of them all took ten seconds over 2,500 files.
Signs = tuple[tuple[str, re.Pattern[str]], ...]


def _signs(*pairs: tuple[str, str]) -> Signs:
    return tuple((word, re.compile(pattern)) for word, pattern in pairs)


def shows(text: str, signs: Signs) -> bool:
    return any(word in text and pattern.search(text) for word, pattern in signs)


#: Text that reads the repository's own source. ``"git", "grep"`` is a test
#: that runs git grep over the checkout: tests/test_source_segment.py does, was
#: never in the plan, and main went red on 2026-12-09. The last two read a
#: product function's own source, and the app's whole table of routes.
SOURCE = _signs(
    ("ls-files", "ls-files"),
    ("_test_sources", "_test_sources"),
    ('"grep"', r'"git",\s*"grep"'),
    ('glob("test_', r'(?<!\w)glob\("test_'),
    (".rglob(", r'\b(?:REPO|ROOT|PACKAGE_ROOT)\b(?:\s*/\s*(?:\w+|"[^"\n]+"|\'[^\'\n]+\')){0,12}\s*\)?\.rglob\('),
    ("getsource", r"\bgetsource(?:lines|file)?\("),
    (".routes", r"\w\.routes\b(?!\s*[.(=\w])"),
)

#: A script named by its path (``scripts/x.py`` or ``"scripts" / "x.py"``).
#: tests/test_env_reference.py hands the scan to
#: scripts/generate_env_reference.py: main went red on 2026-12-05.
SCRIPT_REF = re.compile(r'scripts/([A-Za-z0-9_]+\.py)|"scripts"\s*/\s*"([A-Za-z0-9_]+\.py)"')

#: The registers of AGENTS.md's "Declare what you add" table (tools, stores,
#: routes, settings, alerts, sweeps, kinds of run, turn notes, chat commands, shipped defaults,
#: the interface's words, how a space's table moves, where a queued task's
#: space comes from, the Spaces cases).
REGISTERS = _signs(
    *((name, rf"\b{name}\b") for name in (
        "TOOL_TIERS", "TOOL_WRITES", "store_registry", "memory_stores", "KAZMA_PG_TABLES",
        "route_scopes", "settings_restore", "settings_scope", "settings_validation", "alert_catalog",
        "_MAINTENANCE_SWEEPS", "turn_notes", "config_defaults", "shipped_defaults", "TRANSLATIONS",
        "MOVE_RULES", "TENANT_TASKS", "ROW_NAMED_TASKS", "INSTALL_TASKS")),
    # Not by its name alone: most helpers only ask it whether the second lock is
    # armed, or for a connection, and chose every test that seeds a document.
    ("row_security", r"\brow_security\.(?!(?:py|_?armed|_?arm|begin_space|space_conninfo|_owner_conninfo)\b)\w"
                     r"|\brow_security(?: import\b| as\b|\s*,(?!\s*[\"']_armed\b))"),
    ("spaces", r"\bspaces(?:\.|\s+import\s+[^\n]{0,200}?\b)(?:features|tools)\b"),
    ("runs", r"\bruns(?:\.|\s+import\s+[^\n]{0,200}?\b)kinds\b"),
    ("space_cases", r"\b_\w*space_cases\b"),
    # The chat commands (``SAMPLES`` names each); its helpers only read a message.
    ("command_catalog", r"\bcommand_catalog(?:\.|\s+import\s+[^\n]{0,200}?\b)COMMANDS\b|\bcommand_catalog as\b"),
    ("website-pages.json", r"website-pages\.json"),
)

#: A name that is a table (``STORES``, ``_MAINTENANCE_SWEEPS``), as registers are.
_TABLE = re.compile(r"_*[A-Z][A-Z0-9_]*")
#: What names a module's own file.
_FILE_OF = frozenset({"__file__", "getfile", "getsourcefile"})
#: Calls that list a folder.
_WALKS = frozenset({"glob", "rglob", "iglob", "iterdir", "walk", "listdir", "scandir"})
_WALK_TEXT = re.compile(rf"\b(?:{'|'.join(sorted(_WALKS))})\(")
_COMPUTED = re.compile(r"/\s*[fF][\"']")
#: The line of an import; whatever it brings, its words hold the module's name.
_IMPORTED = re.compile(r"^[ \t]*(?:from[ \t]+\S+[ \t]+import[ \t]+(?:\([^)]*\)|[^\n]+)|import[ \t]+[^\n]+)", re.M)
_IDENTIFIER = re.compile(r"[A-Za-z_]\w*")
#: A Python file as a text has it that loads or starts it by its path: the end of a string.
_PYTHON_FILE = re.compile(r"""(?<![\w.-])(\w{1,200})\.py["']""")
#: An import inside a function, whose module a fixture may hand on by another name.
_IMPORTS_ONE = re.compile(r"\bimport[ \t]+(\w+)")
#: A Python file by a computed name: ``_load("page")`` with ``f"{name}.py"``.
_COMPUTED_PYTHON = re.compile(r"""\b[fF]["'][^"'\n]*\}\.py["']""")
#: Calls that start a script: what they use of it, no name in the text says.
_STARTS = frozenset({"run", "Popen", "call", "check_call", "check_output", "run_path", "run_module", "create_subprocess_exec"})
_LITERAL = re.compile(r"""["']([^"'\n]+)["']""")
_FIELD = re.compile(r"\{[^{}]*\}")


#: Parts that show a sign and read no rule, each with why. Only the part is
#: passed over: another in the same file still counts. For a costly mistake
#: only (this one chose 406 CI seconds of tests of what documents do).
NO_RULE: dict[str, dict[str, str]] = {
    "tests/test_document_failure_matrix.py": {
        "_source_of": "hands a function's text to a child process to run",
    },
}


def reads_a_register(text: str) -> bool:
    return shows(text, REGISTERS)


def names_file(name: str) -> Callable[[str], bool]:
    """Whether a text holds the file *name*'s own name (not a longer one's)."""
    base = Path(name).name
    pattern = re.compile(rf"(?<![\w.-]){re.escape(base)}(?![\w-])")
    return lambda text: base in text and pattern.search(text) is not None


class DataFile:
    """How a script's text says it reads the file *name*, which is no Python.

    A part that writes the file after its folder (``"set" / "x_1.json"``), or,
    where the script, or one it imports, writes the folder down (``ROOT /
    "tests" / "set"``), the file's own name or a name computed or matched that
    is of its shape (``f"x_{n}.json"``, ``"x_*.json"``). The same in a script of
    the file's own folder. Or the file beside another (``with_name("x.json")``)."""

    def __init__(self, name: str) -> None:
        *folder, self.base = name.split("/")
        self.folder, base = "/".join(folder), re.escape(self.base)
        step = r"""(?:/|["']\s*/\s*f?["'])"""
        above = re.escape(folder[-1]) + step if folder else r"""(?:ROOT|REPO)[A-Z_]{0,20}\s*/\s*["']"""
        # To the end of a string: a sentence that names the file does not read it.
        self._full = re.compile(rf"""(?<![\w.-]){above}{base}["']""")
        self._named = re.compile(rf"""["'/]{base}["']""")
        self._beside = re.compile(rf"""\bwith_name\(["']{base}["']\)""")
        self._last = folder[-1] if len(folder) > 1 else ""
        inside = rf"(?<![\w.-]){step.join(map(re.escape, folder[-2:]))}(?![\w.-])"
        self._inside, self._written = re.compile(inside), re.compile(inside + r"/?(?!\w)")

    def _shaped(self, text: str) -> bool:
        # ``f"{name}.json"`` alone is of every file's shape and says nothing.
        return any(len(shape) > len(Path(self.base).suffix) + 3 and fnmatch.fnmatchcase(self.base, shape)
                   for shape in (_FIELD.sub("*", literal) for literal in _LITERAL.findall(text)) if "*" in shape)

    def folder_in(self, text: str) -> bool:
        """Whether *text* writes the file's folder down, and stops there."""
        return bool(self._last) and self._last in text and self._written.search(text) is not None

    def readers(self, script: str, module: Module, folder_known: bool) -> set[str]:
        """The parts of *script* that read the file; *folder_known*: it, or a script it imports, writes the folder down."""
        folder_known = folder_known or Path(script).parent.as_posix() == self.folder
        beside = bool(self._last) and self._beside.search(module.text) is not None and self._inside.search(module.text) is not None
        return {part for part, text in module.sources.items() if self.base in text and (
                    self._full.search(text) or beside and self._beside.search(text) or folder_known and self._named.search(text))
                or folder_known and self._shaped(text)}


def _walk(node: ast.AST) -> list[ast.AST]:
    """*node* and all under it, in no order: ``ast.walk`` is most of the scan's time."""
    found, waiting = [], [node]
    while waiting:
        node = waiting.pop()
        found.append(node)
        for value in node.__dict__.values():
            if isinstance(value, ast.AST):
                waiting.append(value)
            elif value.__class__ is list:
                waiting += [item for item in value if isinstance(item, ast.AST)]
    return found


def _names(nodes: list[ast.AST]) -> set[str]:
    """Every name *nodes* use, fixtures (arguments) and quoted names included."""
    found = set()
    for n in nodes:
        kind = n.__class__
        if kind is ast.Name:
            found.add(n.id)
        elif kind is ast.Attribute:
            found.add(n.attr)
        elif kind is ast.arg:
            found.add(n.arg)
        elif kind is ast.Constant and n.value.__class__ is str and _IDENTIFIER.fullmatch(n.value):
            found.add(n.value)
    return found


def _targets(node: ast.AST) -> set[str]:
    return {n.id for n in _walk(node) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}


_DEFS = (ast.FunctionDef, ast.AsyncFunctionDef)
#: What pytest collects (``python_functions`` in pyproject.toml): not ``tests_own``, a helper.
_TEST = "test_"


def _is_autouse(node: ast.AST) -> bool:
    return any(isinstance(k, ast.keyword) and k.arg == "autouse" for d in getattr(node, "decorator_list", ())
               for k in ast.walk(d))


def _is_test_class(node: ast.ClassDef) -> bool:
    return node.name.startswith("Test") or any("TestCase" in _names(_walk(b)) for b in node.bases)


def _carrying(tree: ast.Module, mark: str) -> tuple[set[str], set[str]]:
    """The ids of a module's tests, and of those pytest gives *mark*: ``*`` for
    ``pytestmark``, ``test_x[...]`` where cases of a parametrize list have it.
    A hint: a mark given by a hook is not seen."""
    other: set[str] = set()
    # ``from pytest import mark as m``.
    marks = {"mark"} | {a.asname for n in tree.body if isinstance(n, ast.ImportFrom) and n.module == "pytest"
                        for a in n.names if a.name == "mark" and a.asname}

    def is_mark(n: ast.AST) -> bool:
        return (isinstance(n, ast.Name) and n.id in other) or (
            isinstance(n, ast.Attribute) and n.attr == mark and (getattr(n.value, "attr", "") == "mark" or getattr(n.value, "id", "") in marks))

    def says(nodes: Iterable[ast.AST]) -> bool:
        return any(is_mark(n) for node in nodes for n in _walk(node))

    def given(body: list[ast.stmt]) -> bool:
        for n in body:
            if isinstance(n, (ast.Assign, ast.AnnAssign, ast.AugAssign)) and "pytestmark" in _targets(n):
                under = _walk(n)
                # ``MARK if ... else []``: some systems have it, and that is not every one.
                maybe = {id(part) for each in under if isinstance(each, ast.IfExp)
                         for branch in (each.body, each.orelse) for part in _walk(branch)}
                if any(is_mark(part) and id(part) not in maybe for part in under):
                    return True
        return False

    # ``slow = pytest.mark.slow``, used as ``@slow``.
    other |= {name for n in tree.body if isinstance(n, ast.Assign) and is_mark(n.value) for name in _targets(n)}
    tests, found = set(), {"*"} if given(tree.body) else set()

    def add(test: str, decorators: list[ast.AST], above: bool) -> None:
        tests.add(test)
        if above or any(is_mark(d.func if isinstance(d, ast.Call) else d) for d in decorators):
            found.add(test)
        elif says(decorators):
            found.add(test + "[...]")

    for node in _flat(tree.body):
        if isinstance(node, _DEFS) and node.name.startswith(_TEST):
            add(node.name, node.decorator_list, "*" in found)
        elif isinstance(node, ast.ClassDef) and _is_test_class(node):
            above = "*" in found or given(node.body) or says(node.decorator_list)
            bases = {getattr(b, "attr", getattr(b, "id", "")) for b in node.bases} - {"object"}
            if bases and above:
                found.add(node.name)  # Module holds such a class as one test
            if bases - {"TestCase"}:
                tests.add(node.name)  # what its base brings
            for member in node.body:
                if isinstance(member, _DEFS) and member.name.startswith(_TEST):
                    add(f"{node.name}::{member.name}", member.decorator_list, above)
        elif isinstance(node, ast.ImportFrom) and "*" not in found:
            tests |= {a.asname or a.name for a in node.names if (a.asname or a.name).startswith((_TEST, "Test", "*"))}
    return tests, found


def marked(text: str, mark: str) -> tuple[set[str], set[str]]:
    """:func:`_carrying` of a file's text. Nothing of one this Python cannot read."""
    try:
        return _carrying(ast.parse(text), mark)
    except (SyntaxError, ValueError, RecursionError):
        return set(), set()


def _flat(body: list[ast.stmt]) -> Iterator[ast.stmt]:
    """Top-level statements, with those a module defines under an ``if`` or a ``try``."""
    for node in body:
        yield node
        for field in ("body", "orelse", "finalbody"):
            if isinstance(node, (ast.If, ast.Try, ast.With)):
                yield from _flat([n for n in getattr(node, field, []) if isinstance(n, (*_DEFS, ast.ClassDef, ast.Import, ast.ImportFrom))])


def _span(node: ast.AST) -> tuple[int, int]:
    return min([node.lineno, *(d.lineno for d in getattr(node, "decorator_list", ()))]) - 1, node.end_lineno


def _value(kept: list) -> Value:
    return kept[0], set(kept[1]), set(kept[2])


def _scanned(module: str) -> bool:
    """Whether an import can bring a test's or a script's module. The product
    has modules of the same names: ``kazma_core.db.row_security`` is not
    ``scripts/row_security.py``."""
    top, dot, _ = module.partition(".")
    return not dot or top in ("tests", "scripts") or top.endswith("_tests")


def _imports(body: list[ast.stmt]) -> Iterator[ast.Import | ast.ImportFrom]:
    """Every import, those inside a test as well: each binds a name."""
    for node in body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            yield node
        for field in ("body", "orelse", "finalbody"):
            yield from _imports(getattr(node, field, None) or [])
        for handler in getattr(node, "handlers", ()):
            yield from _imports(handler.body)


class Module:
    """One module's named parts, its tests, and what it imports. Its tree is
    read once and let go: all of them together took more than a gigabyte."""

    def __init__(self, text: str, tops: tuple[str, ...]) -> None:
        self.text = text
        tree = ast.parse(text)
        #: A part is a function, a class's member (``TestA.member``), or a
        #: constant with every statement that fills it. The names each uses...
        self.uses: dict[str, set[str]] = {}
        #: ...and its lines, decorators included.
        self.lines: dict[str, list[tuple[int, int]]] = {}
        #: A test's pytest id in this file, to the parts it is made of.
        self.tests: dict[str, set[str]] = {}
        #: Tests marked ``slow``: no run of ``fast_test.py`` takes them, whole files included.
        self.slow: set[str] = _carrying(tree, "slow")[1]
        #: Parts every test runs: ``pytestmark``, an autouse fixture.
        self.every: set[str] = set()
        #: The same of one class.
        self.of_class: dict[str, set[str]] = {}
        #: ``from m import a as b``: (m, a, b). ``*`` is a name like another.
        self.imported: list[tuple[str, str, str]] = []
        #: ``import m as x``: x to m.
        self.modules: dict[str, str] = {}
        #: Names an import of a register binds.
        self.registers: set[str] = set()
        self._parts: dict[str, list[ast.AST]] = {}
        for node in _flat(tree.body):
            self._add(node)
        for node in _imports(tree.body):
            self._import(node)

        parts, self._parts = self._parts, {}
        nodes = {name: [n for node in each for n in _walk(node)] for name, each in parts.items()}
        self.uses = {name: _names(each) for name, each in nodes.items()}
        self.lines = {name: [_span(node) for node in each] for name, each in parts.items()}
        #: How a name can come to hold a folder, and the calls that list one (:class:`_Steps`).
        self.steps = _Steps(nodes, tops)

    @functools.cached_property
    def sources(self) -> dict[str, str]:
        """Each part's own text."""
        lines = self.text.splitlines(keepends=True)
        return {name: "".join("".join(lines[start:end]) for start, end in spans) for name, spans in self.lines.items()}

    #: What the cache keeps of a module, beside its steps: all but the text.
    _KEPT = ("uses", "lines", "tests", "slow", "every", "of_class", "imported", "modules", "registers")

    def kept(self) -> dict:
        return {**{name: getattr(self, name) for name in self._KEPT}, "steps": vars(self.steps)}

    @classmethod
    def from_kept(cls, text: str, data: dict) -> Module:
        module = cls.__new__(cls)
        module.text = text
        for name in ("lines", "imported", "modules"):
            setattr(module, name, data[name])
        for name in ("slow", "every", "registers"):
            setattr(module, name, set(data[name]))
        for name in ("uses", "tests", "of_class"):
            setattr(module, name, {key: set(value) for key, value in data[name].items()})
        steps = data["steps"]
        module.steps = _Steps.__new__(_Steps)
        module.steps.params = steps["params"]
        module.steps.walks = {name: [_value(v) for v in values] for name, values in steps["walks"].items()}
        module.steps.steps = [(name, (_value(value), where, set(targets))) for name, (value, where, targets) in steps["steps"]]
        return module

    def _import(self, node: ast.Import | ast.ImportFrom) -> None:
        ours = isinstance(node, ast.Import) or node.level > 0 or _scanned(node.module or "")
        for alias in node.names:
            if isinstance(node, ast.ImportFrom):
                here = alias.asname or alias.name
                if ours:
                    self.imported.append(((node.module or "").rsplit(".", 1)[-1], alias.name, here))
                    self.modules[here] = alias.name
                # A register's own module hands its table out by any name
                # (``settings_validation._rules()``). A module of Spaces cases
                # is a test's helper: its tables are the register, its makers not.
                bound = f"{alias.name} as {alias.asname}" if alias.asname else alias.name
                if reads_a_register(f"from {node.module} import {bound}") and (
                        _TABLE.fullmatch(alias.name) or "space_cases" not in (node.module or "")):
                    self.registers.add(here)
            else:
                here = alias.asname or alias.name.rsplit(".", 1)[-1]
                if _scanned(alias.name):
                    self.modules[here] = alias.name.rsplit(".", 1)[-1]
                if reads_a_register(alias.name):
                    self.registers.add(here)

    def _add(self, node: ast.stmt) -> None:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            return
        if isinstance(node, _DEFS):
            self._parts.setdefault(node.name, []).append(node)
            if node.name.startswith(_TEST):
                self.tests[node.name] = {node.name}
            if _is_autouse(node):
                self.every.add(node.name)
        elif isinstance(node, ast.ClassDef):
            self._add_class(node)
        else:
            names = _targets(node) | {n.value.id for n in ast.walk(node) if isinstance(n, (ast.Attribute, ast.Subscript))
                                      and isinstance(n.value, ast.Name) and isinstance(node, (ast.Expr, ast.For, ast.With, ast.If, ast.Try))}
            for name in names:
                self._parts.setdefault(name, []).append(node)
            if "pytestmark" in names:
                self.every.add("pytestmark")

    def _add_class(self, node: ast.ClassDef) -> None:
        bases = [b for b in node.bases if not (isinstance(b, ast.Name) and b.id == "object")]
        test = _is_test_class(node)
        if bases or not test:
            # What a base brings cannot be told apart here: the class is one part.
            self._parts.setdefault(node.name, []).append(node)
            if test:
                self.tests[node.name] = {node.name}
            return
        self.of_class[node.name] = set()
        for member in node.body:
            names = {member.name} if isinstance(member, (*_DEFS, ast.ClassDef)) else _targets(member)
            for name in names:
                part = f"{node.name}.{name}"
                self._parts.setdefault(part, []).append(member)
                if isinstance(member, _DEFS) and name.startswith(_TEST):
                    self.tests[f"{node.name}::{name}"] = {part}
                if name.startswith(("setup", "teardown")) or name == "pytestmark" or _is_autouse(member):
                    self.of_class[node.name].add(part)
        for decorator in node.decorator_list:
            part = f"{node.name}.@"
            self._parts.setdefault(part, []).append(decorator)
            self.of_class[node.name].add(part)

    def close(self, found: set[str], known: set[str], but: Iterable[str] = ()) -> set[str]:
        """*found*, and every part (none of *but*) that uses one of them or a *known* name."""
        found = set(found)
        if not found and not known:
            return found
        names = known | {part.rsplit(".", 1)[-1] for part in found}
        while True:
            more = {part for part, used in self.uses.items() if part not in found and part not in but and used & names}
            if not more:
                return found
            found |= more
            names |= {part.rsplit(".", 1)[-1] for part in more}

    def below(self, part: str) -> set[str]:
        """*part*, and every part of the module it uses, itself or through another."""
        parts: dict[str, set[str]] = {}
        for other in self.uses:
            parts.setdefault(other.rsplit(".", 1)[-1], set()).add(other)
        waiting, seen = [part], {part}
        while waiting:
            more = set().union(*(parts[name] for name in self.uses.get(waiting.pop(), set()) & parts.keys())) - seen
            seen |= more
            waiting += more
        return seen

    def names_below(self, part: str) -> set[str]:
        return set().union(*(self.uses.get(other, set()) for other in self.below(part)))

    def hit(self, found: set[str]) -> list[str]:
        """The ids of the tests made of a *found* part."""
        if "*" in self.slow:
            return []
        return sorted(test for test, parts in self.tests.items() if test not in self.slow and (
            parts & found or found & self.every or found & self.of_class.get(test.partition("::")[0], set())))


class Cache:
    """What was found in a module, by the hash of its text and of this file.

    A scan reads 1,500 modules and an edit changes one of them. Nothing here
    is trusted beyond its key: a file that cannot be read is an empty cache."""

    #: Entries kept beside this run's own: the other checkouts' versions.
    MOST = 4000

    def __init__(self, path: Path | None, tops: tuple[str, ...]) -> None:
        self.path, self._salt = path, Path(__file__).read_bytes() + repr(tops).encode()
        self._salt = hashlib.sha256(self._salt).digest()
        self.new = 0
        self.used: dict[str, dict | None] = {}
        try:
            data = json.loads(path.read_text(encoding="utf-8")) if path else {}
            self.old = data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            self.old = {}

    def module(self, text: str, tops: tuple[str, ...]) -> Module | None:
        key = hashlib.sha256(self._salt + text.encode("utf-8", "surrogatepass")).hexdigest()
        if key in self.old:
            data = self.used[key] = self.old[key]
            try:
                return Module.from_kept(text, data) if data else None
            except (KeyError, TypeError, ValueError, IndexError):
                pass
        module = parse(text, tops)
        self.used[key] = module.kept() if module else None
        self.new += 1
        return module

    def save(self) -> None:
        if not self.path or not self.new:
            return
        others = {key: value for key, value in self.old.items() if key not in self.used}
        kept = dict(list(others.items())[-max(0, self.MOST - len(self.used)):]) if len(self.used) < self.MOST else {}
        temp = self.path.with_suffix(f".{os.getpid()}.tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temp.write_text(json.dumps({**kept, **self.used}, default=sorted, separators=(",", ":")), encoding="utf-8")
            temp.replace(self.path)
        except OSError:
            temp.unlink(missing_ok=True)


def parse(text: str, tops: tuple[str, ...]) -> Module | None:
    """None: Python this interpreter cannot read. Its file is run whole."""
    try:
        return Module(text, tops)
    except (SyntaxError, ValueError, RecursionError):
        return None


#: Whether a value holds a folder outright; else the names and the attributes that might.
Value = tuple[bool, set[str], set[str]]


class _Steps:
    """How the names of a module come to hold a folder of the checkout.

    A folder comes from ``__file__``, ``inspect.getfile`` or a path written from the checkout's top,
    and goes on through assignments, loops, returns, defaults and the arguments
    of the module's own functions."""

    def __init__(self, parts: dict[str, list[ast.AST]], tops: tuple[str, ...]) -> None:
        #: The parameters of the module's own functions (a part's first node, ``_walk`` gives, is itself).
        self.params = {name: [a.arg for a in (*nodes[0].args.posonlyargs, *nodes[0].args.args)]
                       for name, nodes in parts.items() if isinstance(nodes[0], _DEFS)}
        #: The calls that list a folder or read one by a computed name, by the part that makes them.
        self.walks: dict[str, list[Value]] = {}
        self._tops = tops
        self.steps = [(name, step) for name, nodes in parts.items() for step in self._of(name, nodes)]
        del self._tops

    def _value(self, node: ast.AST) -> Value:
        names, attrs, sure = set(), set(), False
        for n in _walk(node):
            kind = n.__class__
            if kind is ast.Name:
                names.add(n.id)
            elif kind is ast.Attribute:
                attrs.add(n.attr)
            elif kind is ast.Constant and n.value.__class__ is str and n.value.startswith(self._tops):
                sure = True
        return sure or not _FILE_OF.isdisjoint(names) or not _FILE_OF.isdisjoint(attrs), names, attrs

    def _of(self, name: str, nodes: list[ast.AST]) -> Iterator[tuple[Value, str, set[str]]]:
        """(a value, the function its names live in, the names it gives) for each way on."""
        for n in nodes:
            if isinstance(n, (ast.Assign, ast.AnnAssign, ast.AugAssign, ast.NamedExpr)):
                if n.value is not None:
                    targets = n.targets if isinstance(n, ast.Assign) else [n.target]
                    yield self._value(n.value), name, set().union(*map(_targets, targets))
            elif isinstance(n, (ast.For, ast.AsyncFor, ast.comprehension)):
                yield self._value(n.iter), name, _targets(n.target)
            elif isinstance(n, _DEFS):
                args = [*n.args.posonlyargs, *n.args.args]
                for arg, default in (*zip(args[len(args) - len(n.args.defaults):], n.args.defaults, strict=True),
                                     *zip(n.args.kwonlyargs, n.args.kw_defaults, strict=True)):
                    if default is not None:
                        yield self._value(default), name, {arg.arg}
            elif isinstance(n, (ast.Return, ast.Yield)):
                if n.value is not None and name in self.params:
                    yield self._value(n.value), "", {name.rsplit(".", 1)[-1]}
            elif isinstance(n, ast.BinOp):
                # ``ROOT / f"{name}.py"``: no text holds that file's name, so a change to it finds no test.
                if isinstance(n.op, ast.Div) and isinstance(n.right, ast.JoinedStr):
                    self.walks.setdefault(name, []).append(self._value(n.left))
            elif isinstance(n, ast.Call):
                called = n.func.attr if isinstance(n.func, ast.Attribute) else n.func.id if isinstance(n.func, ast.Name) else ""
                if called in _WALKS:
                    self.walks.setdefault(name, []).append(self._value(n))
                if called in self.params and isinstance(n.func, ast.Name):
                    for param, value in (*zip(self.params[called], n.args), *((k.arg, k.value) for k in n.keywords if k.arg)):
                        yield self._value(value), called, {param}

    def follow(self, given: set[str]) -> tuple[set[str], set[str]]:
        """The module's own names that hold a folder, some of them *given* by
        an import; and the parts that list one."""
        top = set(given)
        local: dict[str, set[str]] = {name: set() for name in self.params}

        def holds(value: Value, name: str) -> bool:
            sure, names, attrs = value
            return (sure or not local.get(name, set()).isdisjoint(names)
                    or not top.isdisjoint(names) or not top.isdisjoint(attrs))

        while True:
            before = len(top) + sum(map(len, local.values()))
            for name, (value, where, targets) in self.steps:
                if holds(value, name):
                    (local[where] if where in local else top).update(targets)
            if before == len(top) + sum(map(len, local.values())):
                return top, {name for name, values in self.walks.items() if any(holds(value, name) for value in values)}


def _named_files(changed: Iterable[str]) -> list[str]:
    return [path for path in changed if Path(path).name not in ("__init__.py", "conftest.py")]


def _worth_reading(texts: dict[str, str], tops: tuple[str, ...], changed: Iterable[str]) -> dict[str, str]:
    """The texts that can hold a rule check: those with a sign of one, and
    those that import from them, however many steps away. The rest would only
    take memory (every tree at once: 1.6 GB)."""
    named = [names_file(path) for path in _named_files(changed)]
    data = [DataFile(path) for path in _named_files(changed) if not path.endswith(".py")]
    kept = {name for name, text in texts.items() if shows(text, SOURCE) or SCRIPT_REF.search(text) or reads_a_register(text)
            or ((_WALK_TEXT.search(text) or _COMPUTED.search(text)) and (any(word in text for word in _FILE_OF) or any(top in text for top in tops) or _IMPORTED.search(text)))
            or any(match(text) for match in named) or (name.startswith("scripts/") and any(file.base in text or file.folder_in(text) for file in data))}
    uses = {name: {word for m in _IMPORTED.finditer(text) for word in _IDENTIFIER.findall(m[0])} for name, text in texts.items()}
    scripts = {Path(name).stem for name in texts if name.startswith("scripts/")}
    for name, text in texts.items():
        uses[name] |= scripts.intersection(_PYTHON_FILE.findall(text))
    stems = {Path(name).stem for name in kept}
    while True:
        more = {name for name, words in uses.items() if name not in kept and not words.isdisjoint(stems)}
        if not more:
            break
        kept |= more
        stems |= {Path(name).stem for name in more}
    # A helper read for nothing but the folder it hands on.
    wanted = set().union(*(uses[name] for name in kept)) if kept else set()
    return {name: text for name, text in texts.items() if name in kept or Path(name).stem in wanted}


class Scan:
    """The modules of ``tests`` and ``scripts``, and what each part of them reads.

    *tests* are the files pytest collects, *helpers* the other modules beside
    them, *scripts* those under ``scripts/``: each a path to its text."""

    def __init__(self, tests: dict[str, str], helpers: dict[str, str], scripts: dict[str, str], tops: tuple[str, ...],
                 changed: Iterable[str] = (), cache: Path | None = None) -> None:
        texts = _worth_reading({**scripts, **helpers, **tests}, tops, changed)
        self.tests = list(tests)
        kept = Cache(cache, tops)
        self.modules = {name: module for name, text in texts.items() if (module := kept.module(text, tops))}
        kept.save()
        #: The tests with a sign of a rule check in Python this interpreter cannot read.
        self.unread = sorted(name for name in tests if name in texts and name not in self.modules)
        self.stems = {Path(name).stem: name for name in self.modules}
        self._borrow_tests()
        self._tops = tops
        self.changed = tuple(changed)
        self.scanning = {Path(name).name for name, text in scripts.items() if shows(text, SOURCE)}

    def _borrow_tests(self) -> None:
        """A test another module holds is collected here under this file's name."""
        for name, module in self.modules.items():
            for stem, there, _here in module.imported:
                other = self.modules.get(self.stems.get(stem, ""))
                if other is None or other is module:
                    continue
                for test in other.tests:
                    if there == "*" or test.partition("::")[0] == there:
                        module.tests.setdefault(test, set()).add(f"{stem}:{test.replace('::', '.')}")

    @functools.cached_property
    def _by_path(self) -> dict[str, dict[str, dict[str, set[str] | None]]]:
        """For each module, each script one of its parts loads or starts by its path
        (``spec_from_file_location``, ``subprocess``) or imports, and of the
        parts that come to use it, a test's own or a helper's, the names below them:
        None for one that starts it, whose text does not say what it uses."""
        scripts = {Path(name).stem: name for name in self.modules if name.startswith("scripts/")}
        tests = set(self.tests)
        found: dict[str, dict[str, dict[str, set[str] | None]]] = {}
        for name, module in self.modules.items():
            computed = {part for part, text in module.sources.items() if _COMPUTED_PYTHON.search(text)} if _COMPUTED_PYTHON.search(module.text) else set()
            loading = {part for part in module.uses if computed and computed & module.below(part)}
            brought = {part: set(_IMPORTS_ONE.findall(text)) for part, text in module.sources.items()}
            named = set(_PYTHON_FILE.findall(module.text)).union(*(module.uses[part] for part in loading), *brought.values())
            for stem in scripts.keys() & named - {Path(name).stem}:
                paths = {part for part, text in module.sources.items() if stem in _PYTHON_FILE.findall(text)}
                loads = {part for part in loading if stem in module.uses[part]} | {part for part, stems in brought.items() if stem in stems}
                users = module.close(paths | loads, set())
                if name in tests:
                    users &= set().union(module.every, *module.tests.values(), *module.of_class.values())
                # The parts that have its path in hand, and do not load it.
                at_hand = {part.rsplit(".", 1)[-1] for part in paths if "spec_from_file_location" not in module.uses[part]}
                starting = {part for part, used in module.uses.items() if (part in paths or used & at_hand)
                            and "spec_from_file_location" not in used and not _STARTS.isdisjoint(module.names_below(part))}
                found.setdefault(name, {})[scripts[stem]] = {
                    part: None if starting & module.below(part) else module.names_below(part) for part in users}
        return found

    def _through_paths(self, name: str, found: dict[str, set[str]]) -> set[str]:
        """The parts of a module that use a *found* part of a script by its path: by
        name, or in a way that says no name of the script's."""
        out = set()
        for script, users in self._by_path.get(name, {}).items():
            if found[script]:
                hit, every = ({part.rsplit(".", 1)[-1] for part in parts} for parts in (found[script], self.modules[script].uses))
                every -= self.modules[name].uses.keys()  # a name of the module's own may not be the script's
                out |= {part for part, names in users.items() if names is None or names & hit or names.isdisjoint(every)}
        return out

    def _spread(self, seeds: dict[str, set[str]], given: dict[str, set[str]] | None = None, *, by_path: bool = False) -> dict[str, list[str]]:
        """The tests that use a part of *seeds*, in their own module, through an
        import, or (*by_path*) in a script they load or start by its path."""
        given = given or {}
        seeds = {name: parts - NO_RULE.get(name, {}).keys() for name, parts in seeds.items()}
        # ``sys.exit(main())`` at a script's end makes ``sys`` a part of it that uses ``main``,
        # and every test that uses ``sys`` one of ``main``. One file's readers are fewer than that.
        but = {name: module.modules.keys() if by_path and name.startswith("scripts/") else () for name, module in self.modules.items()}
        found = {name: module.close(seeds.get(name, set()), given.get(name, set()), but[name]) for name, module in self.modules.items()}
        while True:
            changed = False
            for name, module in self.modules.items():
                known = set(given.get(name, ()))
                for stem, there, here in module.imported:
                    other = found.get(self.stems.get(stem, ""), set())
                    if there == "*":
                        known |= {part for part in other if "." not in part}
                    elif there in other:
                        known.add(here)
                for here, stem in module.modules.items():
                    other = found.get(self.stems.get(stem, ""), set()) if self.stems.get(stem) != name else set()
                    if other:
                        # ``mod.scan`` is the attribute; a name of this module is not.
                        known |= {part for part in other if "." not in part and part not in module.uses and any(
                            here in used and part in used for used in module.uses.values())}
                now = module.close(found[name], known, but[name])
                borrowed = {f"{stem}:{part}" for stem, _there, _here in module.imported
                            for part in found.get(self.stems.get(stem, ""), ())}
                now |= borrowed & set().union(*module.tests.values()) if module.tests else set()
                if by_path:
                    now |= module.close(self._through_paths(name, found), set(), but[name])
                if now - found[name]:
                    found[name] |= now
                    changed = True
            if not changed:
                break
        return {name: ids for name in self.tests if name in self.modules and (ids := self.modules[name].hit(found[name]))}

    def source_tests(self) -> dict[str, list[str]]:
        """The tests that walk the checkout, ask git for its files, or run a script that does."""
        folders: dict[str, set[str]] = {}
        seeds: dict[str, set[str]] = {}
        waiting = list(self.modules)
        lent = {self.stems.get(stem) for module in self.modules.values() for stem, _there, _here in module.imported}
        # A helper's ``ROOT`` is a folder where it is imported: helpers first, twice.
        waiting.sort(key=lambda name: (name in set(self.tests), name))
        for _ in range(2):
            for name in waiting:
                module = self.modules[name]
                if name not in lent and not _WALK_TEXT.search(module.text) and not _COMPUTED.search(module.text):
                    continue
                given = {here for stem, there, here in module.imported if there in folders.get(self.stems.get(stem, ""), ())}
                if not (given or any(word in module.text for word in _FILE_OF) or any(top in module.text for top in self._tops)):
                    continue
                folders[name], seeds[name] = module.steps.follow(given)
        for name, module in self.modules.items():
            if not shows(module.text, SOURCE) and not SCRIPT_REF.search(module.text):
                continue
            named = {part for part, text in module.sources.items() if shows(text, SOURCE) or any(
                (a or b) in self.scanning for a, b in SCRIPT_REF.findall(text))}
            seeds[name] = seeds.get(name, set()) | named
        return self._spread(seeds)

    def register_tests(self) -> dict[str, list[str]]:
        """The tests that read a register a new tool, store, route or setting is declared in."""
        seeds = {name: {part for part, text in module.sources.items() if reads_a_register(text)}
                 for name, module in self.modules.items() if reads_a_register(module.text)}
        # A part passed over uses the import too, so there only its text counts.
        return self._spread(seeds, {name: module.registers for name, module in self.modules.items() if name not in NO_RULE})

    def tests_naming(self) -> dict[str, dict[str, list[str]]]:
        """For each changed file, the tests that hold its own name: they read its
        text, so a change to it is what makes them fail. (``__init__.py`` and
        ``conftest.py`` name no one file.) A file that is no Python a script may
        read for them: then the tests that use that part of the script."""
        found = {}
        for path in _named_files(self.changed):
            named, data = names_file(path), not path.endswith(".py")
            seeds = {name: {part for part, text in module.sources.items() if named(text)}
                     for name, module in self.modules.items() if not name.startswith("scripts/") and named(module.text)}
            if data:
                file = DataFile(path)
                scripts = {name: module for name, module in self.modules.items() if name.startswith("scripts/")}
                known = {Path(name).stem for name, module in scripts.items() if file.folder_in(module.text)}
                seeds |= {name: file.readers(name, module, not known.isdisjoint(
                    {Path(name).stem, *module.modules.values(), *(stem for stem, _, _ in module.imported)})) for name, module in scripts.items()}
            if any(seeds.values()) and (tests := self._spread(seeds, by_path=data)):
                found[path] = tests
        return found


def merged(*selections: dict[str, list[str]]) -> dict[str, list[str]]:
    out: dict[str, set[str]] = {}
    for selection in selections:
        for name, ids in selection.items():
            out.setdefault(name, set()).update(ids)
    return {name: sorted(ids) for name, ids in sorted(out.items())}
