"""The worker image is named by the code it holds, and the broker serves it.

Until 2026-10-15 the document worker image was built by hand under any tag,
and the broker served whatever tag it was given. Now
``kazma_core/documents/worker_image.py`` derives the tag from everything the
build reads, ``scripts/document_worker_image.py build`` builds and labels it,
and the broker asks for that tag -- serving the newest built image meanwhile,
and stopping to switch once the right one appears. Its exit codes tell the
guard what happened, and on Windows it stops cleanly when the guard asks.
Each test carries a negative control. Real Docker: the broker qualification
suite and ``test_document_broker_guard_docker.py``.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import textwrap
from pathlib import Path
from types import SimpleNamespace

import pytest
from kazma_core import docker_cli
from kazma_core.documents import worker_broker as broker_module
from kazma_core.documents import worker_image
from kazma_core.documents.worker_broker import BrokerSettings, _Broker

REPO = Path(__file__).resolve().parents[1]
TOKEN = "t" * 40
IMAGE_ID = "sha256:" + "a" * 64


# ── the tag is the build's inputs ───────────────────────────────────────


def _copy_build_inputs(dest: Path) -> Path:
    for path in worker_image._build_inputs(REPO):
        target = dest / path.relative_to(REPO)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
    return dest


def test_the_same_code_gets_the_same_tag_whatever_its_line_endings(tmp_path):
    a = _copy_build_inputs(tmp_path / "a")
    b = _copy_build_inputs(tmp_path / "b")
    module = b / "kazma-core" / "kazma_core" / "documents" / "worker_image.py"
    text = module.read_bytes().replace(b"\r\n", b"\n")
    module.write_bytes(text.replace(b"\n", b"\r\n"))
    assert worker_image.build_fingerprint(a) == worker_image.build_fingerprint(b)
    tag = worker_image.expected_tag(a)
    assert re.fullmatch(r"kazma-document-worker:src-[0-9a-f]{16}", tag)


@pytest.mark.parametrize("change", ["code", "dockerfile", "requirements", "font", "new_file"])
def test_any_change_to_what_the_image_holds_changes_the_tag(tmp_path, change):
    root = _copy_build_inputs(tmp_path / "r")
    before = worker_image.build_fingerprint(root)
    if change == "code":
        target = root / "kazma-core" / "kazma_core" / "errors.py"
        target.write_text(target.read_text(encoding="utf-8") + "\n# changed\n", encoding="utf-8")
    elif change == "dockerfile":
        target = root / "deploy" / "document-worker" / "Dockerfile"
        target.write_text(target.read_text(encoding="utf-8") + "\n# changed\n", encoding="utf-8")
    elif change == "requirements":
        target = root / "deploy" / "document-worker" / "requirements.txt"
        target.write_text(target.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    elif change == "font":
        font = next((root / "kazma-core" / "kazma_core").rglob("*.ttf"))
        font.write_bytes(font.read_bytes() + b"\0")
    else:
        (root / "kazma-core" / "kazma_core" / "new_module.py").write_text("x = 1\n", encoding="utf-8")
    assert worker_image.build_fingerprint(root) != before


def test_what_the_build_leaves_out_does_not_change_the_tag(tmp_path):
    root = _copy_build_inputs(tmp_path / "r")
    before = worker_image.build_fingerprint(root)
    cache = root / "kazma-core" / "kazma_core" / "__pycache__"
    cache.mkdir(exist_ok=True)
    (cache / "x.cpython-311.pyc").write_bytes(b"\0compiled")
    (root / "kazma-core" / "kazma_core" / "stale.pyc").write_bytes(b"\0compiled")
    (root / "kazma-ui").mkdir()
    (root / "kazma-ui" / "page.html").write_text("not in the image", encoding="utf-8")
    assert worker_image.build_fingerprint(root) == before


def _dockerignore_regex(pattern: str) -> re.Pattern[str]:
    out = ""
    i = 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out += "(?:[^/]+/)*"
            i += 3
        elif pattern.startswith("**", i):
            out += ".*"
            i += 2
        elif pattern[i] == "*":
            out += "[^/]*"
            i += 1
        elif pattern[i] == "?":
            out += "[^/]"
            i += 1
        else:
            out += re.escape(pattern[i])
            i += 1
    return re.compile(out)


def _build_context(root: Path, patterns: list[str]) -> set[str]:
    """Files ``docker build`` sends under *patterns* (Docker's rules: a later
    pattern wins, ``!`` re-includes, a pattern matching a parent folder
    matches what is in it)."""
    rules = [(p.startswith("!"), _dockerignore_regex(p.lstrip("!"))) for p in patterns]
    sent: set[str] = set()
    for path in root.rglob("*"):
        if not path.is_file() or ".git" in path.parts:
            continue
        rel = path.relative_to(root).as_posix()
        parts = rel.split("/")
        prefixes = ["/".join(parts[:n]) for n in range(1, len(parts) + 1)]
        included = True
        for negated, regex in rules:
            if any(regex.fullmatch(prefix) for prefix in prefixes):
                included = negated
        if included:
            sent.add(rel)
    return sent


def _ignore_patterns() -> list[str]:
    text = (REPO / "deploy" / "document-worker" / "Dockerfile.dockerignore").read_text(encoding="utf-8")
    return [line.strip() for line in text.splitlines() if line.strip() and not line.startswith("#")]


def test_the_tag_covers_exactly_what_the_build_sends(tmp_path):
    """The fingerprint walks what the .dockerignore lets into the build
    context, no more and no less (the Dockerfile and the .dockerignore are
    read by the build without being sent; they are in the tag too)."""
    root = _copy_build_inputs(tmp_path / "r")
    (root / "kazma-core" / "kazma_core" / "__pycache__").mkdir(exist_ok=True)
    (root / "kazma-core" / "kazma_core" / "__pycache__" / "m.pyc").write_bytes(b"\0")
    (root / "kazma-ui").mkdir()
    (root / "kazma-ui" / "x.py").write_text("x", encoding="utf-8")
    (root / "tests").mkdir()
    (root / "tests" / "t.py").write_text("x", encoding="utf-8")
    walked = {p.relative_to(root).as_posix() for p in worker_image._build_inputs(root)}
    walked -= {"deploy/document-worker/Dockerfile", "deploy/document-worker/Dockerfile.dockerignore"}
    assert _build_context(root, _ignore_patterns()) == walked
    # Negative control: a .dockerignore that also dropped the fonts would
    # send less than the tag claims -- the comparison sees it.
    assert _build_context(root, [*_ignore_patterns(), "**/*.ttf"]) != walked


def test_the_broker_mirrors_the_image_labels() -> None:
    assert broker_module.IMAGE_SOURCE_LABEL == worker_image.SOURCE_LABEL
    assert broker_module.IMAGE_DOCUMENTS_LABEL == worker_image.DOCUMENTS_LABEL


def test_worker_image_is_standard_library_only() -> None:
    """The guard loads it by path and never imports the app."""
    import ast

    tree = ast.parse(Path(worker_image.__file__).read_text(encoding="utf-8"))
    imported = {
        (node.module or "").split(".")[0] if isinstance(node, ast.ImportFrom) else alias.name.split(".")[0]
        for node in ast.walk(tree) if isinstance(node, (ast.Import, ast.ImportFrom))
        for alias in node.names
    }
    assert imported <= set(sys.stdlib_module_names) | {"__future__"}, imported


# ── the broker resolves the image ───────────────────────────────────────


def _docker29_inspect(labels: dict[str, str], template: str):
    """``docker image inspect --format`` as Docker 29 answers it: an image
    with no labels has no ``Labels`` in ``.Config``, and a template naming
    the missing key fails (measured on 29.0.4 and 29.8.2; 28.5.2 printed
    ``null``)."""
    config = {"Labels": labels} if labels else {}
    if template == "{{json .}}":
        body = {"Id": IMAGE_ID, "Created": "2026-10-15T00:00:00Z", "Config": config}
        return SimpleNamespace(returncode=0, stdout=json.dumps(body) + "\n", stderr="")
    if ".Config.Labels" in template and "Labels" not in config:
        return SimpleNamespace(returncode=1, stdout="", stderr=(
            'template parsing error: template: :1:20: executing "" at <.Config.Labels>: '
            'map has no entry for key "Labels"'))
    return SimpleNamespace(returncode=0, stdout=f"{IMAGE_ID}|{json.dumps(labels)}\n", stderr="")


class _FakeDocker:
    """Answers the broker's docker calls from a table of local images."""

    def __init__(self, images: dict[str, dict[str, str]], *, engine: bool = True) -> None:
        self.images = images
        self.engine = engine
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, *args: str, timeout: float = 30.0):
        self.calls.append(args)
        ok = SimpleNamespace(returncode=0, stdout="", stderr="")
        if args[0] == "version":
            if not self.engine:
                return SimpleNamespace(returncode=1, stdout="", stderr="error during connect: pipe")
            return SimpleNamespace(returncode=0, stdout="29.8.2\n", stderr="")
        if args[:2] == ("image", "inspect"):
            ref = args[-1]
            if ref not in self.images:
                return SimpleNamespace(returncode=1, stdout="", stderr="No such image")
            return _docker29_inspect(self.images[ref], args[args.index("--format") + 1])
        if args[:2] == ("image", "ls"):
            built = [ref for ref, labels in self.images.items() if broker_module.IMAGE_SOURCE_LABEL in labels]
            return SimpleNamespace(returncode=0, stdout="\n".join(reversed(built)) + "\n", stderr="")
        return ok


def _broker(fake: _FakeDocker, *, fallback: bool, image: str = "kazma-document-worker:src-new") -> _Broker:
    broker = _Broker(BrokerSettings(docker="docker", image=image, token=TOKEN, fallback_to_newest_built=fallback))
    broker._docker = fake  # type: ignore[method-assign]
    return broker


def test_the_broker_serves_the_newest_build_while_the_one_asked_for_is_missing():
    old = {broker_module.IMAGE_SOURCE_LABEL: "1" * 64, broker_module.IMAGE_DOCUMENTS_LABEL: "2" * 64}
    fake = _FakeDocker({"kazma-document-worker:src-old": old, "kazma-document-worker:handmade": {}})
    broker = _broker(fake, fallback=True)
    assert broker.resolve_image() == IMAGE_ID
    status = broker.status()
    assert status["image_ref"] == "kazma-document-worker:src-old" and status["image_fallback"] is True
    assert status["image"] == "kazma-document-worker:src-new"
    assert status["image_source"] == "1" * 64
    # Negative control: without the fallback the broker had nothing to serve.
    with pytest.raises(broker_module._NoWorkerImageError):
        _broker(fake, fallback=False).resolve_image()


def test_the_image_asked_for_wins_when_it_is_built():
    labels = {broker_module.IMAGE_SOURCE_LABEL: "3" * 64}
    fake = _FakeDocker({"kazma-document-worker:src-new": labels,
                        "kazma-document-worker:src-old": {broker_module.IMAGE_SOURCE_LABEL: "1" * 64}})
    broker = _broker(fake, fallback=True)
    broker.resolve_image()
    assert broker.image_ref == "kazma-document-worker:src-new" and broker.image_fallback is False


def test_no_image_at_all_and_no_engine_are_told_apart():
    with pytest.raises(broker_module._NoWorkerImageError):
        _broker(_FakeDocker({}), fallback=True).resolve_image()
    with pytest.raises(broker_module._DockerEngineUnavailableError):
        _broker(_FakeDocker({}, engine=False), fallback=True).check_engine()


@pytest.mark.parametrize("images, engine, code", [
    ({}, False, broker_module.EXIT_NO_ENGINE),
    ({}, True, broker_module.EXIT_NO_IMAGE),
])
def test_the_exit_code_says_why_the_broker_stopped(tmp_path, monkeypatch, images, engine, code):
    token = tmp_path / "token"
    token.write_text(TOKEN, encoding="utf-8")
    fake = _FakeDocker(images, engine=engine)
    monkeypatch.setattr(_Broker, "_docker", lambda self, *a, **k: fake(*a, **k))
    monkeypatch.setattr(broker_module.signal, "signal", lambda *a: None)
    rc = broker_module.main(["--image", "kazma-document-worker:src-x", "--token-file", str(token),
                             "--docker", "docker", "--fallback-to-newest-built"])
    assert rc == code
    # Negative control: before 2026-10-15 both were "cannot start" (2), and
    # the guard could not tell a missing build from Docker being down.
    assert rc != broker_module.EXIT_CANNOT_START


def test_a_missing_token_file_is_a_clean_refusal(tmp_path, monkeypatch):
    monkeypatch.setattr(broker_module.signal, "signal", lambda *a: None)
    rc = broker_module.main(["--image", "x", "--token-file", str(tmp_path / "missing"), "--docker", "docker"])
    assert rc == broker_module.EXIT_CANNOT_START


class _Server:
    def __init__(self) -> None:
        self.stopped = False

    def shutdown(self) -> None:
        self.stopped = True


class _Checks:
    """The watcher's wait: no time passes; each call is one check, *n* in all."""

    def __init__(self, n: int) -> None:
        self.n = n

    def wait(self, _seconds: float) -> bool:
        self.n -= 1
        return self.n < 0


def test_an_older_image_stops_the_broker_once_the_right_one_is_built(monkeypatch):
    fake = _FakeDocker({"kazma-document-worker:src-old": {broker_module.IMAGE_SOURCE_LABEL: "1" * 64}})
    broker = _broker(fake, fallback=True)
    broker.resolve_image()
    fake.images["kazma-document-worker:src-new"] = {broker_module.IMAGE_SOURCE_LABEL: "9" * 64}
    busy = {"active": True}
    monkeypatch.setattr(broker, "idle", lambda: not busy["active"])
    # Negative control first: a job runs through every check -- never stopped.
    server, outcome = _Server(), {"code": 0}
    broker_module._watch_for_requested_image(broker, server, outcome, _Checks(5))
    assert not server.stopped and outcome["code"] == 0
    busy["active"] = False
    broker_module._watch_for_requested_image(broker, server, outcome, _Checks(5))
    assert server.stopped and outcome["code"] == broker_module.EXIT_NEWER_IMAGE


def test_an_older_image_is_kept_while_the_right_one_is_not_built(monkeypatch):
    fake = _FakeDocker({"kazma-document-worker:src-old": {broker_module.IMAGE_SOURCE_LABEL: "1" * 64}})
    broker = _broker(fake, fallback=True)
    broker.resolve_image()
    monkeypatch.setattr(broker, "idle", lambda: True)
    server, outcome = _Server(), {"code": 0}
    broker_module._watch_for_requested_image(broker, server, outcome, _Checks(5))
    assert not server.stopped


_STOP_SCRIPT = textwrap.dedent('''
    import importlib.util, socketserver, sys, time
    spec = importlib.util.spec_from_file_location("b", sys.argv[1])
    b = importlib.util.module_from_spec(spec); sys.modules["b"] = b; spec.loader.exec_module(b)
    server = socketserver.TCPServer(("127.0.0.1", 0), socketserver.BaseRequestHandler)
    if sys.argv[3] == "handled":
        b._stop_on_signals(server)
    print("listening", flush=True)
    server.serve_forever(poll_interval=0.1)
    open(sys.argv[2], "w").write("graceful")
''')


@pytest.mark.skipif(os.name != "nt", reason="CTRL_BREAK is the guard's stop on Windows")
@pytest.mark.parametrize("handled", [True, False])
def test_the_guard_s_stop_ends_the_broker_cleanly_on_windows(tmp_path, handled):
    """The guard stops its children with CTRL_BREAK; Python raises it as
    SIGBREAK, whose default ends the process on the spot -- job containers
    left behind. The broker handles it (negative control: unhandled)."""
    script = tmp_path / "stop.py"
    script.write_text(_STOP_SCRIPT, encoding="utf-8")
    done = tmp_path / "done"
    proc = subprocess.Popen(
        [sys.executable, str(script), broker_module.__file__, str(done), "handled" if handled else "default"],
        stdout=subprocess.PIPE, text=True, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
    )
    assert proc.stdout is not None and proc.stdout.readline().strip() == "listening"
    os.kill(proc.pid, signal.CTRL_BREAK_EVENT)
    code = proc.wait(timeout=30)
    if handled:
        assert code == 0 and done.read_text(encoding="utf-8") == "graceful"
    else:
        assert code != 0 and not done.exists()


# ── the build script ────────────────────────────────────────────────────


def test_the_build_script_tags_and_labels_the_build(tmp_path, monkeypatch):
    monkeypatch.setattr(docker_cli, "engine_in_force", lambda: "system")
    import importlib.util

    spec = importlib.util.spec_from_file_location("_dwi", REPO / "scripts" / "document_worker_image.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    built: dict[str, object] = {}

    def call(argv, cwd=None):
        built["argv"], built["cwd"] = argv, cwd
        return 0

    source = worker_image.build_fingerprint(REPO)
    tag = worker_image.tag_for(source)
    state = {"after": False}

    def image(docker, ref):
        if ref == tag and state["after"]:
            return {"id": IMAGE_ID, "created": "now", "labels": state["labels"]}
        return None

    def call_then_built(argv, cwd=None):
        labels = dict(v.split("=", 1) for k, v in zip(argv, argv[1:]) if k == "--label")
        state.update(after=True, labels=labels)
        return call(argv, cwd)

    monkeypatch.setattr(module, "docker_argv", lambda args, context=None: ["docker", *args])
    monkeypatch.setattr(module, "_image", image)
    monkeypatch.setattr(module, "_built", lambda docker: [])
    monkeypatch.setattr(module.subprocess, "call", call_then_built)
    assert module.main(["build"]) == 0
    argv = built["argv"]
    assert argv[argv.index("-t") + 1] == tag
    assert f"{worker_image.SOURCE_LABEL}={source}" in argv
    assert any(str(a).startswith(worker_image.DOCUMENTS_LABEL + "=") for a in argv)
    assert Path(str(built["cwd"])) == REPO
    # Built already: nothing is rebuilt.
    built.clear()
    assert module.main(["build"]) == 0 and not built


def test_an_image_without_labels_is_served():
    """A plain ``docker build`` (the CI job's, the compose deployment's) has
    no labels, and Docker 29 then refuses a template naming them: the broker
    read every such image as missing and exited 4 (Linux run, 2026-10-15)."""
    fake = _FakeDocker({"kazma-document-worker:ci": {}})
    broker = _broker(fake, fallback=False, image="kazma-document-worker:ci")
    assert broker.resolve_image() == IMAGE_ID


def test_the_old_template_fails_on_an_image_without_labels():
    """Negative control: the template the broker used fails there."""
    answer = _docker29_inspect({}, "{{.Id}}|{{json .Config.Labels}}")
    assert answer.returncode == 1 and "Labels" in answer.stderr
    assert _docker29_inspect({"a": "b"}, "{{.Id}}|{{json .Config.Labels}}").returncode == 0


def _image_script(monkeypatch, *, built_now: bool):
    """The build script with Docker answered here: what is built, what the
    broker serves, and every ``image rm`` it sends."""
    import importlib.util

    monkeypatch.delenv("BUILDX_BUILDER", raising=False)
    monkeypatch.setattr(docker_cli, "engine_in_force", lambda: "desktop")
    spec = importlib.util.spec_from_file_location("_dwi_prune", REPO / "scripts" / "document_worker_image.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    source = worker_image.build_fingerprint(REPO)
    tag = worker_image.tag_for(source)
    state = {"after": built_now}
    images = [tag, "kazma-document-worker:src-0000000000000001", "kazma-document-worker:src-0000000000000002",
              "kazma-document-worker:src-0000000000000003", "kazma-document-worker:src-0000000000000004",
              "kazma-document-worker:src-0000000000000005"]
    removed: list[str] = []

    def image(docker, ref):
        if ref == tag and state["after"]:
            mark, _, ours = module._checkout_label().partition("=")
            return {"id": IMAGE_ID, "created": "now", "labels": {
                worker_image.SOURCE_LABEL: source, mark: "theirs" if tag in module.foreign else ours}}
        return None

    def call(argv, cwd=None):
        state["after"] = True
        return 0

    def run(docker, *args, timeout=60.0):
        if args[:2] == ("image", "rm"):
            ref = args[2]
            if ref.endswith("0003"):  # a document job's container still uses it
                return SimpleNamespace(returncode=1, stdout="", stderr="conflict: image is being used by running container")
            removed.append(ref)
            images.remove(ref)
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        raise AssertionError(args)

    monkeypatch.setattr(module, "docker_argv", lambda args, context=None: ["docker", *args])
    monkeypatch.setattr(module, "_image", image)
    module.foreign = set()  # what another checkout built
    monkeypatch.setattr(module, "_built", lambda docker, label=None: [
        ref for ref in images if label != module._checkout_label() or ref not in module.foreign])
    module._real_run = module._run
    monkeypatch.setattr(module, "_run", run)
    monkeypatch.setattr(module, "_guard_broker", lambda: {
        "image": "kazma-document-worker:src-0000000000000004", "image_requested": "kazma-document-worker:src-0000000000000005"})
    monkeypatch.setattr(module.subprocess, "call", call)
    return module, tag, images, removed


@pytest.mark.parametrize("argv,existing", [(["build"], False), (["build"], True), (["prune"], True)])
def test_week_old_build_cache(monkeypatch, capsys, argv, existing):
    module, _, images, _ = _image_script(monkeypatch, built_now=existing)
    images.clear()
    monkeypatch.setattr(docker_cli, "engine_in_force", lambda: "kazma")
    calls = []

    def run(docker, *args, timeout):
        calls.append((args, timeout))
        return SimpleNamespace(returncode=0, stdout="deleted records\nTotal reclaimed space: 28GB\n")

    monkeypatch.setattr(module, "_run", run)
    assert module.main(argv) == 0
    assert calls == [(("builder", "prune", "--force", "--filter", "until=168h"), 300)]
    out = capsys.readouterr().out
    assert out.count("28GB") == 1 and "deleted records" not in out


@pytest.mark.parametrize("elapsed,expected", [(3500, [70]), (3571, [])])
def test_cache_respects_build_deadline(monkeypatch, capsys, elapsed, expected):
    module, _, images, _ = _image_script(monkeypatch, built_now=True)
    images.clear()
    ticks = iter([0, elapsed])
    monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=lambda: next(ticks)))
    monkeypatch.setattr(docker_cli, "engine_in_force", lambda: "kazma")
    calls = []

    def run(docker, *args, timeout):
        calls.append(timeout)
        return SimpleNamespace(returncode=0, stdout="Total:\t3GB\n")

    monkeypatch.setattr(module, "_run", run)
    assert module.main(["build"]) == 0
    assert calls == expected
    out, err = capsys.readouterr()
    assert "3GB" in out if expected else "timed out" in err


@pytest.mark.parametrize("command", ["build", "prune"])
@pytest.mark.parametrize("result", ["refused", "timeout", "empty"])
def test_cache_cleanup_result(monkeypatch, capsys, command, result):
    module, _, images, _ = _image_script(monkeypatch, built_now=False)
    images.clear()
    monkeypatch.setattr(docker_cli, "engine_in_force", lambda: "kazma")

    def run(docker, *args, timeout):
        if result == "timeout":
            raise subprocess.TimeoutExpired(args, timeout)
        return SimpleNamespace(returncode=int(result == "refused"), stderr="denied\n" + "x" * 250,
                               stdout="Total reclaimed space: 0B\n")

    monkeypatch.setattr(module, "_run", run)
    assert module.main([command]) == int(command == "prune" and result != "empty")
    out, err = capsys.readouterr()
    assert "0B" not in out
    if result == "empty":
        assert not err
    else:
        assert len(err.splitlines()) == 1 and len(err.strip()) <= 200
        if result == "timeout":
            assert "timed out after 300 s" in err and "Command" not in err
        else:
            assert "denied" in err


@pytest.mark.parametrize("engine,argv,code", [
    ("system", ["build"], 0), ("desktop", ["prune"], 0), ("other", ["build"], 0),
    ("kazma", ["build", "--no-prune"], 0), ("kazma", ["status"], 0), ("kazma", ["build"], 1),
])
def test_cache_untouched(monkeypatch, capsys, engine, argv, code):
    module, _, images, _ = _image_script(monkeypatch, built_now=False)
    images.clear()  # the fake rejects any unexpected Docker command
    monkeypatch.setattr(docker_cli, "engine_in_force", lambda: engine)
    if code:
        monkeypatch.setattr(module.subprocess, "call", lambda *a, **kw: 1)
    assert module.main(argv) == code
    out, err = capsys.readouterr()
    assert "build cache" not in (out + err).lower()  # a path may hold the word


@pytest.mark.parametrize("built_now,argv,code", [(False, ["build"], 0), (True, ["build"], 0), (True, ["prune"], 1)],
                         ids=["a new build", "already built", "prune"])
def test_a_build_removes_the_older_builds(monkeypatch, capsys, built_now, argv, code):
    """Every build used to stay: one per deploy, 34 on the live engine
    (2026-11-14). A build now removes every other one, keeping this code's,
    what the guard's broker serves or asks for, and
    one a job's container still uses -- said, never a failed build."""
    module, tag, images, removed = _image_script(monkeypatch, built_now=built_now)
    assert module.main(argv) == code
    assert removed == ["kazma-document-worker:src-0000000000000001",
                       "kazma-document-worker:src-0000000000000002"]
    assert images == [tag, "kazma-document-worker:src-0000000000000003",
                      "kazma-document-worker:src-0000000000000004", "kazma-document-worker:src-0000000000000005"]
    assert "kept kazma-document-worker:src-0000000000000003: conflict" in capsys.readouterr().out


def test_control_a_build_without_the_prune_keeps_every_build(monkeypatch):
    """Negative control: the build as it was (``--no-prune``) leaves them all."""
    module, _tag, images, removed = _image_script(monkeypatch, built_now=False)
    before = list(images)
    assert module.main(["build", "--no-prune"]) == 0
    assert removed == [] and images == before


@pytest.mark.parametrize("command", ["build", "prune"])
def test_without_a_guards_record_the_newest_older_build_stays(monkeypatch, command):
    """A second checkout on the same engine can't know what the live install
    serves, and a revert may need the build before: the newest one stays."""
    module, tag, images, removed = _image_script(monkeypatch, built_now=True)
    monkeypatch.setattr(module, "_guard_broker", dict)
    module.main([command])
    assert images[:2] == [tag, "kazma-document-worker:src-0000000000000001"] and len(removed) == 3
    module.main(["prune", "--keep", "0"])
    assert "kazma-document-worker:src-0000000000000001" in removed


def test_the_newest_build_of_another_checkout_stays(monkeypatch):
    """Two installs with their own guards share one engine: neither can read
    what the other serves."""
    module, _tag, images, removed = _image_script(monkeypatch, built_now=True)
    images[2:2] = [theirs := "kazma-document-worker:src-0000000000000006", "kazma-document-worker:src-0000000000000007"]
    module.foreign |= set(images[2:4])
    module.main(["build"])
    assert theirs in images and [ref[-1] for ref in removed] == ["1", "7", "2"]


def test_an_image_of_another_checkout_is_built_again_with_our_mark(monkeypatch):
    """Both run the same code: the other one would remove it once it moves on."""
    module, tag, *_ = _image_script(monkeypatch, built_now=True)
    builds = []
    monkeypatch.setattr(module.subprocess, "call", lambda argv, cwd=None: builds.append(argv) or module.foreign.clear() or 0)
    module.foreign.add(tag)
    assert [module.main(["build"]), len(builds), module.main(["build"]), len(builds)] == [0, 1, 0, 1]


def test_a_record_with_only_a_requested_image_keeps_the_newest_too(monkeypatch):
    module, _tag, images, _removed = _image_script(monkeypatch, built_now=True)
    monkeypatch.setattr(module, "_guard_broker", lambda: {"image_requested": "kazma-document-worker:src-0000000000000005"})
    module.main(["prune"])
    assert [ref[-1] for ref in images[1:]] == ["1", "3", "5"]


def test_a_list_that_docker_refuses_is_said(monkeypatch, capsys):
    module, *_ = _image_script(monkeypatch, built_now=True)
    monkeypatch.undo()
    monkeypatch.setattr(module, "_run", lambda *a, **k: SimpleNamespace(returncode=1, stdout="", stderr="engine is off"))
    monkeypatch.setattr(module, "_prune_cache", lambda *a: 0)
    assert module._prune_older(None, "x") == 1
    assert "Could not list older builds: engine is off" in capsys.readouterr().err


def test_a_build_says_which_checkout_made_it(monkeypatch):
    module, *_ = _image_script(monkeypatch, built_now=False)
    seen = []
    monkeypatch.setattr(module.subprocess, "call", lambda argv, cwd=None: seen.extend(argv) or 1)
    module.main(["build"])
    ours = module._checkout_label()
    assert seen[seen.index(ours) - 1] == "--label" and seen.index(ours) < len(seen) - 1
    monkeypatch.setattr(module, "REPO", REPO / "scripts")
    assert module._checkout_label() != ours


@pytest.mark.parametrize("command", ["build", "prune"])
def test_image_timeout_still_allows_cache_cleanup(monkeypatch, capsys, command):
    module, _, images, _ = _image_script(monkeypatch, built_now=True)
    del images[3:]
    monkeypatch.setattr(docker_cli, "engine_in_force", lambda: "kazma")

    def run(docker, *args, timeout):
        if args[:2] == ("image", "rm"):
            raise subprocess.TimeoutExpired(args, timeout)
        assert args[:2] == ("builder", "prune")
        return SimpleNamespace(returncode=0, stdout="Total reclaimed space: 1GB")

    monkeypatch.setattr(module, "_run", run)
    assert module.main([command]) == int(command == "prune")
    out, err = capsys.readouterr()
    assert "1GB" in out and "timed out after 120 s" in err and "Command" not in err


@pytest.mark.parametrize("case", ["switched", "gone", "builder"])
def test_only_kazmas_own_engine_is_cleared(monkeypatch, capsys, case):
    """The context may change after the check: the command still names Kazma's."""
    module, _, _, _ = _image_script(monkeypatch, built_now=True)
    sent = []
    monkeypatch.setattr(module, "_run", module._real_run)
    for owner, name in ((module, "run_bounded"), (module.subprocess, "run")):
        monkeypatch.setattr(owner, name, lambda argv, **kw: sent.append(argv) or SimpleNamespace(
            returncode=0, stdout="", stderr=""))
    monkeypatch.setattr(module, "docker_argv", docker_cli.docker_argv)
    monkeypatch.setattr(docker_cli, "engine_in_force", lambda: "kazma")
    monkeypatch.setattr(docker_cli, "_on_windows", lambda: False)
    monkeypatch.setattr(docker_cli, "_context_in_force", lambda: docker_cli.DESKTOP_CONTEXT)
    monkeypatch.setattr(docker_cli, "find_docker_cli", lambda: None if case == "gone" else "docker")
    if case == "builder":
        monkeypatch.setenv("BUILDX_BUILDER", "other")
    failed = module._prune_cache(module.docker_argv, None)
    assert sent == ([["docker", "--context", docker_cli.KAZMA_CONTEXT, "builder", "prune", "--force",
                      "--filter", "until=168h"]] if case == "switched" else [])
    assert failed == int(case == "gone") and ("unavailable" in capsys.readouterr().err) == (case == "gone")


@pytest.mark.parametrize("windows", [True, False])
def test_the_bounded_run_is_for_windows_only(monkeypatch, windows):
    """Its memory limit elsewhere could stop Docker's client before a build."""
    module, _, _, _ = _image_script(monkeypatch, built_now=True)
    used = []
    monkeypatch.setattr(module, "_ON_WINDOWS", windows)
    monkeypatch.setattr(module, "run_bounded", lambda argv, **kw: used.append("bounded"))
    monkeypatch.setattr(module.subprocess, "run", lambda argv, **kw: used.append("plain"))
    module._real_run(lambda args: ["docker", *args], "version", timeout=5)
    assert used == ["bounded" if windows else "plain"]


def test_a_docker_that_hangs_behind_another_process_ends_in_time(monkeypatch, tmp_path):
    """wsl.exe starts a second wsl.exe that holds the output: it isn't waited for."""
    module, _, _, _ = _image_script(monkeypatch, built_now=True)
    ended = tmp_path / "ended"
    second = f"import pathlib, time; time.sleep(20); pathlib.Path({str(ended)!r}).touch()"
    code = f"import subprocess, sys; subprocess.Popen([sys.executable, '-c', {second!r}]).wait()"
    with pytest.raises(subprocess.TimeoutExpired):
        module._real_run(lambda args: [sys.executable, "-c", code], "version", timeout=1)
    assert not ended.exists()
