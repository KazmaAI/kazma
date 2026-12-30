"""Persistent Swarm Worker Registry.

Single source of truth for all workers. Backed by a JSON file in the data
dir (``<data dir>/swarm_registry.json``) so workers survive reboots with no
dependency on ChromaDB or SQLite.  The SwarmEngine uses this as a "phonebook": query by
expertise, fetch the worker's "Soul" (system prompt), apply the
configured model/provider, and instantiate the worker for the task.

Workers are registered once and persist until explicitly removed.
No discovery sweeps are needed.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from kazma_core.observability.log_words import words_for_log

__all__ = ["WorkerEntry", "WorkerRegistry", "default_registry_path", "get_worker_registry"]

logger = logging.getLogger(__name__)

_FILE = "swarm_registry.json"

#: The registry file when set (tests pin it); None means the data dir's.
_DEFAULT_PATH: Path | None = None


def default_registry_path() -> Path:
    """``<data dir>/swarm_registry.json``: where the worker registry lives.

    It was ``Path("swarm_registry.json").resolve()`` at import -- the process's
    working directory, outside the data dir: no backup copied it, and a test
    run inside an install wrote the install's (2026-10-01).
    """
    if _DEFAULT_PATH is not None:
        return Path(_DEFAULT_PATH)
    from kazma_core.paths import data_dir

    return data_dir() / _FILE


def _legacy_registry_paths() -> list[Path]:
    """Where older builds kept the registry: the working directory, and the
    install root (the same folder for a server the guard starts)."""
    out = [Path.cwd() / _FILE]
    try:
        from kazma_core.paths import get_project_root, installed_project_root

        out.append((installed_project_root() or get_project_root()) / _FILE)
    except Exception:  # noqa: BLE001 -- no install root: the CWD is all there is
        logger.debug("[WorkerRegistry] no install root for the legacy lookup", exc_info=True)
    seen: set[str] = set()
    unique: list[Path] = []
    for p in out:
        key = str(p.resolve()).lower()
        if key not in seen:
            seen.add(key)
            unique.append(p)
    return unique


def _write_atomic(path: Path, data: list[dict[str, Any]]) -> None:
    """Write *data* as the registry file whole, or not at all."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def _adopt_legacy_registry(target: Path) -> None:
    """Move an older build's registry into the data dir, once.

    The old file is renamed ``.migrated`` (as the Soul's JSON file was) so
    nothing reads two registries.
    """
    if target.exists():
        return
    from kazma_core import paths as _paths

    for legacy in _legacy_registry_paths():
        try:
            if not legacy.is_file() or legacy.resolve() == target.resolve():
                continue
            if _paths._is_throwaway(target) and not _paths._is_throwaway(legacy):
                # A one-way move of an install's only copy into a folder
                # that is deleted later -- a test's data dir, or a scratch
                # copy's. A subprocess a test starts has no conftest pin, and
                # its install root is the checkout the tests run in. The home
                # folder's migration refuses the same (paths.migrate_legacy_user_home).
                logger.warning(
                    "[WorkerRegistry] not moving %s into the temporary data dir %s",
                    legacy, target.parent,
                )
                continue
            raw = json.loads(legacy.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            logger.warning("[WorkerRegistry] could not read the old registry %s: %s", legacy, exc)
            continue
        if not isinstance(raw, list):
            logger.warning("[WorkerRegistry] the old registry %s is not a list; left as it is", legacy)
            continue
        _write_atomic(target, raw)
        try:
            legacy.replace(legacy.with_name(legacy.name + ".migrated"))
        except OSError as exc:
            logger.warning(
                "[WorkerRegistry] moved %s but could not rename it (%s); it is no longer read",
                legacy, exc,
            )
        logger.info("[WorkerRegistry] moved %d worker(s) from %s to %s", len(raw), legacy, target)
        return

# Module-level singleton cache
_REGISTRY_SINGLETON: WorkerRegistry | None = None
_REGISTRY_SINGLETON_LOCK = threading.Lock()


#: The mark of a kazma.yaml worker that was removed on the page.
_REMOVED = "removed_yaml_worker"
_EDITED = "edited_yaml_worker"


# ── Data model ────────────────────────────────────────────────────────────


@dataclass
class WorkerEntry:
    """A single worker record in the registry."""

    name: str
    expertise: list[str] = field(default_factory=lambda: ["general"])
    roles: list[str] = field(default_factory=lambda: ["leaf"])
    model: str = ""
    provider: str = ""
    worker_type: str = "in_process"  # "in_process" | "telegram_bot"
    system_prompt: str = ""          # the worker's "Soul" — instructions
    enabled: bool = True
    tools: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> WorkerEntry:
        # A null of an older file is a value not set: it stopped the whole list.
        data = {key: value for key, value in data.items() if value is not None}
        return cls(
            name=str(data.get("name", "")),
            expertise=list(data.get("expertise", ["general"])),
            roles=list(data.get("roles", ["leaf"])),
            model=str(data.get("model", "")),
            provider=str(data.get("provider", "")),
            worker_type=str(data.get("worker_type", "in_process")),
            system_prompt=str(data.get("system_prompt", "")),
            enabled=bool(data.get("enabled", True)),
            tools=list(data.get("tools", [])),
            metadata=dict(data.get("metadata", {})),
        )

    @property
    def is_generalist(self) -> bool:
        """A worker is a generalist if it has no expertise tags or no Soul."""
        return (
            not self.expertise
            or self.expertise == ["general"]
            or not self.system_prompt
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "expertise": self.expertise,
            "roles": self.roles,
            "model": self.model,
            "provider": self.provider,
            "worker_type": self.worker_type,
            "system_prompt": self.system_prompt,
            "enabled": self.enabled,
            "tools": self.tools,
            "metadata": self.metadata,
        }


# ── Registry ───────────────────────────────────────────────────────────────


class WorkerRegistry:
    """Persistent registry of all swarm workers.

    Backed by a JSON file.  Survives reboots.  The SwarmEngine uses
    this as a phonebook — query by expertise, fetch the Soul, apply
    model/provider, and instantiate.

    Thread-safe: every change and every read of the entries holds a
    threading.Lock (route handlers run in FastAPI's threadpool while the
    swarm reads on the loop). The registry is a module-level singleton —
    all callers share the same instance.

    Usage::

        registry = WorkerRegistry()
        registry.register(WorkerEntry(
            name="core", expertise=["code", "security"], roles=["orchestrator"],
            model="deepseek-v4-pro", provider="deepseek",
            system_prompt="You are the core engineer. You write code and review PRs.",
        ))
        entry = registry.get("core")
        workers = registry.find_by_expertise("code")
    """

    def __init__(self, path: str | Path | None = None) -> None:
        self._path = Path(path) if path is not None else default_registry_path()
        self._entries: dict[str, WorkerEntry] = {}
        self._removed: set[str] = set()
        self._unread: list[Any] = []  # rows this version can't read, kept in the file
        self._yaml_names: dict[str, Any] = {}
        self._shadowed: dict[str, WorkerEntry] = {}
        self._retry = False
        self._lock = threading.RLock()
        if path is None and _DEFAULT_PATH is None:
            _adopt_legacy_registry(self._path)
        self._load()

    def _snapshot(self) -> list[WorkerEntry]:
        """The entries now, read under the lock."""
        with self._lock:
            return list(self._entries.values())

    # ── Persistence ─────────────────────────────────────────────────────

    def _load(self, *, retry: bool = False) -> None:
        """Load workers from the JSON file."""
        with self._lock:
            self._entries.clear()
            self._removed.clear()
            self._unread.clear()
            try:
                data = self._path.read_bytes()
                raw = json.loads(data.decode("utf-8"))
                if not isinstance(raw, list):
                    raise ValueError("expected a JSON array")
                for item in raw:
                    try:
                        entry = WorkerEntry.from_dict(item)
                    except (AttributeError, TypeError, ValueError):
                        entry = WorkerEntry("")
                    if not entry.name.strip():
                        self._unread.append(item)
                    elif entry.metadata.get(_REMOVED):
                        self._removed.add(entry.name)
                    else:
                        self._entries[entry.name] = entry
                if self._unread:
                    logger.warning("[WorkerRegistry] %d unreadable row(s) left out, still in %s",
                                   len(self._unread), self._path)
                logger.info("[WorkerRegistry] Loaded %d workers from %s", len(self._entries), self._path)
            except FileNotFoundError:  # on a retry too: somebody took the damaged file away
                self._save_unlocked()
            except (ValueError, OSError, RecursionError) as exc:
                logger.warning("[WorkerRegistry] Failed to load %s: %s", self._path, exc)
                self._retry = True
                if not retry:
                    return
                if isinstance(exc, OSError):
                    raise
                self._keep_unread(data)
            self._retry = False

    def _keep_unread(self, data: bytes) -> None:
        """Keep a damaged file's bytes beside it before a change writes a new one."""
        stream = tempfile.NamedTemporaryFile(dir=self._path.parent, prefix=self._path.name + ".unread-", delete=False)
        copy = Path(stream.name)
        try:
            with stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
        except OSError:
            copy.unlink(missing_ok=True)
            raise
        logger.warning("[WorkerRegistry] Kept unreadable %s at %s", self._path, copy)

    def _prepare(self) -> None:
        if self._retry:
            self._load(retry=True)
            self.apply_to_yaml(list(self._yaml_names.values()))

    def _save_unlocked(self) -> None:
        """Persist workers (caller must hold lock), atomically: a crash
        mid-write used to leave a truncated file that loaded as empty."""
        self._commit(self._entries)

    def _save(self) -> None:
        """Persist all workers to the JSON file."""
        with self._lock:
            self._prepare()
            self._save_unlocked()

    def _commit(self, entries: dict[str, WorkerEntry], *, removed: str = "") -> None:
        """Save *entries*, then use them (caller must hold lock): a change that
        could not be written is not made in memory either."""
        hidden = self._removed.difference(entries)
        if removed:
            hidden.add(removed)
        rows = [(e if e.metadata.get(_EDITED) else self._shadowed.get(e.name, e)).to_dict()
                for e in entries.values()]
        # A named, switched-off row: an older version keeps it as it is.
        rows.extend(WorkerEntry(name, enabled=False, metadata={_REMOVED: True}).to_dict() for name in sorted(hidden))
        rows.extend(self._unread)
        _write_atomic(self._path, rows)
        self._removed = hidden
        self._entries = entries

    # ── CRUD ────────────────────────────────────────────────────────────

    def apply_to_yaml(self, workers: list[Any]) -> None:
        """Apply page decisions before the engine builds its YAML workers."""
        with self._lock:
            # Remember hidden names too. Re-adding then deleting one on the
            # page before the next restart must still hide the file's copy.
            self._yaml_names = {w.name: w for w in workers}
            if hidden := self._yaml_names.keys() & self._removed:
                logger.info("[WorkerRegistry] Removed on the Swarm page, so not started from kazma.yaml: %s",
                            ", ".join(sorted(hidden)))
            workers[:] = [w for w in workers if w.name not in self._removed]
            for index, worker in enumerate(workers):
                entry = self._entries.get(worker.name)
                if entry is None:
                    continue
                if not entry.metadata.get(_EDITED):
                    logger.warning("[WorkerRegistry] Using kazma.yaml instead of the saved worker %r", worker.name)
                    self._shadowed.setdefault(worker.name, entry)
                    caps = worker.capabilities
                    self._entries[worker.name] = WorkerEntry(
                        worker.name, caps.expertise, [worker.role or caps.role], worker.model,
                        worker.provider, worker.type, worker.system_prompt, tools=caps.tools)
                    continue
                logger.info("[WorkerRegistry] %r was edited on the Swarm page. Later changes in kazma.yaml "
                            "are ignored, including tool limits.", worker.name)
                role = entry.roles[0] if entry.roles else ""
                workers[index] = replace(
                    worker, model=entry.model, provider=entry.provider,
                    system_prompt=entry.system_prompt, role=role,
                    capabilities=replace(worker.capabilities, role=role, tools=entry.tools,
                                         expertise=entry.expertise),
                )

    def register(self, entry: WorkerEntry) -> WorkerEntry:
        """Register a new worker (or overwrite existing by name)."""
        if not entry.name.strip():
            raise ValueError("Worker name is required")
        with self._lock:
            self._prepare()
            if entry.name in self._yaml_names:
                entry = replace(entry, metadata={**entry.metadata, _EDITED: True})
            self._commit({**self._entries, entry.name: entry})
        logger.info("[WorkerRegistry] Registered worker: %s (expertise=%s)", entry.name, entry.expertise)
        return entry

    def update(self, name: str, *, initial: WorkerEntry | None = None, **kwargs: Any) -> WorkerEntry | None:
        """Update fields of an existing worker by name.

        Accepted kwargs: expertise, roles, model, provider, worker_type,
        system_prompt, enabled, metadata, tools. *initial* is the running worker
        of kazma.yaml: a person's edit, which counts from now on. Without it (a
        learned lesson) the file stays in charge of its worker.
        """
        with self._lock:
            self._prepare()
            entry = self._entries.get(name, None if name in self._removed else initial)
            if entry is None:
                logger.warning("[WorkerRegistry] Update failed — no worker named '%s'", name)
                return None
            accepted = {"expertise", "roles", "model", "provider",
                        "worker_type", "system_prompt", "enabled", "metadata", "tools"}
            edited = name in self._yaml_names and (initial is not None or bool(entry.metadata.get(_EDITED)))
            entry = replace(entry, **{k: v for k, v in kwargs.items() if k in accepted})
            if edited:
                entry = replace(entry, metadata={**entry.metadata, _EDITED: True})
            self._commit({**self._entries, name: entry})
        logger.info("[WorkerRegistry] Updated worker: %s", name)
        return entry

    def delete(self, name: str) -> bool:
        """Remove a worker by name. Returns True if deleted."""
        with self._lock:
            self._prepare()
            from_yaml = name in self._yaml_names and name not in self._removed
            if not from_yaml and name not in self._entries:
                return False
            self._commit({n: e for n, e in self._entries.items() if n != name},
                         removed=name if from_yaml else "")
        logger.info("[WorkerRegistry] Deleted worker: %s", name)
        return True

    def get(self, name: str) -> WorkerEntry | None:
        """Retrieve a single worker by name."""
        return self._entries.get(name)

    def list_all(self) -> list[WorkerEntry]:
        """Return all registered workers."""
        return self._snapshot()

    # ── Query by expertise / role ────────────────────────────────────────

    def find_by_expertise(self, expertise: str) -> list[WorkerEntry]:
        """Find all workers matching a given expertise tag (case-insensitive)."""
        tag = expertise.lower()
        return [
            e for e in self._snapshot()
            if e.enabled and tag in (t.lower() for t in e.expertise)
        ]

    def find_by_role(self, role: str) -> list[WorkerEntry]:
        """Find all workers matching a given role (case-insensitive)."""
        r = role.lower()
        return [
            e for e in self._snapshot()
            if e.enabled and r in (t.lower() for t in e.roles)
        ]

    def find_generalists(self) -> list[WorkerEntry]:
        """Return all enabled generalist workers (no expertise / no Soul)."""
        return [e for e in self._snapshot() if e.enabled and e.is_generalist]

    def find_best(self, task_description: str) -> list[WorkerEntry]:
        """Route a task to the best workers by expertise match.

        1. Try unified routing via UnifiedRouter (semantic, dialect-aware, and keyword).
        2. If no specialist found, fall back to any generalist worker.
        3. If no generalist, return ALL enabled workers as last resort.

        This guarantees zero dispatch failures.
        """
        try:
            from kazma_core.routing_engine import UnifiedRouter
            from kazma_core.swarm.task import SwarmTask, WorkerCapabilities

            router = UnifiedRouter()
            task = SwarmTask(prompt=task_description, workers=["auto"])

            available_workers = []
            for e in self._snapshot():
                if e.enabled:
                    caps = WorkerCapabilities(
                        role=e.roles[0] if e.roles else "leaf",
                        expertise=e.expertise,
                        tools=e.tools,
                        model_specialty=e.model
                    )
                    # Support system_prompt check in UnifiedRouter._build_worker_profiles
                    caps.system_prompt = e.system_prompt
                    available_workers.append({
                        "name": e.name,
                        "capabilities": caps
                    })

            if available_workers:
                # On a loop of its own, on a thread of its own only when a
                # loop runs here, with the caller's context (an executor
                # thread of its own carried none of it, until 2026-12-05).
                from kazma_core.eventloop import run_coroutine_sync

                selected_names = run_coroutine_sync(router.route(task, available_workers),
                                                    name="kazma-swarm-routing")
                result = []
                for name in selected_names:
                    entry = self._entries.get(name)
                    if entry and entry.enabled:
                        result.append(entry)
                if result:
                    logger.info(
                        "[WorkerRegistry] Unified routing: %s → %s",
                        words_for_log(task_description),
                        [e.name for e in result],
                    )
                    return result
        except Exception as exc:
            logger.debug("[WorkerRegistry] Unified routing failed: %s", exc)

        # Fallback to generalists
        generalists = self.find_generalists()
        if generalists:
            logger.info(
                "[WorkerRegistry] No specialist via unified routing — falling back to generalists for %r: %s",
                words_for_log(task_description),
                [g.name for g in generalists],
            )
            return generalists

        # Last resort fallback: return ALL enabled workers
        all_enabled = [e for e in self._snapshot() if e.enabled]
        if all_enabled:
            logger.info("[WorkerRegistry] No generalist — returning all %d workers as last resort", len(all_enabled))
            return all_enabled

        return []

    # ── Utility ──────────────────────────────────────────────────────────

    def expertise_map(self) -> dict[str, list[str]]:
        """Return a map of expertise → list of worker names."""
        result: dict[str, list[str]] = {}
        for entry in self._snapshot():
            if not entry.enabled:
                continue
            for tag in entry.expertise:
                result.setdefault(tag, []).append(entry.name)
        return result

    def count(self) -> int:
        """Number of registered workers."""
        return len(self._entries)

    def __len__(self) -> int:
        return self.count()

    def __contains__(self, name: str) -> bool:
        return name in self._entries


def saved_workers() -> WorkerRegistry | None:
    try:
        return get_worker_registry()
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        logger.warning("swarm_registry.json unavailable (%s)", type(exc).__name__)
        return None


def worker_refusal(name: str | WorkerEntry, prompt: str = "", engine: Any = None, *, lang: str = "") -> str | None:
    """Check the live install-wide registry snapshot. YAML workers take precedence."""
    from kazma_core.language_lock import in_their_language

    book = _REGISTRY_SINGLETON
    if isinstance(name, WorkerEntry):
        entry, name = name, name.name
    else:
        if hasattr(engine, "get_worker") and (worker := engine.get_worker(name)) is not None:
            name = getattr(worker, "template_name", "") or name
        entry = book.get(name) if book is not None else None
    if entry is None or entry.enabled:
        return None
    config = getattr(engine, "config", None)
    if not entry.metadata.get(_EDITED) and hasattr(config, "get_worker") and config.get_worker(name) is not None:
        return None
    words = {
        "en": f"Worker '{name}' is switched off — stop Kazma, set enabled to true in {_FILE}, then start Kazma again.",
        "ar": f"عامل السرب «{name}» معطّل، أوقف كاظمه واضبط enabled على true في {_FILE} ثم شغّل كاظمه من جديد.",
    }
    return words.get(lang) or in_their_language(prompt, words["en"], words["ar"])


def get_worker_registry(path: str | Path | None = None) -> WorkerRegistry:
    """Return the shared WorkerRegistry singleton.

    All callers in the same process share one registry instance,
    avoiding repeated file I/O and ensuring consistency.
    """
    global _REGISTRY_SINGLETON
    with _REGISTRY_SINGLETON_LOCK:
        if _REGISTRY_SINGLETON is None:
            _REGISTRY_SINGLETON = WorkerRegistry(path)
        return _REGISTRY_SINGLETON
