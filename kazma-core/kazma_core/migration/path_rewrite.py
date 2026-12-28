"""Path translation for migration bundles — invariant B.

On export, Kazma captures the source machine's workspace root and data dir
into ``pathmap.json``. On import, this module rewrites every embedded
absolute path in the columns the importer names
(``importer._PATH_REWRITE_TARGETS``: ``workspaces.root_path``, chat
history, memory, cron prompts, artifacts, task ledgers) to the target
machine's equivalent — across OS path-separator conventions
(``/home/user/kazma`` ↔ ``C:\\Users\\user\\kazma``).

This is the single place path-translation logic lives. Three design points:

1. **PathMap is ordered, longest-source-first.** When one path is a prefix
   of another (``/home/user/kazma`` vs ``/home/user/kazma-repos/ShipX``),
   the longer must be substituted first or the shorter would partially
   rewrite it and leave a broken hybrid. The text is read once: no path moves twice.

2. **Substitution is byte-level on the column text**, not a JSON parse.
   JSON columns hold whole conversation and state blobs that may contain
   paths inside tool results, file refs, environment blocks -- anywhere.
   Parsing every JSON value to walk for paths would be slow and fragile; a
   verified substring replacement over known-absolute path prefixes is
   correct and fast. Inside JSON each backslash of a Windows path is
   escaped (written twice): that form is rewritten too, in both
   directions, and a JSON row whose rewrite would no longer parse is left
   as it was and counted (Time Travel audit TT-09). ``snapshots.db`` is no
   longer carried in a bundle (TT-05), so its rows are never rewritten.

3. **Both separator forms are generated for each source root.** A Linux
   source path ``/home/user/kazma`` may appear in JSON as ``/home/user/kazma``
   (native) OR, in some Windows-authored rows, as ``\\home\\user\\kazma``.
   We substitute both forms of the source root, and write the target in
   its native separator form.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Iterator

logger = logging.getLogger(__name__)

__all__ = [
    "PathMap",
    "build_path_map",
    "rewrite_text",
    "rewrite_paths_in_sqlite",
]


def _slashed(path: str, like: str) -> str:
    """*path* with forward slashes, except on Linux: there a name may hold a backslash."""
    return path if like.startswith("/") else path.replace("\\", "/")


@dataclass
class PathMap:
    """An ordered list of (source_path, target_path) substitution pairs.

    Pairs are kept longest-source-first so prefix overlaps resolve correctly.
    Both separator variants of each source path are substituted.
    """

    pairs: list[tuple[str, str]] = field(default_factory=list)

    def moves(self) -> list[tuple[str, str]]:
        """The pairs to show, a drive as ``D:\\``, without the folders that stay."""
        return [(s + "\\" * s.endswith(":"), t + "\\" * t.endswith(":")) for s, t in self.pairs if s != t]

    def is_empty(self) -> bool:
        """Whether nothing moves."""
        return not self.moves()

    def move(self, path: str) -> str:
        """Where a whole path lies now, written with its new computer's separators; a path that stays is unchanged."""
        for source, target in self.pairs:
            plain, start = _slashed(path, source), _slashed(source, source).rstrip("/")
            if plain.startswith(start + "/") or (start and plain == start):
                if source == target:
                    return path
                rest = plain[len(start):].rstrip("/")
                if target.startswith("/"):
                    return target.rstrip("/") + rest or "/"
                return target.replace("/", "\\") + (rest.replace("/", "\\") or "\\" * target.endswith(":"))
        return path

    def add(self, source: str, target: str) -> None:
        """Register a source→target path pair (both normalized as given). A
        folder that stays is a pair too: it doesn't move with the folder around it."""
        source, target = (p.rstrip("/" if p.startswith("/") else "/\\") or p[:1] for p in (source or "", target or ""))
        if not source or not target:
            return
        # De-dup; keep first.
        for s, _ in self.pairs:
            if s == source:
                return
        self.pairs.append((source, target))
        # Re-sort longest-source-first (prefix safety).
        self.pairs.sort(key=lambda p: len(p[0]), reverse=True)

    def to_json(self) -> str:
        return json.dumps({"pairs": self.pairs}, indent=2)

    @classmethod
    def from_json(cls, text: str) -> "PathMap":
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            return cls()
        return cls(pairs=[tuple(p) for p in data.get("pairs", []) if len(p) == 2])

    def __iter__(self) -> Iterator[tuple[str, str]]:
        return iter(self.pairs)


def build_path_map(
    source_workspace_root: str,
    target_workspace_root: str,
    *,
    source_data_dir: str | None = None,
    target_data_dir: str | None = None,
) -> PathMap:
    """Construct a PathMap from source→target root paths.

    Extra explicit pairs (e.g. a separate data-dir relocation) can be added
    by mutating the returned PathMap before passing it to the rewriter.
    """
    pm = PathMap()
    if source_workspace_root and target_workspace_root:
        pm.add(source_workspace_root, target_workspace_root)
    if source_data_dir and target_data_dir and source_data_dir != source_workspace_root:
        # The data dir is usually <root>/kazma-data; register it explicitly
        # in case the target relocates data independently (KAZMA_DATA_DIR).
        pm.add(source_data_dir, target_data_dir)
    return pm


# ── Text substitution ────────────────────────────────────────────────────


#: A path form counts only as a whole prefix, not inside a longer name (audit
#: L-17: ``/home/u/kazma-backup`` became ``<target>-backup`` when only
#: ``/home/u/kazma`` was registered).
_IN_A_NAME = r"\w.-"


def rewrite_text(text: str, path_map: PathMap) -> tuple[str, int]:
    """Apply path substitutions to a text blob. Returns (new_text, replacement_count).

    One pass over the text: each path moves once, by the longest source it
    begins with. A pass per pair moved a path a second time when its new place
    lay below another source.

    Each source is looked for in three forms, whatever its own separators: a
    Linux source ``/home/u/kazma`` still appears as ``\\home\\u\\kazma`` inside
    some JSON blobs after a Windows-authored row (audit M-10), and a Windows
    path inside a JSON column has every backslash doubled (Time Travel audit
    TT-09). The first two get the target with the same separators. After the
    doubled form the rest of the path follows the target: a POSIX target turns
    ``\\\\ws\\\\notes.md`` into ``/ws/notes.md``, a Windows target keeps it.
    """
    if not isinstance(text, str) or path_map.is_empty():
        return text, 0
    forms: list[tuple[str, str]] = []  # a source as written, and its new place; "" for a folder that stays
    for source, target in path_map:
        if source == "/":
            continue  # in a text a slash alone is no path, nor is a drive without one
        forward, back = _slashed(source, source), source.replace("/", "\\")
        new = "" if source == target else target
        forms += [(back.replace("\\", "\\\\"), new), (forward, _slashed(new, new)), (back, new.replace("/", "\\"))]
    if not any(form in text for form, _new in forms):
        return text, 0
    count = 0
    marks = "".join(c for c in sorted(set(text)) if unicodedata.category(c).startswith("M"))  # part of a name, no \\w

    def moved(match: re.Match[str]) -> str:
        nonlocal count
        at = int(match.lastindex or 1) - 1
        form, new = forms[at]
        if not new:
            return match[0]
        count += 1
        more = text.startswith(("/", "\\"), match.end())
        rest = match[0][len(form):] or ("\\\\", "/", "\\")[at % 3] * (new.endswith(":") and not more)
        if at % 3:
            return (new.rstrip("/\\") if more else new) + rest
        return (new.rstrip("/") + rest.replace("\\\\", "/") or "/") if new[0] == "/" else new.replace("\\", "\\\\") + rest

    choices = "|".join("(" + re.escape(form) + r"(?=/|\\\\)" * form.endswith(":") + r'(?:\\\\[^"\\/\s]*)*' * (at % 3 == 0) + ")"
                       for at, (form, _new) in enumerate(forms))
    return re.sub(f"(?<![{marks}{_IN_A_NAME}])(?:{choices})(?![{marks}{_IN_A_NAME}])", moved, text), count


def _parses(text: str) -> bool:
    try:
        json.loads(text)
        return True
    except ValueError:
        return False


# ── SQLite column rewriting ──────────────────────────────────────────────


def rewrite_paths_in_sqlite(
    db_path: str,
    columns: list[tuple[str, str]],
    path_map: PathMap,
    *,
    progress: "callable[[int, int], None] | None" = None,  # type: ignore[valid-type]
    progress_every: int = 500,
) -> int:
    """Rewrite embedded paths in text columns of a SQLite database, in place.

    Args:
        db_path: path to the .db file (WAL-safe: opens read-write, but the
            caller should ensure no live Kazma process is writing to it).
        columns: list of ``(table, text_column)`` to scan+rewrite. Each
            column is rewritten via ``UPDATE ... SET col = ?`` where the new
            value differs.
        path_map: the substitution map.
        progress: optional callback ``(done, total)`` for the slow tables
            (chat history and memory can hold thousands of large rows).
        progress_every: invoke the progress callback every N rows.

    Returns:
        The total number of rows actually changed.

    For each table/column, fetches rows in a single pass and issues targeted
    UPDATEs only for rows whose value changed. Uses ``rowid`` when available
    for a stable primary key; falls back to scanning all columns otherwise.
    """
    if path_map.is_empty():
        return 0

    total_changed = 0
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA journal_mode=WAL;")
    # Match the standard pragma set (§6/§8): without busy_timeout a rewrite
    # UPDATE raises "database is locked" immediately if a live process still
    # holds the staged DB, and the broad except turns it into a silent warning
    # → paths left unrewritten (audit finding).
    conn.execute("PRAGMA busy_timeout=5000;")
    try:
        for table, col in columns:
            total_changed += _rewrite_one_column(
                conn, table, col, path_map, progress, progress_every
            )
        conn.commit()
    finally:
        conn.close()
    return total_changed


def _rewrite_one_column(
    conn: sqlite3.Connection,
    table: str,
    col: str,
    path_map: PathMap,
    progress: "callable[[int, int], None] | None",  # type: ignore[valid-type]
    progress_every: int,
) -> int:
    """Rewrite one (table, column); returns rows-changed count."""
    # Safety: table/column names can't be parameterized; whitelist against
    # identifier rules so a caller typo can't inject SQL.
    if not _is_safe_identifier(table) or not _is_safe_identifier(col):
        logger.warning("[migrate] refusing unsafe identifier: %s.%s", table, col)
        return 0

    # Detect the table's primary key for stable UPDATEs.
    pk_cols = _primary_key_cols(conn, table)
    has_rowid = _table_has_rowid(conn, table)

    # Count rows for progress reporting.
    try:
        total = conn.execute(f'SELECT COUNT(*) FROM {_quote_ident(table)}').fetchone()[0]
    except sqlite3.OperationalError:
        logger.warning("[migrate] table %s not found in %s — skipping", table, conn.execute("PRAGMA database_list").fetchone()[2] if False else "?")
        return 0

    changed = 0
    done = 0

    # Build the SELECT. Prefer the declared PK; fall back to rowid; last
    # resort scan all columns (re-identification by full-row equality).
    select_pk = ", ".join(_quote_ident(c) for c in pk_cols) if pk_cols else ("rowid" if has_rowid else "*")
    select_sql = f'SELECT {select_pk}, {_quote_ident(col)} FROM {_quote_ident(table)}'

    try:
        cursor = conn.execute(select_sql)
    except sqlite3.OperationalError as exc:
        logger.warning("[migrate] cannot read %s.%s: %s", table, col, exc)
        return 0

    rows = cursor.fetchall()
    broken = 0
    for row in rows:
        done += 1
        *pk_values, value = row
        if not isinstance(value, str):
            continue
        new_value, n = rewrite_text(value, path_map)
        if n == 0:
            if progress and done % progress_every == 0:
                progress(done, total)
            continue
        # A JSON column must still be JSON after the rewrite (TT-09): a row
        # the rewrite would break keeps its old paths, and is counted.
        if value[:1] in "{[" and _parses(value) and not _parses(new_value):
            broken += 1
            continue

        # Build the UPDATE keyed on the PK / rowid.
        if pk_cols:
            where = " AND ".join(f"{_quote_ident(c)} = ?" for c in pk_cols)
            params = [new_value, *pk_values]
        elif has_rowid:
            where = "rowid = ?"
            params = [new_value, pk_values[0]]
        else:
            # No stable key — skip (rare; all Kazma tables have a PK).
            logger.warning("[migrate] %s has no PK/rowid — cannot update row %r", table, pk_values)
            continue
        conn.execute(f'UPDATE {_quote_ident(table)} SET {_quote_ident(col)} = ? WHERE {where}', params)
        changed += 1
        if progress and done % progress_every == 0:
            progress(done, total)
    if progress:
        progress(done, total)
    if broken:
        logger.warning(
            "[migrate] %s.%s: %d JSON row(s) kept their old paths: the rewrite would not "
            "parse as JSON", table, col, broken,
        )
    return changed


def _quote_ident(name: str) -> str:
    """Quote a SQLite identifier, doubling any embedded double-quote.

    Table / column / PK names here come from the imported bundle's OWN schema
    (operator-supplied). A ``"`` in a name would otherwise close the quoting
    early and produce a malformed statement on the staging copy (AUD-028).
    """
    return '"' + str(name).replace('"', '""') + '"'


def _is_safe_identifier(name: str) -> bool:
    """Reject anything that isn't a bare SQL identifier (letters/digits/_)."""
    return bool(name) and all(c.isalnum() or c == "_" for c in name)


def _primary_key_cols(conn: sqlite3.Connection, table: str) -> list[str]:
    """Return the declared PK column names for ``table`` (empty if none/rowid)."""
    try:
        cols = conn.execute(f"PRAGMA table_info({_quote_ident(table)})").fetchall()
    except sqlite3.OperationalError:
        return []
    pk_cols = [c[1] for c in cols if c[5] > 0]  # c[5] = pk index
    # A single INTEGER PRIMARY KEY column aliases rowid; use rowid instead.
    if len(pk_cols) == 1:
        for c in cols:
            if c[1] == pk_cols[0] and c[2].upper() == "INTEGER":
                return []  # use rowid
    return pk_cols


def _table_has_rowid(conn: sqlite3.Connection, table: str) -> bool:
    """True unless the table was created WITHOUT ROWID."""
    try:
        sql = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
        if not sql or not sql[0]:
            return True
        return "WITHOUT ROWID" not in sql[0].upper()
    except sqlite3.OperationalError:
        return True
