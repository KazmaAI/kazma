"""A private Kazma's outside services answered on this machine, and the one
call that measures a priced model.

* The child's start-up hook sends a request for a named service to its
  stand-in; an unnamed service stays refused, and so does any other machine.
* A priced model is refused in a capped run until one measured call shows that
  its output limit holds its thinking (``scripts/bench_thinking_limit.py``).
  deepseek-flash was measured.

No model is asked and nothing leaves this machine.
"""

from __future__ import annotations

import http.server
import importlib
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import httpx
import pytest

REPO = Path(__file__).resolve().parents[1]
KEY = "made-up-value-for-this-test"
FLASH = "deepseek-flash"


def _script(name: str):
    sys.path.insert(0, str(REPO / "scripts"))
    try:
        return importlib.import_module(name)
    finally:
        sys.path.pop(0)


@pytest.fixture
def stand_in():
    """A service of the test's own, and the requests it was sent."""
    seen: list[tuple[str, str]] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args: object) -> None:
            return

        def do_GET(self) -> None:  # noqa: N802 - the base's name
            seen.append((self.path, self.headers.get("x-real-use-origin", "")))
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}", seen
    server.shutdown()
    server.server_close()


_CHILD = """
import httpx, sys
def ask(url):
    try:
        return httpx.get(url, timeout=5).text
    except httpx.HTTPError as exc:
        return type(exc).__name__
print(ask("https://api.telegram.org/bot1/getMe"), ask("https://api.x.com/2/tweets"), ask(sys.argv[1]))
"""


def _run(proxy, stand_ins: dict[str, str], direct: str) -> list[str]:
    env = proxy.child_env({k: v for k, v in os.environ.items() if k != "PYTHONPATH"}, stand_ins)
    done = subprocess.run([sys.executable, "-c", _CHILD, direct], env=env, capture_output=True, text=True,
                          timeout=120, check=False)
    assert done.returncode == 0, done.stderr[-2000:]
    return done.stdout.split()


def test_a_named_service_goes_to_its_stand_in_and_no_other(stand_in):
    """The second run names no stand-in: the service and its address are both
    refused, so what let the first run through is the list alone."""
    address, seen = stand_in
    module = _script("bench_spend_proxy")
    cap = _script("longmemeval_bench").SpendCap(stop=1.0)
    with module.SpendProxy(["https://provider.invalid"], module.SpendShare(cap)) as proxy:
        assert _run(proxy, {"https://api.telegram.org": address}, address) == ["ok", "ConnectError", "ok"]
        assert seen[0] == ("/bot1/getMe", "https://api.telegram.org") and len(seen) == 2
        assert _run(proxy, {}, address) == ["ConnectError", "ConnectError", "ConnectError"]
    assert len(seen) == 2


@pytest.mark.parametrize("address", ["http://192.168.1.4:80", "https://127.0.0.1:80", "http://127.0.0.1.evil.test:80",
                                     "http://127.0.0.1:80/path", ""])
def test_a_stand_in_is_on_this_machine_or_nowhere(address, monkeypatch):
    module = _script("bench_spend_proxy")
    cap = _script("longmemeval_bench").SpendCap(stop=1.0)
    with module.SpendProxy(["https://provider.invalid"], module.SpendShare(cap)) as proxy:
        with pytest.raises(ValueError, match="127.0.0.1"):
            proxy.child_env({}, {"https://api.telegram.org": address})
        with pytest.raises(ValueError, match="never the provider"):
            proxy.child_env({}, {"https://provider.invalid": "http://127.0.0.1:80"})
    # The child reads the list again, by the same rule.
    monkeypatch.delenv("REAL_USE_SPEND_ORIGINS", raising=False)
    spec = importlib.util.spec_from_file_location("bench_child_hook_list", module.HOOK / "sitecustomize.py")
    hook = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hook)
    assert hook._stand_ins(json.dumps({"https://api.telegram.org": address})) == {}
    assert hook._stand_ins("not json") == {} and hook._stand_ins("[]") == {}
    good = {"https://api.telegram.org": "http://127.0.0.1:5001"}
    assert hook._stand_ins(json.dumps(good)) == good


def test_the_key_is_on_the_request_only_and_never_comes_back():
    """The child holds a placeholder. An answer that quotes a refused key stops at the proxy and costs nothing."""
    module, scripted = _script("bench_spend_proxy"), _script("scripted_model").ScriptedModel
    sent = {"x-real-use-origin": "https://provider.invalid", "authorization": "Bearer placeholder"}
    call = {"model": "gemini-2.5-flash-lite", "messages": [{"role": "user", "content": "x"}], "max_tokens": 9, "tools": [{}]}
    said = []
    for model in (scripted(KEY, "Hello"), scripted("another", "Hello")):
        cap = _script("longmemeval_bench").SpendCap(stop=1.0)
        with module.SpendProxy(["https://provider.invalid"], module.SpendShare(cap), provider=httpx.MockTransport(model)) as proxy:
            proxy.carry_key(KEY)
            assert KEY not in str(proxy.child_env({}))
            answers = httpx.get(proxy.url + "/models", headers=sent), httpx.post(proxy.url + "/chat", headers=sent, json=call)
        assert KEY not in answers[0].text + answers[1].text
        said.append([*(a.status_code for a in answers), "Hello" in answers[1].text, cap.usd > 0, cap.reserved])
    assert said == [[200, 200, True, True, 0.0], [502, 502, False, False, 0.0]]


def test_deepseek_flash_has_its_price_and_goes_because_it_was_measured(monkeypatch):
    lme = _script("longmemeval_bench")
    listed = [row for row in json.loads((REPO / "kazma-core/kazma_core/model_prices.json").read_text("utf-8"))["models"]
              if row["preset"] == "deepseek" and row["model"] == FLASH]
    hit, miss, out = lme.PRICES[FLASH]
    assert (hit, miss, out) == (listed[0]["cached_input_per_1m"], listed[0]["input_per_1m"],
                                listed[0]["output_per_1m"])
    cap = lme.SpendCap(1.0)
    assert cap.check([FLASH]) == "" and cap.request_worst(FLASH, 100, 100) == pytest.approx(0.000135)
    # Control: a priced model that nobody has measured is refused.
    monkeypatch.setattr(lme, "THINKING_IN_LIMIT", lme.THINKING_IN_LIMIT - {FLASH})
    assert FLASH in cap.check([FLASH]) and cap.request_worst(FLASH, 100, 100) is None


def _measure(monkeypatch, capsys, usage: dict, finish: str, stop: str = "0.50", status: int = 200):
    module = _script("bench_thinking_limit")
    sent: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(status, json={"usage": usage, "error": request.headers["authorization"],
                                            "choices": [{"message": {"content": ""}, "finish_reason": finish}]})

    monkeypatch.setenv("A_KEY_NAME", KEY)
    code = module.main(["--model", FLASH, "--base-url", "https://provider.invalid", "--key-env", "A_KEY_NAME",
                        "--stop-usd", stop], transport=httpx.MockTransport(answer))
    said = capsys.readouterr()
    assert KEY not in said.out + said.err
    return code, said.out + said.err, sent


@pytest.mark.parametrize(("completion", "thinking", "finish", "code", "word"), [
    (200, 200, "length", 0, "HOLDS"),
    (3100, 2900, "length", 1, "DOES NOT HOLD"),
    (200, 0, "length", 2, "NOT MEASURED"),
    (150, 90, "stop", 2, "NOT MEASURED"),
])
def test_the_measurement_reads_the_answers_own_usage(monkeypatch, capsys, completion, thinking, finish, code, word):
    usage = {"prompt_tokens": 60, "completion_tokens": completion, "total_tokens": 60 + completion,
             "completion_tokens_details": {"reasoning_tokens": thinking}}
    got, said, sent = _measure(monkeypatch, capsys, usage, finish)
    assert got == code and word in said and len(sent) == 1
    assert json.loads(sent[0].content)["max_tokens"] == 200


def test_the_measurement_reserves_more_than_the_limit_it_doubts(monkeypatch, capsys):
    """A stop that fits only the limit sends nothing; a refused key is told
    without showing it."""
    code, _said, sent = _measure(monkeypatch, capsys, {}, "length", stop="0.01")
    assert code == 2 and sent == []
    code, said, sent = _measure(monkeypatch, capsys, {}, "length", status=401)
    assert code == 2 and "401" in said and len(sent) == 1
