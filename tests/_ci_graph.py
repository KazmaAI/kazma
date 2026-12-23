"""How GitHub Actions decides which jobs of ci.yml run, in miniature.

Tests trace an event and an outcome through the real job graph: conditions are
evaluated as GitHub documents them, and each required summary's own shell step
is run. Rules taken from GitHub's documentation (read 2026-12-23):

* a condition without a status function gets ``success()`` added
  (expressions, "Status check functions");
* ``success()`` covers the whole chain: "a failure or skip applies to all jobs
  in the dependency chain from the point of failure or skip onwards"
  (workflow syntax, ``jobs.<job_id>.needs``);
* ``jobs.<job_id>.if`` "is evaluated before ``jobs.<job_id>.strategy.matrix``
  is applied" (workflow syntax, ``jobs.<job_id>.if``);
* on a cancel the conditions of running jobs are evaluated again, and a job
  whose condition still holds keeps running (workflow cancellation reference);
* a required check that ended ``success``, ``skipped`` or ``neutral`` lets a
  merge through (troubleshooting required status checks).
"""
from __future__ import annotations

import json
import re
import subprocess
from functools import lru_cache
from typing import Any

import pytest

from tests._bash import find_bash

_TOKEN = re.compile(r"\s*(?:(?P<text>'(?:[^']|'')*')|(?P<op>&&|\|\||==|!=|[!()\[\],.*])|(?P<name>[A-Za-z_][\w-]*))")
_STATUS = re.compile(r"\b(?:always|cancelled|success|failure)\(\)")


class Expression:
    """The part of GitHub's expression language ci.yml's jobs use; anything else raises."""

    def __init__(self, text: str, names: dict[str, Any], status: dict[str, bool]) -> None:
        self.names, self.status = names, status
        self.tokens: list[tuple[str, str]] = []
        at = 0
        text = text.strip()
        while at < len(text):
            found = _TOKEN.match(text, at)
            if not found:
                raise ValueError(f"not understood: {text[at:]!r}")
            self.tokens.append((str(found.lastgroup), found[found.lastgroup or 0]))
            at = found.end()

    def _next(self) -> str:
        return self.tokens[0][1] if self.tokens and self.tokens[0][0] != "text" else ""

    def _take(self, *wanted: str) -> str:
        if self._next() not in wanted:
            raise ValueError(f"expected {wanted}: {self.tokens[:3]}")
        return self.tokens.pop(0)[1]

    def value(self) -> Any:
        result = self._either()()
        if self.tokens:
            raise ValueError(f"left over: {self.tokens}")
        return result

    # Each level returns a thunk, so `&&` and `||` stop where GitHub's do.
    def _either(self) -> Any:
        left = self._both()
        while self._next() == "||":
            self._take("||")
            left = (lambda a, b: lambda: a() or b())(left, self._both())
        return left

    def _both(self) -> Any:
        left = self._compared()
        while self._next() == "&&":
            self._take("&&")
            left = (lambda a, b: lambda: a() and b())(left, self._compared())
        return left

    def _compared(self) -> Any:
        left = self._one()
        if self._next() in ("==", "!="):
            same = self._take("==", "!=") == "=="
            return (lambda a, b: lambda: (a() == b()) is same)(left, self._one())
        return left

    def _one(self) -> Any:
        if self._next() == "!":
            self._take("!")
            return (lambda a: lambda: not a())(self._one())
        if self._next() == "(":
            self._take("(")
            inner = self._either()
            self._take(")")
            return inner
        kind, word = self.tokens.pop(0)
        if kind == "text":
            literal = word[1:-1].replace("''", "'")
            return lambda: literal
        if kind != "name":
            raise ValueError(f"unexpected {word!r}")
        if self._next() == "(":
            self._take("(")
            arguments = []
            while self._next() != ")":
                arguments.append(self._either())
                if self._next() == ",":
                    self._take(",")
            self._take(")")
            found = lambda: self._call(word, [a() for a in arguments])  # noqa: E731
        else:
            found = lambda: self.names[word]  # noqa: E731
        return self._path(found)

    def _path(self, found: Any) -> Any:
        while self._next() in (".", "["):
            if self._take(".", "[") == ".":
                step = self.tokens.pop(0)[1]
                key = (lambda s: lambda: s)(step)
            else:
                key = self._either()
                self._take("]")
            found = (lambda a, k: lambda: _member(a(), k()))(found, key)
        return found

    def _call(self, name: str, arguments: list[Any]) -> Any:
        if name in self.status:
            return self.status[name]
        if name == "fromJSON":
            return json.loads(arguments[0])  # an empty string is an error, as on GitHub
        if name == "join":
            return arguments[1].join(arguments[0])
        raise ValueError(f"no function {name}")


def _member(value: Any, key: str) -> Any:
    if key == "*":
        return list(value.values())
    if isinstance(value, list):  # `needs.*.result`
        return [_member(item, key) for item in value]
    return value.get(key) if isinstance(value, dict) else None


def condition_holds(job: dict, results: dict[str, str], graph: dict, needs: dict, *, cancelled: bool) -> bool:
    text = str(job.get("if") or "success()").strip()
    text = text[3:-2] if text.startswith("${{") else text
    failed = [results[key] for key in ancestors(graph, job)]
    status = {"always": True, "cancelled": cancelled, "failure": "failure" in failed and not cancelled,
              "success": not cancelled and all(result == "success" for result in failed)}
    if not _STATUS.search(text):
        text = f"success() && ({text})"
    names = {"needs": needs, "github": {"event_name": results.get("@event")}}
    return bool(Expression(text, names, status).value())


def ancestors(graph: dict, job: dict) -> set[str]:
    found: set[str] = set()
    waiting = list(job.get("needs") or [])
    while waiting:
        key = waiting.pop()
        if key not in found:
            found.add(key)
            waiting += graph[key].get("needs") or []
    return found


@lru_cache(maxsize=None)
def step_passes(script: str, env: tuple[tuple[str, str], ...]) -> bool:
    bash = find_bash()
    if bash is None:
        pytest.skip("no bash on this machine (CI has one)")
    return subprocess.run([bash, "-e", "-c", script], capture_output=True, timeout=60,
                          env={**dict(env), "PATH": "/usr/bin:/bin"}).returncode == 0


def rendered(value: Any, needs: dict) -> str:
    def one(found: re.Match[str]) -> str:
        result = Expression(found[1], {"needs": needs}, {}).value()
        return {None: "", True: "true", False: "false"}.get(result, result) if not isinstance(result, str) else result

    return re.sub(r"\$\{\{(.*?)\}\}", one, str(value))


def trace(graph: dict, event: str, selection: str, *, ends: dict[str, str] | None = None,
          cancelled_during: str = "", gate: Any = None) -> dict[str, str]:
    """Every job's result. *ends* names what a job that runs ends as;
    *cancelled_during* is the job that is running when the run is cancelled."""
    ends = ends or {}
    results = {"@event": event}
    depth = {key: len(_levels(graph, key)) for key in graph}
    stop = depth[cancelled_during] if cancelled_during else None
    for key in sorted(graph, key=depth.__getitem__):
        job = graph[key]
        needs = {name: {"result": results[name],
                        "outputs": {"selection": selection} if name == "plan" and results[name] == "success" else {}}
                 for name in job.get("needs") or []}
        after = stop is not None and depth[key] > stop
        if not condition_holds(job, results, graph, needs, cancelled=after):
            results[key] = "skipped"
        elif stop == depth[key] and not condition_holds(job, results, graph, needs, cancelled=True):
            results[key] = "cancelled"
        else:
            blocked = key == "plan" and gate is not None and gate(event, needs)
            results[key] = ends.get(key) or ("failure" if blocked or not _summary_passes(job, needs) else "success")
    del results["@event"]
    return results


def _summary_passes(job: dict, needs: dict) -> bool:
    """What a required summary's own step answers; any other job passes."""
    if job.get("if") != "always()":
        return True
    step = job["steps"][0]
    return step_passes(step["run"], tuple((name, rendered(value, needs)) for name, value in step["env"].items()))


def _levels(graph: dict, key: str) -> list[str]:
    """The longest chain of jobs before *key*."""
    return max(([*_levels(graph, need), need] for need in graph[key].get("needs") or []), key=len, default=[])
