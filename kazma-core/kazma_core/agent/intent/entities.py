"""Entity resolution — file/path resolution from attachments and text."""
from __future__ import annotations

import logging
import os
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from kazma_core.agent.intent.types import ActKind, EntitySet, ResolvedFile
from kazma_core.documents.arabic import FILE_WORD_CHARS, fold_for_search
from kazma_core.memory.query_terms import closed_words_apart

__all__ = ["named_files", "resolve_entities"]

logger = logging.getLogger(__name__)

# "Convert the file" doesn't name file.docx: these stems count only with their ending.
_ANY_FILE = frozenset("file document attachment ملف مستند مرفق وثيقه".split())

_PATH_CHAR = rf"[{FILE_WORD_CHARS}\-./\\]"
_EXPLICIT_PATH_RE = re.compile(
    r"(?:\"([^\"]+\.\w{2,5})\"|'([^']+\.\w{2,5})'"
    # A run is tried from its first letter only: from each letter, 12,000 took 2 s.
    rf"|(?<!{_PATH_CHAR})(?:[a-z]:)?[\-./\\]*([{FILE_WORD_CHARS}]{_PATH_CHAR}*\.(?:pdf|docx|xlsx|pptx|md|txt|csv)\b))",
    re.IGNORECASE,
)


def _access_check(path: Path) -> bool:
    """Workspace-containment access check."""
    try:
        from kazma_core.workspace.path_policy import check_path_access

        return check_path_access(path, "read").allowed
    except (OSError, RuntimeError, ValueError):
        return False


def _candidates(raw: str, filename: str = "", mime: str = "", *, in_text: bool = False) -> list[ResolvedFile]:
    """Only a missing name in the request can trigger a single-folder lookup."""
    from kazma_core.workspace.binding import resolve_active_root

    try:
        p = Path(raw)
        if not p.is_absolute():
            p = resolve_active_root() / p
        if not _access_check(p):
            return []
        if p.is_file():
            return [ResolvedFile(path=str(p), filename=filename or p.name, mime=mime)]
        if not in_text or not _access_check(p.parent):
            return []
        wanted = fold_for_search(p.name)
        found: list[ResolvedFile] = []
        with os.scandir(p.parent) as entries:
            for index, entry in enumerate(entries):
                if index >= 512:
                    return []  # a partial listing cannot establish uniqueness
                if fold_for_search(entry.name) == wanted and _access_check(Path(entry.path)) and entry.is_file():
                    found.append(ResolvedFile(path=entry.path, filename=entry.name))
        return found
    except (OSError, RuntimeError, ValueError):
        return []


def named_files(files: Sequence[ResolvedFile], text: str, *, stems: bool = True) -> list[ResolvedFile]:
    """A full name takes precedence over a shared stem. Keep dots inside names."""

    def says(words: str, name: str) -> bool:
        if not name or name not in words:
            return False
        # "حول التقرير" names تقرير.docx: read the name behind its article and prefixes.
        words = closed_words_apart(words, frozenset(re.findall(r"\w+", name)))
        chars = FILE_WORD_CHARS
        pattern = rf"(?<![{chars}.-])(?<!\bnot )(?<!\bمو ){re.escape(name)}(?![{chars}-]|\.[{chars}])"
        return bool(re.search(pattern, words))

    folded = fold_for_search(text)
    written = [f.filename for f in files]
    names = list(map(fold_for_search, written))
    if stems and not any(says(folded, name) for name in names):
        written = [Path(name).stem for name in written]
        names = [stem if len(stem := Path(name).stem) >= 3 and stem not in _ANY_FILE else "" for name in names]
    said = {name for name in names if says(folded, name)}
    # In "my report.docx" the shorter "report.docx" is not named.
    said -= {name for name in said if any(says(other, name) for other in said - {name})}
    # Resolve each spelling separately. Two folded hits are not two requests.
    selected = set()
    for name in said:
        group = [i for i, key in enumerate(names) if key == name]
        # Behind its article a name with marks is no word of its own: "التَقرير".
        exact = [i for i in group if says(text, written[i])] or [i for i in group if written[i] in text]
        if len(group) > 1 and (not exact or len({written[i] for i in exact}) != len(exact)):
            return []
        selected.update(exact or group)
    return [f for i, f in enumerate(files) if i in selected]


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
        pinned = _candidates(path, filename, mime) if path else []
        if not pinned and filename:
            pinned = _candidates(filename, filename, mime)
        att_candidates.extend(pinned)

    # 2. Explicit paths in text
    text_candidates: list[ResolvedFile] = []
    pinned_names = {f.filename for f in att_candidates}
    # "../report.pdf" as written, else the name behind the dots: a list's dash or a slash is often no path.
    paths = ((m[1] or m[2] or m[0], m[3] or "") for m in _EXPLICIT_PATH_RE.finditer(text or ""))
    for raw, bare in dict.fromkeys(paths):
        if raw not in pinned_names and bare not in pinned_names:
            matches = _candidates(raw, in_text=True) or (bare != raw and bare and _candidates(bare, in_text=True)) or []
            if len(matches) > 1 and not ambiguous:
                ambiguous.append("source_file")
            text_candidates.extend(matches)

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

    if needs_source and not ambiguous:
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
