"""No orjson release fixes its memory-safety advisories, so none answers here.

2026-12-22: GHSA-x24x-6cph-g679 (a write past the buffer), GHSA-8w9h-qcf8-jg86
(the wrong object key) and GHSA-xx49-6mph-j9xm have no fixed orjson release.
Chroma and the DuckDuckGo search helper import it; Kazma does not. The lock
leaves orjson out and meteorjson-orjson answers ``import orjson`` with
meteorjson, also where pip or an older install left orjson on disk. The
advisories count as reviewed only while that is so: with the real orjson
answering, they are open again (the negative control).
"""

from __future__ import annotations

import importlib.machinery
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from kazma_core.security import dependency_scanner as ds
from kazma_core.security.child_env import tool_child_env

ROOT = Path(__file__).resolve().parents[1]
ORJSON = ("GHSA-x24x-6cph-g679", "GHSA-8w9h-qcf8-jg86", "GHSA-xx49-6mph-j9xm")


def test_the_lock_holds_no_orjson_and_the_base_brings_its_stand_in():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    locked = {p["name"] for p in tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))["package"]}
    assert "orjson" not in locked
    assert {"meteorjson", "meteorjson-orjson", "chromadb"} <= locked
    # Exact: it hooks every import, so a new release is read before it is taken.
    assert "meteorjson-orjson==0.1.0" in project["project"]["dependencies"]
    assert project["tool"]["uv"]["exclude-dependencies"] == ["orjson"]


def test_import_orjson_gives_meteorjson_in_a_fresh_process():
    code = ("import orjson, numpy; print(orjson.__name__); "
            "v = [[[]]] * 200; assert orjson.loads(orjson.dumps(v)) == v; "
            "assert orjson.loads(orjson.dumps(numpy.array([1.0, 2.0]), "
            "option=orjson.OPT_SERIALIZE_NUMPY)) == [1.0, 2.0]")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                          timeout=60, env=tool_child_env())
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "meteorjson"


@pytest.mark.parametrize("vuln_id", ORJSON)
def test_a_leftover_orjson_is_reviewed_only_while_meteorjson_answers(monkeypatch, vuln_id):
    vuln = ds.Vulnerability("orjson", "3.11.9", vuln_id)

    def answered_by(name: str, origin: str) -> None:
        spec = importlib.machinery.ModuleSpec(name, None, origin=origin)
        monkeypatch.setattr(ds.importlib.util, "find_spec", lambda _name: spec)

    answered_by("orjson", "/site-packages/_meteorjson_orjson/orjson/__init__.py")
    assert ds.review_of(vuln) is ds.REVIEWED_ADVISORIES[vuln_id]
    answered_by("meteorjson", "/site-packages/meteorjson/__init__.py")  # already imported
    assert ds.review_of(vuln) is ds.REVIEWED_ADVISORIES[vuln_id]

    # Negative controls: the real orjson, and an answer that cannot be read.
    answered_by("orjson", "/site-packages/orjson/__init__.py")
    assert ds.review_of(vuln) is None
    assert ds.DependencyReport(1, [vuln]).open_vulnerabilities == [vuln]

    def unreadable(_name: str):
        raise ValueError("orjson.__spec__ is None")

    monkeypatch.setattr(ds.importlib.util, "find_spec", unreadable)
    assert ds.review_of(vuln) is None
