"""scripts/gate_scan.py finds the test functions that read the checkout or a register.

A handoff runs these and leaves the rest of their files to CI, so one it
misses is a red pull request. Each way a test can come to such a read has a
case, with a control beside it that does not.
"""
from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]


def _load(name: str):
    if str(REPO / "scripts") not in sys.path:
        sys.path.append(str(REPO / "scripts"))
    spec = importlib.util.spec_from_file_location(name + "_scanned", REPO / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


gate_scan = _load("gate_scan")
TOPS = ("kazma-core/", "kazma-ui/")
HELPERS = {
    "tests/_sources.py": 'from pathlib import Path\nROOT = Path(__file__).parents[1]\nNUMBER = 1\n'
                         'def _all():\n    return ROOT.rglob("*.py")\ndef product():\n    return _all()\ndef quiet():\n    return 1\n',
    "tests/_second.py": "from tests._sources import product\ndef again():\n    return product()\n",
    "tests/_x_space_cases.py": "CASES = {}\ndef make():\n    return 1\n",
    "tests/_shared_cases.py": 'from tests._sources import product\ndef test_shared():\n    product()\ndef test_plain():\n    pass\n',
}
SCRIPTS = {
    "scripts/generate_x.py": 'import subprocess\nlist = lambda: subprocess.run(["git", "ls-files"])\n',
    "scripts/refresh.py": 'from pathlib import Path\nROOT = Path(__file__).parents[1]\ndef pending():\n    return ROOT.glob("x/*")\ndef parse(t):\n    return t\n',
    "scripts/quiet.py": "x = 1\n",
}


def scan(text: str, changed=(), **more: str):
    tests = {"tests/test_a.py": text, **{f"tests/{name}.py": other for name, other in more.items()}}
    return gate_scan.Scan(tests, HELPERS, SCRIPTS, TOPS, changed)


def _source(text: str, **more: str) -> list[str]:
    return scan("from pathlib import Path\n" + text, **more).source_tests().get("tests/test_a.py", [])


PLAIN = "\ndef test_plain(tmp_path):\n    list(tmp_path.rglob('*'))\n"

READS = {
    "a constant by any name": 'HERE = Path(__file__).parents[1]\nT = HERE / "templates"\ndef test_x():\n    list(T.rglob("*.html"))',
    "over several lines": 'UI = (\n    Path(__file__).parent\n    / "x"\n)\ndef test_x():\n    sorted(\n        (UI / "js")\n        .glob("*.js"))',
    "a default argument": 'HERE = Path(__file__)\ndef find(root=HERE):\n    return list(root.rglob("*.py"))\ndef test_x():\n    find()',
    "an argument of a helper": 'HERE = Path(__file__)\ndef find(top):\n    for p in top.rglob("*.py"): pass\ndef test_x():\n    find(HERE)',
    "a loop": 'R = Path(__file__)\ndef test_x():\n    for base in (R / "a", R / "b"):\n        list(base.rglob("*.py"))',
    "a returned folder": 'def top():\n    return Path(__file__).parent\ndef test_x():\n    root = top()\n    list(root.iterdir())',
    "a path from the top": 'def test_x():\n    list(Path("kazma-ui/kazma_ui/static").rglob("*.js"))',
    "a package's own file": 'import kazma_ui\ndef test_x():\n    list(Path(kazma_ui.__file__).parent.rglob("*.py"))',
    "a function's file": 'import inspect\ndef test_x():\n    root = Path(inspect.getfile(Thing)).parent\n    sorted(root.rglob("*.py"))',
    "os.walk": 'import os\nR = Path(__file__)\ndef test_x():\n    list(os.walk(R))',
    "git": 'import subprocess\ndef test_x():\n    subprocess.run(["git", "grep", "-l", "x"])',
    "a list made at import": 'R = Path(__file__)\nFILES = sorted(R.rglob("*.py"))\ndef test_x():\n    assert FILES',
    "a list filled at import": 'R = Path(__file__)\nFILES = []\nfor p in R.rglob("*.py"):\n    FILES.append(p)\ndef test_x():\n    assert FILES',
    "a parametrize list": 'import pytest\nR = Path(__file__)\ndef every():\n    return list(R.rglob("*.js"))\n@pytest.mark.parametrize("p", every())\ndef test_x(p):\n    pass',
    "a fixture": 'import pytest\nR = Path(__file__)\n@pytest.fixture\ndef sources():\n    return list(R.rglob("*.py"))\ndef test_x(sources):\n    pass',
    "a helper": "from tests._sources import product\ndef test_x():\n    product()",
    "a helper's helper": "from tests._second import again\ndef test_x():\n    again()",
    "a helper imported in the test": "def test_x():\n    from tests._sources import product\n    product()",
    "a helper as a module": "from tests import _sources\ndef test_x():\n    _sources.product()",
    "a helper's folder": 'from tests._sources import ROOT\ndef test_x():\n    list((ROOT / "a").glob("*"))',
    "a script by its path": 'GEN = "scripts/generate_x.py"\ndef test_x():\n    run(GEN)',
    "a function's source": "import inspect\nfrom kazma_ui import app\ndef test_x():\n    inspect.getsource(app.f)",
    "the route table": "def test_x(app):\n    for route in app.routes: pass",
    "a file by a computed name": 'R = Path(__file__)\ndef test_x():\n    for n in "ab":\n        (R / "x" / f"{n}.py").read_text()',
    "a script's function": "from scripts import refresh\ndef test_x():\n    refresh.pending()",
}


@pytest.mark.parametrize("text", READS.values(), ids=READS)
def test_a_test_that_reads_the_checkout_is_found_however_it_does(text):
    assert _source(text + PLAIN) == ["test_x"]


@pytest.mark.parametrize("text", [
    'def test_x(tmp_path):\n    out = tmp_path / "x"\n    list(out.glob("*"))',
    'R = Path(__file__).parent\ndef test_x():\n    (R / "one.py").read_text()',
    'def test_x(tmp_path):\n    (tmp_path / f"{1}.py").read_text()',
    "from tests._sources import quiet, NUMBER\ndef test_x():\n    quiet()",
    "from tests import _sources\ndef test_x():\n    _sources.quiet()",
    "from scripts import refresh\ndef test_x():\n    refresh.parse('')",
    "from kazma_core.db import refresh\ndef test_x():\n    refresh.pending()",  # the product's module of a script's name
    "from kazma_core.refresh import pending\ndef test_x():\n    pending()",
    'GEN = "scripts/quiet.py"\ndef test_x():\n    run(GEN)',
    "from kazma_ui.routes import x\ndef test_x(app):\n    app.routes.append(x)",
    'CASES = [("git grep --no-index KEY", "--no-index")]\ndef test_x():\n    assert CASES',
])
def test_control_a_test_that_does_not_is_not(text):
    assert _source(text + PLAIN) == []


def test_a_test_written_in_a_string_is_no_test():
    text = 'R = Path(__file__)\nBAD = """\ndef test_ghost():\n    list(R.rglob("*"))\n"""\ndef test_x():\n    list(R.glob("*"))\n'
    assert _source(text) == ["test_x"]


def test_a_class_is_chosen_by_the_method_unless_its_base_or_setup_reads():
    head = "R = Path(__file__)\n"
    methods = "    def test_x(self):\n        self.files()\n    def test_plain(self):\n        pass\n    def files(self):\n        return list(R.rglob('*'))\n"
    assert _source(head + "class TestA:\n" + methods) == ["TestA::test_x"]
    assert _source(head + "class TestA:\n    def setup_method(self):\n        list(R.rglob('*'))\n    def test_x(self):\n        pass\n") == ["TestA::test_x"]
    assert _source(head + "class TestA(Base):\n" + methods) == ["TestA"]  # what a base brings cannot be told apart


def test_what_every_test_of_a_file_runs_chooses_every_test():
    text = "import pytest\nR = Path(__file__)\n@pytest.fixture(autouse=True)\ndef seen():\n    list(R.rglob('*'))\ndef test_x():\n    pass\n"
    assert _source(text + PLAIN) == ["test_plain", "test_x"]


def test_a_test_another_module_holds_is_chosen_where_it_is_collected():
    assert _source("from tests._shared_cases import test_plain, test_shared  # noqa: F401") == ["test_shared"]
    assert _source("from tests._shared_cases import *  # noqa: F403") == ["test_shared"]


def test_a_helper_whose_name_only_starts_like_a_test_is_none():
    """``tests_own`` was chosen where it is imported, and pytest collects no such test."""
    reads = "    return list(REPO.rglob('*.py'))\n"
    assert _source(f"def tests_own():\n{reads}def test_x():\n    assert tests_own()") == ["test_x"]
    assert _source(f"class TestA:\n    def tests_own(self):\n    {reads}") == []


@pytest.mark.parametrize("text", [
    "from kazma_core.agent.tool_registry import TOOL_TIERS\ndef test_x():\n    assert TOOL_TIERS",
    "from kazma_core.agent.tool_registry import TOOL_TIERS as T\ndef test_x():\n    assert T",
    "from kazma_core import store_registry\ndef test_x():\n    assert store_registry.STORES",
    "from kazma_core.store_registry import STORES\ndef test_x():\n    assert STORES",
    "from kazma_core.spaces import approvals, features\ndef test_x():\n    assert features.FEATURES",
    "def test_x():\n    from kazma_core.spaces import tools\n    assert tools.RULES",
    "from kazma_core.settings_validation import _rules\ndef test_x():\n    assert _rules()",
    "from kazma_core.db import row_security\ndef test_x():\n    assert row_security.RULES",
    "from kazma_core.db import row_security as rs\ndef test_x():\n    assert rs.RULES",
    "from kazma_core.db import row_security\ndef test_x(monkeypatch):\n    monkeypatch.setattr(row_security, 'RULES', {})",
    "from tests._x_space_cases import CASES\ndef test_x():\n    assert CASES",
    "from kazma_ui.i18n import TRANSLATIONS\ndef found():\n    return [k for k in TRANSLATIONS]\ndef test_x():\n    assert not found()",
    'PAGES = "docs/website-pages.json"\ndef test_x():\n    assert PAGES',
    "def test_x():\n    from kazma_core.agent.command_catalog import COMMANDS\n    assert COMMANDS",
    "from kazma_core.agent import command_catalog\ndef test_x():\n    assert command_catalog.COMMANDS",
    "from kazma_core.spaces import space_move\ndef test_x():\n    assert ('a.db', 'rows') in space_move.MOVE_RULES",
    "def test_x():\n    from kazma_core.memory.task_queue import INSTALL_TASKS\n    assert INSTALL_TASKS",
    "from kazma_core.memory import task_queue\ndef test_x():\n    assert task_queue.TENANT_TASKS",
    "from kazma_core.memory.task_queue import ROW_NAMED_TASKS as T\ndef test_x():\n    assert T",
])
def test_a_test_that_reads_a_register_is_found_by_the_function(text):
    assert scan(text + PLAIN).register_tests() == {"tests/test_a.py": ["test_x"]}


@pytest.mark.parametrize("text", [
    "MY_TOOL_TIERS_COPY = {}\ndef test_x():\n    assert MY_TOOL_TIERS_COPY",
    "from kazma_core.spaces.featureset import x\ndef test_x():\n    x()",
    "from tests._x_space_cases import make\ndef test_x():\n    make()",  # its maker of a chat, not its table
    "from kazma_core.db import row_security\ndef test_x():\n    assert not row_security.armed()",
    "space_cases_count = 3\ndef test_x():\n    assert space_cases_count",
    "from kazma_core.agent.command_catalog import normalize\ndef test_x():\n    normalize('/x')",  # not its table
    "from kazma_gateway.slash_commands import BOT_MENU_COMMANDS as COMMANDS\ndef test_x():\n    assert COMMANDS",
    "from kazma_core.spaces import space_move\ndef test_x():\n    space_move.export_bundle('s', 'p')",  # it moves a space
    "from kazma_core.memory import task_queue\ndef test_x():\n    task_queue.enqueue('embed')",  # it queues a task
])
def test_control_a_test_that_reads_no_register_is_not(text):
    assert scan(text + PLAIN).register_tests() == {}


def test_the_tests_that_read_a_changed_file_are_named_by_it():
    page, module = "kazma-ui/kazma_ui/static/js/chat.js", "kazma-core/kazma_core/recall.py"
    text = ('from pathlib import Path\nJS = Path(__file__).parent / "chat.js"\ndef test_page():\n    JS.read_text()\n'
            'def test_other():\n    assert "unified_chat.js"\ndef test_use():\n    from kazma_core import recall\n')
    assert scan(text, [page, module, "kazma-core/kazma_core/__init__.py"]).tests_naming() == {page: {"tests/test_a.py": ["test_page"]}}


#: A script that makes a page of committed results, and one it takes a helper from.
PAGE = {
    "scripts/page.py": 'import sys\nfrom pathlib import Path\nfrom reading import limit\nROOT = Path(__file__).parents[1]\n'
                       'SCORES = ROOT / "tests" / "set" / "scores.json"\nRUNS = ROOT / "tests" / "runs"\n'
                       'def quiet():\n    return 1\ndef one(n):\n    return (RUNS / f"answers_{n}.json").read_text()\n'
                       'def render():\n    return SCORES.read_text(), limit()\ndef main(argv):\n    print(render(), one("a"))\n'
                       'if __name__ == "__main__":\n    sys.exit(main(sys.argv))\n',
    "scripts/reading.py": 'from pathlib import Path\ndef told():\n    """As tests/set/told.json says."""\nROOT = Path(__file__).parents[1]\ndef limit():\n    return (ROOT / "tests/set/limits.json").read_text()\n'
                          'FOLDER = ROOT / "tests" / "kept"\nFIRST = ROOT / "tests" / "words" / "first.json"\n',
    "scripts/part.py": 'from pathlib import Path\nimport reading\nKEPT = reading.FOLDER / "kept.json"\nSECOND = reading.FIRST.with_name("second.json")\n'
                       'FIRST = Path("tests") / "words" / "first.json"\nTHIRD = FIRST.with_name("third.json")\nOWN = Path(__file__).parent / "own.json"\n'
                       'def kept():\n    return KEPT\ndef third():\n    return THIRD\ndef own():\n    return OWN\n',
}
LOADED = ('import importlib.util\nfrom pathlib import Path\nROOT = Path(__file__).parents[1]\ndef load():\n'
          '    spec = importlib.util.spec_from_file_location("page", ROOT / "scripts" / "page.py")\n'
          '    module = importlib.util.module_from_spec(spec)\n    spec.loader.exec_module(module)\n    return module\n')
SCORES, LIMITS, RUN = "tests/set/scores.json", "tests/set/limits.json", "tests/runs/answers_dev-2.json"


def _read_by_scripts(text: str, *changed: str) -> dict[str, list[str]]:
    found = gate_scan.Scan({"tests/test_a.py": text}, {}, PAGE, TOPS, changed).tests_naming()
    return {name: tests["tests/test_a.py"] for name, tests in found.items()}


@pytest.mark.parametrize("text", [
    LOADED + "def test_x():\n    assert load().main([]) == 0\ndef test_y():\n    assert load().quiet()\n",
    LOADED + "page = load()\ndef check():\n    return page.main([])\ndef test_x():\n    assert not check()\ndef test_y():\n    assert page.quiet()\n",
    LOADED + "import pytest\n@pytest.fixture\ndef page():\n    return load()\ndef test_x(page):\n    page.main([])\ndef test_y(page):\n    page.quiet()\n",
    LOADED + "import subprocess, sys\ndef test_x():\n    subprocess.run([sys.executable, str(ROOT / 'scripts' / 'page.py')])\ndef test_y():\n    subprocess.run(['git'])\n",
    LOADED + "def test_x():\n    assert load()\ndef test_y():\n    pass\n",  # what it uses of the script is not said
    "def test_x():\n    import page\n    page.main([])\ndef test_y():\n    import page\n    page.quiet()\n",
    "import pytest\n@pytest.fixture\ndef bench():\n    import page\n    return page\ndef test_x(bench):\n    bench.main([])\ndef test_y(bench):\n    bench.quiet()\n",
    LOADED.replace("def load()", "def load(name)").replace('"page", ROOT', "name, ROOT").replace('"page.py"', 'f"{name}.py"')
    + "def test_x():\n    load('page').main([])\ndef test_y():\n    load('page').quiet()\ndef test_z():\n    load('other').main([])\n",
    LOADED + "page = load()\ndef render():\n    import sys\n    return page.render(), page.one('a'), sys\ndef test_x():\n    render()\ndef test_y():\n    page.quiet()\n",
    LOADED + "import subprocess\nSCRIPT = ROOT / 'scripts' / 'page.py'\ndef go(path):\n    subprocess.run([path])\ndef test_x():\n    go(SCRIPT)\n"
    "def test_y():\n    assert load().quiet()\n    subprocess.run(['git', 'status'])\n",
], ids=["loaded", "a helper", "a fixture", "started", "no word", "imported", "imported by a fixture", "a computed name", "a wrapper of its name", "another start beside it"])
def test_what_a_script_reads_names_the_tests_that_use_that_part_of_it(text):
    """A changed result file chose no check of the page made from it: only the script names the file."""
    assert _read_by_scripts(text, SCORES, LIMITS, RUN) == {SCORES: ["test_x"], LIMITS: ["test_x"], RUN: ["test_x"]}


def test_a_file_in_a_borrowed_folder_or_beside_another_is_read():
    """As longmemeval_facts_pilot, memory_bench and sonar_decisions name theirs."""
    text = "import part\ndef test_kept():\n    part.kept()\ndef test_third():\n    part.third()\ndef test_own():\n    part.own()\n"
    assert _read_by_scripts(text, "tests/kept/kept.json", "tests/words/third.json", "scripts/own.json") == {
        "tests/kept/kept.json": ["test_kept"], "tests/words/third.json": ["test_third"], "scripts/own.json": ["test_own"]}
    assert _read_by_scripts(text, "tests/other/kept.json", "tests/other/third.json", "tests/other/own.json") == {}


def test_control_a_script_that_does_not_read_the_file_names_no_test():
    text = LOADED + "def test_x():\n    load().main([])\n"
    assert _read_by_scripts(text, "tests/other/scores.json", "tests/runs/notes.json", "tests/set/other.json", "tests/set/scores.py") == {}
    assert _read_by_scripts("def test_x():\n    import reading\n    reading.told()\n", "tests/set/told.json") == {}  # words about it
    assert _read_by_scripts("def test_x():\n    assert 'what page.py makes'\n", SCORES) == {}
    # ``sys.exit(main())`` under ``__main__`` made every user of ``sys`` one of ``main``.
    assert _read_by_scripts("import sys\ndef load():\n    import page\n    sys.path.pop()\n    return page\ndef test_x():\n    sys.path.pop()\n", SCORES) == {}


#: Scripts a test loads by path that read committed data at no cost: what to call, and a test file that uses it.
READING = {
    "benchmarks_page": (lambda script: script.main(["--check"]), "tests/test_benchmarks_page.py"),
    "longmemeval_facts_pilot": (lambda script: script.pilot_ids("dev"), "tests/test_longmemeval_report_looks.py"),
    "memory_poisoning_bench": (lambda script: script.load_cases(), "tests/test_memory_poisoning_bench.py"),
    "sonar_decisions": (lambda script: script.load_decisions(script.DEFAULT_DECISIONS), "tests/test_sonar_decisions.py"),
    "swarm_routing_bench": (lambda script: script.load_dataset(), "tests/test_swarm_semantic_routing.py"),
}


def test_every_file_a_script_opens_chooses_a_test_of_it(monkeypatch):
    """The scripts are run and say what they read, so a result file one starts to read is asked for here too."""

    def recording(real):
        def read(self, *args, **kwargs):
            seen.add(self)
            return real(self, *args, **kwargs)
        return read

    read = {}
    for script, (call, _) in READING.items():
        module, seen = _load(script), set()
        with monkeypatch.context() as patch:
            for name in ("read_text", "read_bytes", "open"):
                patch.setattr(Path, name, recording(getattr(Path, name)))
            assert call(module) is not None
        read[script] = {path.relative_to(REPO).as_posix() for path in seen if path.is_relative_to(REPO) and path.suffix != ".py"}
        assert read[script], script
    assert {f"tests/fixtures/{name}" for name in ("documents/fidelity_thresholds.json", "memory_bench/product_measures.json",
                                                  "guide_bench/published.json", "beam/answers_1M_d2.json")} <= read["benchmarks_page"]
    tests = {name: (REPO / name).read_text(encoding="utf-8") for _, name in READING.values()}
    scripts = {path.relative_to(REPO).as_posix(): path.read_text(encoding="utf-8") for path in (REPO / "scripts").glob("*.py")}
    unread = "tests/fixtures/chat_titles.json"
    found = gate_scan.Scan(tests, {}, scripts, ("kazma-core/",), sorted(set().union(*read.values(), {unread}))).tests_naming()
    assert [(script, name) for script, names in read.items() for name in sorted(names) if not found.get(name, {}).get(READING[script][1])] == []
    check = READING["benchmarks_page"][1]
    assert all("test_the_page_says_what_the_results_say" in found[name][check] for name in read["benchmarks_page"])
    assert unread not in found


def test_a_file_this_python_cannot_read_is_run_whole():
    assert scan("R = Path(__file__)\nlist(R.rglob('*'))\ndef test_x(:\n").unread == ["tests/test_a.py"]
    # Control: a file with no sign of a rule check is not read, which is not the same.
    assert scan("def test_x():\n    assert 1 + 1 == 2\n").unread == []


def test_a_part_declared_to_read_no_rule_is_passed_over_and_the_rest_of_its_file_is_not(monkeypatch):
    text = ("import inspect\ndef sent(f):\n    return inspect.getsource(f)\ndef test_does():\n    sent(len)\n"
            "def test_rule():\n    inspect.getsource(len)\n")
    assert _source(text) == ["test_does", "test_rule"]
    monkeypatch.setattr(gate_scan, "NO_RULE", {"tests/test_a.py": {"sent": "sends it to a child"}})
    assert _source(text) == ["test_rule"]


def test_every_part_declared_to_read_no_rule_is_there_and_shows_a_sign():
    for name, parts in gate_scan.NO_RULE.items():
        module = gate_scan.parse((REPO / name).read_text(encoding="utf-8"), TOPS)
        for part, reason in parts.items():
            text = module.sources[part]
            assert reason and (gate_scan.reads_a_register(text) or gate_scan.shows(text, gate_scan.SOURCE)), (name, part)


def test_a_slow_test_is_left_out_as_the_runner_leaves_it_out():
    text = ('import pytest\nR = Path(__file__)\n@pytest.mark.slow\ndef test_long():\n    list(R.rglob("*"))\n'
            'class TestA:\n    @pytest.mark.slow\n    def test_long(self):\n        list(R.rglob("*"))\ndef test_x():\n    list(R.rglob("*"))\n')
    assert _source(text) == ["test_x"]
    assert _source("pytestmark = pytest.mark.slow\n" + text) == []
    # Control: a case of a parametrize list is slow, and the test runs with its other cases.
    some = 'import pytest\n@pytest.mark.parametrize("n", [1, pytest.param(2, marks=pytest.mark.slow)])\ndef test_x(n):\n    list(Path(__file__).parent.rglob("*"))\n'
    assert _source(some) == ["test_x"]


MARKED = '''
import unittest
import pytest
from pytest import mark
late = pytest.mark.slow
@pytest.mark.slow
def test_mark(): pass
@mark.slow
def test_short(): pass
@late
def test_alias(): pass
@pytest.mark.slow(reason="x")
async def test_called(): pass
@pytest.mark.parametrize("n", [1, pytest.param(2, marks=pytest.mark.slow)])
def test_cases(n): pass
@pytest.mark.parametrize("n", [1])
def test_quick(n): "pytest.mark.slow"
@pytest.mark.slow
class TestAll:
    def test_a(self): pass
class TestOwn:
    pytestmark = [pytest.mark.slow]
    def test_b(self): pass
class TestSome:
    @pytest.mark.slow
    def test_c(self): pass
    def test_d(self): pass
class Old(unittest.TestCase):
    @pytest.mark.slow
    def test_e(self): pass
if True:
    @pytest.mark.slow
    def test_under_if(): pass
'''


def test_the_marks_read_here_are_the_ones_pytest_gives(tmp_path):
    """The handoff says from these which changed tests no CI job runs."""
    path = tmp_path / "test_marked.py"
    path.write_text(MARKED, encoding="utf-8")
    (tmp_path / "pytest.ini").write_text("[pytest]\nmarkers = slow: x\n", encoding="utf-8")
    done = subprocess.run([sys.executable, "-P", "-m", "pytest", "--collect-only", "-q", "-m", "slow", "-p", "no:cacheprovider",
                           "-c", str(tmp_path / "pytest.ini"), path.name], cwd=tmp_path, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    slow = {line.partition("::")[2] for line in done.stdout.splitlines() if "::" in line}
    assert "test_mark" in slow and "test_cases[2]" in slow, done.stdout + done.stderr
    tests, found = gate_scan.marked(MARKED, "slow")
    assert {test.replace("[...]", "[2]") for test in found} == slow
    assert {"test_quick", "test_cases", "TestSome::test_d"} <= tests - found
    assert gate_scan.marked("pytestmark = pytest.mark.slow\n" + MARKED, "slow")[1] >= {"*", "test_quick", "TestSome::test_d"}
    assert gate_scan.marked("from pytest import mark as m\n@m.slow\ndef test_x(): pass\n", "slow")[1] == {"test_x"}
    assert gate_scan.marked("from x import mark as m\n@m.slow\ndef test_x(): pass\n", "slow")[1] == set()
    # A mark some systems get says nothing of every system; one beside a condition does.
    for given, certain in (("MARK if os.name == 'nt' else []", False), ("[] if os.name == 'nt' else [MARK]", False),
                           ("[MARK, pytest.mark.skipif(1 if A else 2, reason='x')]", True)):
        text = f"pytestmark = {given.replace('MARK', 'pytest.mark.slow')}\ndef test_x(): pass\n"
        assert gate_scan.marked(text, "slow")[1] == ({"*", "test_x"} if certain else set()), given
    assert gate_scan.marked("def test_x(:", "slow") == (set(), set())
    # Every test of a unittest class slow is a file wholly slow; a class that inherits tests is not known to be.
    late = "import pytest\nclass Old({}):\n    @pytest.mark.slow\n    def test_e(self): pass\n"
    for base, whole in {"unittest.TestCase": True, "Cases": False}.items():
        tests, found = gate_scan.marked(late.format(base).replace("Old", "TestOld"), "slow")
        assert found == {"TestOld::test_e"} and (tests <= found) is whole


def test_the_cache_answers_the_same_and_only_for_the_same_text(tmp_path, monkeypatch):
    cache = tmp_path / "cache" / "scan.json"
    text = "from pathlib import Path\n" + READS["a parametrize list"] + PLAIN

    def ask(text):
        read = gate_scan.Scan({"tests/test_a.py": text}, HELPERS, SCRIPTS, TOPS, ["x/a.js"], cache)
        return read.source_tests(), read.register_tests(), read.tests_naming()

    first = ask(text)
    assert first[0] == {"tests/test_a.py": ["test_x"]} and cache.is_file()
    monkeypatch.setattr(gate_scan, "parse", lambda *a: pytest.fail("read again"))
    assert ask(text) == first
    parsed = []
    monkeypatch.setattr(gate_scan, "parse", lambda text, tops: parsed.append(1) or gate_scan.Module(text, tops))
    assert ask(text.replace("test_x", "test_y"))[0] == {"tests/test_a.py": ["test_y"]} and len(parsed) == 1
    cache.write_text("{broken")
    assert ask(text) == first and len(parsed) > 1


#: What a pattern built from a file's name could read over and over: the words, quotes, slashes and spaces it is made of.
_HOSTILE = ("ROOT", "ROOT_", "REPO ", "ROOT / ", " ", '"', '"/', '" / ', '" / "', "set", "set/", "fixtures/set/", '"fixtures" / "set" / ',
            "x_1.json", "/x_1.json", "a", "_", "{", 'f"{', "\n")


def _patterns_built(monkeypatch) -> list[re.Pattern[str]]:
    """Every pattern of gate_scan.py that is no literal of it (the regex sweep reads those):
    of the signs, and of a file at the top of the checkout, in a folder and in one two deep."""
    from tests.test_regex_sweep import regex_literals

    made: list[re.Pattern[str]] = []
    compiled = re.compile
    with monkeypatch.context() as watched:
        watched.setattr(re, "compile", lambda pattern, flags=0: made.append(compiled(pattern, flags)) or made[-1])
        scan = _load("gate_scan")
        for name in ("x_1.json", "set/x_1.json", "tests/fixtures/set/x_1.json"):
            scan.DataFile(name)
            scan.names_file(name)
    literals = {literal.pattern for literal in regex_literals([REPO / "scripts/gate_scan.py"])}
    return [pattern for pattern in dict.fromkeys(made) if pattern.pattern not in literals]


def _grows(pattern: re.Pattern[str]) -> list[str]:
    """The inputs that cost *pattern* more than their length does, by the engine's steps: never by a clock."""
    from tests._regex_work import steps

    return [start + unit for unit in _HOSTILE for start in ("", "ROOT", '"set"')
            if steps(pattern, start + unit * 256) > 6 * steps(pattern, start + unit * 64)]


def test_every_pattern_the_scan_builds_reads_a_long_text_once(monkeypatch):
    built = _patterns_built(monkeypatch)
    assert len(built) > 30 and any("ROOT|REPO)[A-Z_]" in pattern.pattern for pattern in built)
    assert {pattern.pattern: grown for pattern in built if (grown := _grows(pattern))} == {}
    # Control: as a file at the top of the checkout was looked for, every ROOT of a word read the rest of it again.
    assert "ROOT" in _grows(re.compile(r"""(?<![\w.-])\b\w*(?:ROOT|REPO)\w*\s*/\s*["']x_1\.json["']"""))


def test_a_script_named_by_its_path_is_found_as_before_its_name_had_a_longest():
    """The pattern is linear either way: the bound is for the code scan, whose rule names a repeat with none after a lookbehind."""
    unbounded = re.compile(r"""(?<![\w.-])(\w+)\.py["']""")
    names = subprocess.run(["git", "ls-files", "*.py"], cwd=REPO, capture_output=True, text=True, encoding="utf-8", check=True).stdout.splitlines()
    found = 0
    for name in names:
        text = (REPO / name).read_text(encoding="utf-8", errors="replace")
        said = gate_scan._PYTHON_FILE.findall(text)
        assert said == unbounded.findall(text), name
        found += len(said)
    assert len(names) > 4000 and found > 5000
    # Control: a name past the bound is where they part.
    assert unbounded.findall("a" * 300 + '.py"') and not gate_scan._PYTHON_FILE.findall("-" + "a" * 300 + '.py"')
