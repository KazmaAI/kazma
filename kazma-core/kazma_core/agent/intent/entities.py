"""Entity resolution — file/path resolution from attachments and text."""
from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from kazma_core.agent.intent.types import ActKind, EntitySet, ResolvedFile
from kazma_core.documents.arabic import fold_for_search
from kazma_core.memory.query_terms import closed_words_apart

__all__ = ["named_files", "resolve_entities"]

logger = logging.getLogger(__name__)

# "Convert the file" doesn't name file.docx: these stems count only with their ending.
_ANY_FILE = frozenset("file document attachment ملف مستند مرفق وثيقه".split())

_EXPLICIT_PATH_RE = re.compile(
    r"(?:\"([^\"]+\.\w{2,5})\"|'([^']+\.\w{2,5})'"
    # A run is tried from its first letter only: from each letter, 12,000 took 2 s.
    r"|(?<![\w\-./\\])[\-./\\]*(\w[\w\-./\\]*\.(?:pdf|docx|xlsx|pptx|md|txt|csv)\b))",
    re.IGNORECASE,
)


def _access_check(path: Path) -> bool:
    """Workspace-containment access check."""
    try:
        from kazma_core.workspace.path_policy import check_path_access

        return check_path_access(path, "read").allowed
    except Exception:
        return False


def _resolve_candidate(raw: str, filename: str = "", mime: str = "") -> ResolvedFile | None:
    """Resolve a single file candidate. Returns None if not accessible."""
    p = Path(raw)
    if p.is_absolute():
        if p.is_file() and _access_check(p):
            return ResolvedFile(path=str(p), filename=filename or p.name, mime=mime)
        return None

    # Relative: resolve against workspace root
    try:
        from kazma_core.workspace.binding import resolve_active_root

        root = resolve_active_root()
        resolved = root / p
        if resolved.is_file() and _access_check(resolved):
            return ResolvedFile(path=str(resolved), filename=filename or p.name, mime=mime)
    except Exception:
        pass

    return None


def named_files(files: Sequence[ResolvedFile], text: str, *, stems: bool = True) -> list[ResolvedFile]:
    """A full name takes precedence over a shared stem. Keep dots inside names."""

    def says(words: str, name: str) -> bool:
        if not name or name not in words:
            return False
        # "حول التقرير" names تقرير.docx: read the name behind its article and prefixes.
        words = closed_words_apart(words, frozenset(re.findall(r"\w+", name)))
        return bool(re.search(rf"(?<![\w.-])(?<!\bnot )(?<!\bمو ){re.escape(name)}(?![\w-]|\.\w)", words))

    folded = fold_for_search(text)
    names = [fold_for_search(f.filename) for f in files]
    if stems and not any(says(folded, name) for name in names):
        names = [stem if len(stem := Path(name).stem) >= 3 and stem not in _ANY_FILE else "" for name in names]
    said = {name for name in names if says(folded, name)}
    # In "my report.docx" the shorter "report.docx" is not named.
    said -= {name for name in said if any(says(other, name) for other in said - {name})}
    return [f for f, name in zip(files, names, strict=True) if name in said]


def resolve_entities(
    *,
    text: str,
    attachments: list[dict] | None,
    acts: tuple[Any, ...],
) -> EntitySet:
    """Resolve file entities from attachments and text.

    Never scans global directories by mtime. Never returns paths that
    failed the workspace access check.
    """
    unresolved: list[str] = []
    ambiguous: list[str] = []

    # 1. Build candidates from pinned attachments
    att_candidates: list[ResolvedFile] = []
    for att in attachments or []:
        path = att.get("path") or ""
        filename = att.get("filename") or ""
        mime = att.get("mime") or ""
        if not path and not filename:
            continue
        if path:
            rf = _resolve_candidate(path, filename=filename, mime=mime)
            if rf:
                att_candidates.append(rf)
                continue
        # Filename-only: look under workspace root
        if filename:
            rf = _resolve_candidate(filename, filename=filename, mime=mime)
            if rf:
                att_candidates.append(rf)

    # 2. Explicit paths in text
    text_candidates: list[ResolvedFile] = []
    for m in _EXPLICIT_PATH_RE.finditer(text or ""):
        raw = next((g for g in m.groups() if g), "")
        if raw:
            rf = _resolve_candidate(raw)
            if rf:
                text_candidates.append(rf)

    # Merge, dedup by path
    all_files: list[ResolvedFile] = []
    seen_paths: set[str] = set()
    for rf in att_candidates + text_candidates:
        rp = rf.path.lower()
        if rp not in seen_paths:
            seen_paths.add(rp)
            all_files.append(rf)

    # 3. Check if document_generate needs a source
    act_kinds = {a.kind for a in acts}
    needs_source = ActKind.DOCUMENT_GENERATE in act_kinds

    if needs_source:
        # Check if inline content is available (from-scratch generation)
        has_inline = any(
            a.kind == ActKind.DOCUMENT_GENERATE and a.slots.get("inline_content")
            for a in acts
        )
        if not has_inline and not all_files:
            unresolved.append("source_file")
        elif not has_inline and len(all_files) > 1:
            named = named_files(all_files, text or "")
            # Several full names mean them all; words like "report" may only describe.
            if len(named) == 1 or named_files(named, text or "", stems=False):
                all_files = named
            else:
                ambiguous.append("source_file")

    files_tuple = tuple(all_files)
    if unresolved or ambiguous:
        logger.debug(
            "[intent_entities] unresolved=%s ambiguous=%s resolved=%d file(s)",
            tuple(unresolved),
            tuple(ambiguous),
            len(files_tuple),
        )
    return EntitySet(
        files=files_tuple,
        unresolved=tuple(unresolved),
        ambiguous=tuple(ambiguous),
    )
