"""Merge paid answers at publication. Simultaneous misses still pay for both calls."""
from __future__ import annotations

import json
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from copy import deepcopy
from pathlib import Path

from kazma_core.atomic_files import atomic_write_text, read_shared_text
from kazma_core.runtime_writer import lock_open_file
from kazma_core.workspace.real_paths import checked_child

LOCK_WAIT = 60


def read(path: Path, *, flat=False, missing=False) -> dict:
    try:
        data = json.loads(read_shared_text(checked_child(path.parent, path.name)))
        if not flat:
            data.pop("split", None)
        if not all(isinstance(row, dict) for row in data.values()):
            raise ValueError("it holds no answers")
        return data
    except FileNotFoundError:
        if missing:
            return {}
        raise
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        raise SystemExit(f"Cannot read answer cache {path}: {exc}") from exc


def _answer(entry):
    return [(entry or {}).get(key) for key in ("hypothesis", "text", "tool_calls", "prompt_sha", "tools_sha")]


def _failed(entry):
    return "reader_error" in entry or bool(entry.get("turn_error")) or not ("hypothesis" in entry or entry.get("scored"))


def _merge(was, mine, disk, older):
    """One entry of a run and of the file. A verdict stays with the answer it judged."""
    if disk == was or not disk:
        return mine  # includes intentional expiry, prompt changes and tagging
    if not mine:
        return mine if was and _answer(disk) == _answer(was) else disk
    if _answer(mine) != _answer(disk) or _failed(mine) != _failed(disk):
        newer = _failed(disk) or disk.get("prompt_sha") in older
        return mine if newer and not _failed(mine) else disk
    result, previous = dict(disk), (was or {}).get("judged", {})
    judged = dict(disk.get("judged", {}))
    for model, verdict in mine.get("judged", {}).items():
        if verdict != previous.get(model) and (model not in judged or judged[model] == previous.get(model)):
            judged[model] = verdict
    if judged:
        result["judged"] = judged
    for n in ("", "2"):
        key, usage, error = f"verdict{n}", f"judge{n}_usage", f"judge{n}_error"
        if key in (was or {}) and key not in mine:  # tagged with its judge's name
            if result.get(key) == was[key]:
                result.pop(key, None)
                result.pop(usage, None)
        elif key not in result and key in mine:
            result.update({k: mine[k] for k in (key, usage) if k in mine})
            result.pop(error, None)
    return result


class Answers:
    """Keep the run's own results separate from the shared file. Only save finished jobs."""

    def __init__(self, path, cache, render=None):
        self.path, self.render = path, render
        self.rows = cache if render else {"": cache}
        self.before = deepcopy(self.rows)
        self.pending = {}
        self.older = {}

    def _text(self, rows):
        return self.render(rows) if self.render else json.dumps(rows[""], ensure_ascii=False)

    def ask(self, jobs, workers, ask_one):
        try:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = {pool.submit(ask_one, *job): job for job in jobs}
                for n, future in enumerate(as_completed(futures), 1):
                    future.result()
                    self.save(futures[future])
                    if n % 15 == 0:
                        print(f"  {n} of {len(jobs)} answered and judged", flush=True)
        finally:
            self.save(final=True)

    def save(self, job=None, *, final=False, force=False):
        jobs = [job] if job else ((q, c) for q in self.rows.keys() | self.before.keys()
                                  for c in self.rows.get(q, {}).keys() | self.before.get(q, {}).keys())
        for q, c in jobs:
            if self.rows.get(q, {}).get(c) != self.before.get(q, {}).get(c):
                self.pending[q, c] = deepcopy(self.rows.get(q, {}).get(c))
        if not self.pending and not force:
            return
        path = self.path
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with checked_child(path.parent, path.name + ".lock").open("a+b") as handle:
                deadline = time.monotonic() + LOCK_WAIT
                while True:
                    try:
                        lock_open_file(handle)
                        break
                    except OSError as exc:
                        left = deadline - time.monotonic()
                        if left <= 0:
                            raise TimeoutError(f"{path} is held") from exc
                        time.sleep(min(left, 0.05))
                data = read(path, flat=not self.render, missing=True)
                disk = data if self.render else {"": data}
                for (q, c), mine in self.pending.items():
                    row = disk.setdefault(q, {})
                    kept = _merge(self.before.get(q, {}).get(c), mine, row.get(c), self.older.get(q, ()))
                    if kept is None:
                        row.pop(c, None)
                    else:
                        row[c] = kept
                atomic_write_text(path, self._text(disk))
        except (OSError, SystemExit) as exc:
            if not final:
                print(f"Cannot save {path}: {exc}. Retrying at the next answer.", file=sys.stderr)
                return
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False,
                                             prefix=path.name + ".", suffix=".pending") as out:
                out.write(self._text(self.rows))
            raise SystemExit(f"Cannot save {path}: {exc}. Run saved in {out.name}") from exc
        for (q, c), entry in self.pending.items():
            self.before.setdefault(q, {})[c] = entry
        self.pending.clear()
