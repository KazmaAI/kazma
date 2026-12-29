"""Extra controls for the engine upgrade. Only fake commands run."""
from __future__ import annotations

import subprocess

import pytest

from kazma_cli import setup, update
from kazma_core import container_engine_setup as ces
from tests.test_container_engine_update import _STUBS, _bash


@pytest.fixture
def packages(tmp_path):
    def call(mode, *, stubs=_STUBS, token="a" * 32, target="docker-ce=2"):
        def run(argv, **kw):
            assert kw["timeout"] == (1800 if mode in ("download", "install") else 180)
            body = kw["input"].decode().replace("exec 9</etc/apt", "exec 9</dev/null").replace("/var/cache/", "./")
            script = "scenario=newer\nexport TMPDIR=.\n" + stubs + body
            return subprocess.run([_bash(), "-s", "--", *argv[9:]], input=script.encode(), capture_output=True,
                                  cwd=tmp_path, timeout=12, check=False)

        return ces._packages(run, mode, token, target)
    return call


@pytest.mark.parametrize("bad", ["short", "g" * 32, "1" * 33])
def test_token(packages, bad, tmp_path):
    before = set(tmp_path.iterdir())
    assert packages("download", token=bad)[0]
    assert set(tmp_path.iterdir()) == before


@pytest.mark.parametrize("change,words", [
    ("version", "Unsupported package changes"), ("Conf foreign", "Unsupported package changes"),
    ("Remv docker-ce", "Unsupported package changes"), ("Purg other", "Unsupported package changes"),
    ("suite", "Wrong Docker source"), ("target", "Release changed"),
])
def test_plan(packages, change, words):
    stubs = _STUBS
    if change == "version":
        stubs = stubs.replace("[1] (2 Docker)", "[1] (3 Docker)")
    elif change == "suite":
        stubs = stubs.replace("noble/stable", "noble/test")
    elif change != "target":
        stubs = stubs.replace('if [[ $scenario == extra ]]', f'echo "{change}"; if [[ $scenario == extra ]]')
    code, text = packages("download", stubs=stubs, target="docker-ce=3" if change == "target" else "docker-ce=2")
    assert code and words in text and "--download-only" not in text and "mark unhold" not in text


def test_snapshot(packages):
    # Success hides stderr. Make the stand-ins reject any change to the transaction.
    stubs = _STUBS.replace('mkdir() {', 'mkdir() { [[ $2 != "$tmp" || "$*" == "-m 700 $tmp" ]] || exit 20;')
    stubs = stubs.replace('echo "get $*"', """
    if [[ " $* " == *" install "* ]]; then
      [[ " $* " == *" --no-install-recommends "* ]] || exit 21
    fi
    echo "get $*"
    """.strip())
    assert packages("download", stubs=stubs)[0] == 0
    stubs = stubs.replace('echo "get $*"', '[[ " $* " != *" update "* ]] || exit 22; echo "get $*"')
    assert packages("install", stubs=stubs)[0] == 0


def test_failed_hold_survives_for_recovery(packages, tmp_path):
    assert packages("download")[0] == 0
    stubs = _STUBS.replace("apt-mark() {", 'apt-mark() { [[ $1 != hold ]] || return 1;')
    assert packages("install", stubs=stubs)[0]
    assert list(tmp_path.glob("kazma-*/unheld"))
    assert packages("recover")[0] == 0


def test_signal_handlers_cover_install_and_cleanup():
    script = ces._asset("upgrade-engine.sh")
    assert script.index("trap 'exit 130' INT TERM HUP") < script.index("apt-mark unhold")
    assert script.index("cleanup()") < script.index("trap '' INT TERM HUP") < script.index("then hold || {")
    assert "trap cleanup EXIT" in script


@pytest.mark.parametrize("case,words", [
    ("docjob", "Kazma is busy"), ("offline", "Docker did not answer"), ("download", "Interrupted"), ("no_download", "Nothing was changed"),
    ("no_install", "Installation interrupted"), ("locked", "still be running"),
    ("unhealthy", "Not stably running: search"), ("empty", "Docker did not answer"),
])
def test_outcome(case, words, monkeypatch):
    calls, output = [], []

    def run(argv, **kw):
        mode = argv[9]
        calls.append(mode)
        if mode == case == "download":
            raise KeyboardInterrupt
        if mode == "recover" and case == "locked":
            return subprocess.CompletedProcess(argv, 75, b"", b"busy")
        replies = {"preview": "PLAN 1 docker-ce=2", "versions": "CURRENT", "download": "DOWNLOADED",
                   "install": "UPGRADED", "recover": "held", "discard": "done"}
        response = replies[mode]
        if case == "no_" + mode or (case == "locked" and mode == "install"):
            response = "truncated"
        return subprocess.CompletedProcess(argv, 0, ("row\n" * 5 + response).encode(), b"")

    def docker(*args, **kw):
        calls.append("ps")
        if case == "docjob":
            return 0, "kazma-docjob-a Up"
        if case == "offline" or (case == "empty" and "install" in calls):
            return 1, ""
        if case == "empty":
            return 0, ""
        return 0, "search Up (unhealthy)" if "install" in calls else "search Up"

    monkeypatch.setattr(ces, "_docker", docker)
    monkeypatch.setattr(ces, "_stop_helpers_current", lambda: True)
    monkeypatch.setattr(ces, "egress_rules_in_effect", lambda run: True)
    monkeypatch.setattr(ces, "time", type("Clock", (), {"sleep": lambda n: None,
                                                       "monotonic": iter(range(0, 600, 40)).__next__}))
    assert ces.check_engine_versions(run, output.append, confirm=lambda: True, refusal=lambda _: "") == 1
    assert words in " ".join(output) and "Not stably running: ." not in " ".join(output)
    if case == "offline":
        assert "download" not in calls
    else:
        assert calls.count("discard") == 1
    if case == "docjob":
        assert "install" not in calls
    if case == "locked":
        assert calls.count("recover") == 1 and "versions" not in calls
    if case == "no_install":
        assert calls[-2:] == ["ps", "ps"] and "versions" in calls


@pytest.mark.parametrize("state,before,closing,offline", [
    ("UPDATE_AVAILABLE", "search Up", "The containers are back. To finish an update named above, run kazma setup engine --upgrade.", False),
    ("CURRENT", "search Up", "The containers are back. The lines above name the next step, if there is one.", False),
    ("REPAIR_NEEDED", "search Up", "The containers are back. The lines above name the next step, if there is one.", False),
    ("UPDATE_AVAILABLE", "", "To finish an update named above, run kazma setup engine --upgrade.", False),
    ("UPDATE_AVAILABLE", "search Up", "Follow the repair steps above first. Once those checks pass, run kazma setup engine --upgrade.", True),
])
def test_last_line_after_a_failed_install(state, before, closing, offline, monkeypatch):
    output = []
    replies = {"preview": "PLAN 1 docker-ce=2", "versions": "row\n" * (2 if state == "REPAIR_NEEDED" else 0) + state,
               "download": "DOWNLOADED", "install": "cut off", "recover": "held", "discard": "done"}
    calls = []
    ticks = iter(range(0, 600, 60))
    monkeypatch.setattr(ces, "_docker", lambda *a, **kw: (1, "") if offline and "install" in calls else (0, before))
    monkeypatch.setattr(ces, "_stop_helpers_current", lambda: True)
    monkeypatch.setattr(ces, "egress_rules_in_effect", lambda run: True)
    monkeypatch.setattr(ces, "time", type("Clock", (), {"sleep": lambda n: None, "monotonic": lambda: next(ticks)}))

    def run(argv, **kw):
        calls.append(argv[9])
        return subprocess.CompletedProcess(argv, 0, ("row\n" * 5 + replies[argv[9]]).encode(), b"")

    assert ces.check_engine_versions(run, output.append, confirm=lambda: True, refusal=lambda _: "") == 1
    if offline:
        assert "Docker did not answer. Run kazma setup engine --check." in output[:-1]
    assert output[-1] == closing


def test_running_without_guard(monkeypatch):
    monkeypatch.setattr(setup, "_other_engine", lambda: "")
    monkeypatch.setattr(update, "_find_git_root", lambda: "fake")
    monkeypatch.setattr(update, "_load_guard", lambda root: None)
    monkeypatch.setattr(setup, "_kazma_to_hold", lambda guard, reason: guard is None)
    from kazma_core import engine_move

    monkeypatch.setattr(engine_move.Journal, "unfinished", lambda self: False)
    assert "busy" in setup._upgrade_refusal(True, False)
