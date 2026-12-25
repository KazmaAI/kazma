"""scripts/prepush.py: which CI job runs a changed test, and what is said of one that no job is known to run.

``tests/test_prepush.py`` says what the other files over that script hold.
"""
from __future__ import annotations

import contextlib
import io
import os
import platform
import re
import sys
from pathlib import Path

import pytest

from tests._prepush import REPO, _run_main, prepush


SLOW = "import pytest\n@pytest.mark.slow\ndef test_long(): pass\n"


SKIPPED = "import pytest\n@pytest.mark.skip(reason='x')\ndef test_a(): pass\n"


_ALWAYS = "@pytest.mark.skip(reason='always')\n"
_FAILS = "def test_a(): assert False\n"
_PG = "@pytest.mark.postgres\n"
#: A test that every job skips, by the way the mark came to it.
_DEAD = {
    "direct": _ALWAYS + _FAILS,
    "for a database": _ALWAYS + _PG + _FAILS,
    "a name of its own": "skip_db = pytest.mark.skip(reason='always')\n@skip_db\n" + _PG + _FAILS,
    "an alias of mark": "from pytest import mark as m\n@m.skip(reason='always')\n" + _PG + _FAILS,
    "its only case": "@pytest.mark.parametrize('n', [pytest.param(1, marks=pytest.mark.skip)])\n" + _PG + "def test_a(n): assert False\n",
    "its class": _ALWAYS + "class TestA:\n    " + _PG + "    def test_a(self): assert False\n",
    "its module": "pytestmark = [pytest.mark.postgres, pytest.mark.skip]\n" + _FAILS,
    "a hook": _PG + "def test_hooked(): assert False\n",
    "a class in it": "class TestOut:\n    " + _ALWAYS + "    class TestA:\n        " + _PG + "        def test_a(self): assert False\n",
    "either way": "pytestmark = pytest.mark.skip if os.name == 'nt' else [pytest.mark.skip, pytest.mark.postgres]\n" + _PG + _FAILS,
    "and, or": "pytestmark = (os.name and pytest.mark.skip) or []\n" + _PG + _FAILS,
    "unittest": "import unittest\nclass TestA(unittest.TestCase):\n    @unittest.skip('always')\n    def test_a(self): assert False\n",
}
#: Tests that skip here and that a job may run.
_ALIVE = {
    "needs a server": "@pytest.mark.skipif(not os.environ.get('KAZMA_DATABASE_URL'), reason='x')\n" + _PG + _FAILS,
    "a class that asks for the job's setting":
        "@(pytest.mark.skip if not os.getenv('KAZMA_TEST_ALLOW_REAL_DB') else lambda c: c)\nclass TestA:\n    " + _PG + "    def test_a(self): pass\n",
    "unless armed": "@(pytest.mark.skip if os.getenv('KAZMA_TEST_SECOND_LOCK') != 'armed' else lambda c: c)\n" + _PG + _FAILS,
    "a module that asks": "pytestmark = [] if os.getenv('KAZMA_TEST_ALLOW_REAL_DB') else [pytest.mark.skip]\n" + _PG + _FAILS,
    "a module that asks, with or": "pytestmark = (os.getenv('KAZMA_TEST_ALLOW_REAL_DB') and []) or (not os.getenv('KAZMA_TEST_ALLOW_REAL_DB') and pytest.mark.skip) or []\n" + _PG + _FAILS,
    "in its body": _PG + "def test_a(): pytest.skip('no server')\n",
    "a database test": _PG + _FAILS,
}


#: Beside the tests: a helper they import, which sees the job's system as they do, and a conftest and a module of the
#: product, which keep what they found on this one.
_ASKED_ELSEWHERE = {
    "tests/_helpers.py": "import os, sys, shutil\nON_LINUX = sys.platform == 'linux'\nNO_TOOL = shutil.which('no-such-tool') is None\n"
                         "def on_linux():\n    return os.name == 'posix'\n",
    "tests/conftest.py": "import os, sys\nsys.path.insert(0, os.getcwd())\nON_LINUX = sys.platform.startswith('linux')\nGUESSED = ON_LINUX and len(sys.argv) > 0\n",
    "product.py": "import os\nHERE = os.name == 'nt'\n",
}
#: Skips that hang on the system, by what the Linux job does with the test, asked from a Windows PC.
_ON_LINUX = {
    "skips": {
        "a condition": "@pytest.mark.skipif(sys.platform == 'linux', reason='x')\n",
        "os.name": "@pytest.mark.skipif(os.name != 'nt', reason='x')\n",
        "as text": "@pytest.mark.skipif(\"sys.platform == 'linux'\", reason='x')\n",
        "by name": "@pytest.mark.skipif(condition=os.name in ('posix', 'java'), reason='x')\n",
        "its own name": "WIN = sys.platform == 'win32'\nwindows = pytest.mark.skipif(not WIN, reason='x')\n@windows\n",
        "the module": "pytestmark = pytest.mark.skip('x') if sys.platform.startswith('linux') else []\n",
        "platform.system": "import platform\npytestmark = [pytest.mark.skip('x')] if platform.system() == 'Linux' else []\n",
        "under an if": "if os.name == 'posix':\n    pytestmark = pytest.mark.skip('x')\n",
        "a helper's": "from _helpers import ON_LINUX\n@pytest.mark.skipif(ON_LINUX, reason='x')\n",
        "a conftest's": "from conftest import ON_LINUX\npytestmark = pytest.mark.skip('x') if ON_LINUX else []\n",
        "a conftest's, skipif": "from conftest import ON_LINUX\n@pytest.mark.skipif(ON_LINUX, reason='x')\n",
        "the product's": "import product\n@pytest.mark.skipif(not product.HERE, reason='x')\n",
        "or a tool": "import shutil\n@pytest.mark.skipif(os.name != 'nt' or not shutil.which('cmd'), reason='x')\n",
        "always": "@pytest.mark.skipif(True, reason='x')\n",
        "unittest": "import unittest\n@unittest.skipUnless(sys.platform == 'win32', 'x')\n",
    },
    "runs": {
        "a condition": "@pytest.mark.skipif(sys.platform == 'win32', reason='x')\n",
        "os.name": "@pytest.mark.skipif(os.name == 'nt', reason='x')\n",
        "as text": "@pytest.mark.skipif(\"sys.platform == 'win32'\", reason='x')\n",
        "the module": "pytestmark = pytest.mark.skip('x') if not sys.platform.startswith('linux') else []\n",
        "a helper's": "from _helpers import ON_LINUX\npytestmark = [] if ON_LINUX else [pytest.mark.skip]\n",
        "a conftest's": "from conftest import ON_LINUX\npytestmark = [] if ON_LINUX else [pytest.mark.skip]\n",
        "the product's": "import product\npytestmark = pytest.mark.skip('x') if product.HERE else []\n",
        "a tool alone": "import shutil\n@pytest.mark.skipif(shutil.which('no-such-tool') is None, reason='x')\n",
        "a setting alone": "@pytest.mark.skipif(not os.environ.get('KAZMA_NO_SUCH'), reason='x')\n",
        "a tool of this one": "import shutil\n@pytest.mark.skipif(os.name == 'nt' and not shutil.which('no-such-tool'), reason='x')\n",
    },
    "nobody can say": {
        "and a tool": "import shutil\n@pytest.mark.skipif(os.name != 'nt' and not shutil.which('no-such-tool'), reason='x')\n",
        "a tool's mark": "import shutil\npytestmark = [] if shutil.which('no-such-tool') else [pytest.mark.skip]\n",
        "a helper's tool": "from _helpers import NO_TOOL\npytestmark = [pytest.mark.skip] if NO_TOOL else []\n",
        "a helper's function": "from _helpers import on_linux\n@pytest.mark.skipif(on_linux(), reason='x')\n",
        "a conftest's guess": "from conftest import GUESSED\n@pytest.mark.skipif(GUESSED, reason='x')\n",
        "one case": "@pytest.mark.parametrize('n', [pytest.param(1, marks=pytest.mark.skipif(os.name != 'nt', reason='x'))])\n",
        "whole, as it is imported": "if sys.platform != 'win32':\n    pytest.skip('x', allow_module_level=True)\n",
        "a module of Windows": "pytest.importorskip('winreg')\n",
        "a module of Linux": "pytest.importorskip('fcntl')\n",
    },
}


def test_the_files_of_a_named_set_are_the_jobs_wherever_they_are_asked_for(monkeypatch):
    """postgres_suite.SETS was read by the choice of jobs alone: the plan left out the job that runs those files."""
    import postgres_suite

    text = (REPO / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    inputs = prepush.workflow_tests()
    assert set(re.findall(r"postgres_suite\.py --set (\w+)", text)) == set(postgres_suite.SETS)
    assert inputs["second-lock-pgvector"] == set(postgres_suite.SETS["second_lock"])
    name = "tests/test_pg_second_lock_arming.py"
    # Neither has a list of its own: a file added to the set is in both.
    monkeypatch.setitem(postgres_suite.SETS, "second_lock", ("tests/test_planted.py",))
    inputs = prepush.workflow_tests()
    assert inputs["second-lock-pgvector"] == {"tests/test_planted.py"}
    monkeypatch.setattr(prepush, "SPECIALISTS", {"second-lock-pgvector": ()})
    assert prepush.specialists([], [], inputs) == {"second-lock-pgvector": False}
    assert not prepush.specialists([], [name], inputs)["second-lock-pgvector"]


def test_a_job_names_a_file_only_where_it_runs_it(monkeypatch, tmp_path):
    """The Tests job says a path in a message, and was credited with every slow test of that file."""
    import yaml

    flow = yaml.safe_load((REPO / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    named = prepush._named_in_ci()
    anchors = [job for job in flow["jobs"] if job.startswith("runtime-compatibility-")]  # their steps are another's, by an alias
    for job, about in flow["jobs"].items():
        runs = set()
        for step in about.get("steps") or []:
            for line in str(step.get("run") or "").replace("\\\n", " ").splitlines():
                if line.split()[:3] == ["python", "-m", "pytest"]:
                    runs.update(word.strip("\"'") for word in line.split() if word.strip("\"'").startswith("tests/"))
        assert job in anchors or {entry for entry in named[job]} == runs or job == "second-lock-pgvector", job
    text = (REPO / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert "tests/test_docx_rtl_visual.py would skip" in text and not named["tests"]
    # What is no command, each in a job of its own.
    file = "tests/test_x.py"
    (tmp_path / ".github/workflows").mkdir(parents=True)
    (tmp_path / ".github/workflows/ci.yml").write_text(f"""jobs:
  message:
    steps:
      - run: |
          echo "python -m pytest {file}"
          echo "::error::{file} would skip"
  comment:
    steps:
      # python -m pytest {file}
      - run: python -m build  # {file}
  filter:
    paths:
      - {file}
    if: contains(github.event.paths, '{file}')
  after:
    steps:
      - run: |
          python -m pytest tests/test_y.py -q
          cat {file}
  bare:
    steps:
      - run: pytest tests/test_y.py
      - run: python3 -X dev -m pytest tests/test_z.py
  runs:
    steps:
      - run: |
          FAST=1 python -m pytest -q tests/test_y.py \\
            {file}::test_a -v | tee log
""", encoding="utf-8")
    monkeypatch.setattr(prepush, "REPO", tmp_path)
    assert prepush._named_in_ci() == {"message": set(), "comment": set(), "filter": set(), "after": {"tests/test_y.py"},
                                      "bare": {"tests/test_y.py", "tests/test_z.py"},
                                      "runs": {"tests/test_y.py", f"{file}::test_a"}}
