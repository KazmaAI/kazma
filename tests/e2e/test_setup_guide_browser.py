"""The first-run setup guide, in a browser, from a fresh install's first visit.

A Kazma with no model shows the chat page's card; its button opens the guide
(a soft navigation, as a person's click is). The guide finds a model server
on this computer -- a stand-in Ollama on a loopback port, answering the
OpenAI-compatible calls Kazma makes -- lists its three models in a drop-down
the person sees (2026-11-19: a ``<datalist>`` showed "3 models found, pick one
from the list" over no list; the old markup has no option to pick, so this
test fails on it), takes one, then "Another model" and a typed name, switches
Kazma to it, and sends it one message; the steps after it end on "Kazma is
ready" with the model named. Then the guide is opened again from Settings in
Arabic: right to left, in Arabic, and a cloud provider with no key is refused
in Arabic.
"""

from __future__ import annotations

import json
import os
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from tempfile import TemporaryDirectory

import pytest

from tests._no_models import background_memory_contained
from tests.e2e._unified_turn_harness import isolated_browser_config

pytest.importorskip("playwright")
pytest.importorskip("uvicorn")
httpx = pytest.importorskip("httpx")

from tests.e2e._waits import eventually, expect, stays_hidden  # noqa: E402

pytestmark = [pytest.mark.e2e, pytest.mark.slow]

MODEL = "tiny-model"
#: What the stand-in server lists: three models, as the owner's Ollama had.
MODELS = (MODEL, "second-model", "third-model")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class _FakeOllama(BaseHTTPRequestHandler):
    """The OpenAI-compatible calls Kazma makes to a local server."""

    def _send(self, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):  # noqa: N802 -- http.server's name
        if self.path.endswith("/models"):
            self._send({"object": "list", "data": [{"id": m, "object": "model"} for m in MODELS]})
        elif self.path.endswith("/api/tags"):
            self._send({"models": [{"name": m} for m in MODELS]})
        else:
            self.send_error(404)

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        if self.path.endswith("/chat/completions"):
            self._send({"id": "x", "object": "chat.completion", "model": MODEL,
                        "choices": [{"index": 0, "message": {"role": "assistant", "content": "OK"},
                                     "finish_reason": "stop"}],
                        "usage": {"prompt_tokens": 5, "completion_tokens": 1, "total_tokens": 6}})
        else:
            self.send_error(404)

    def log_message(self, *args):  # quiet
        return


def _wait_live(base: str) -> None:
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        try:
            if httpx.get(f"{base}/health/live", timeout=2.0).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.25)
    raise TimeoutError("Kazma did not start")


@pytest.fixture
def fresh_kazma(monkeypatch):
    """Kazma with no model and no key, and a stand-in Ollama on a free port."""
    import uvicorn
    from kazma_core.config_store import ConfigStore, set_config_store
    from kazma_core.providers import PROVIDER_PRESETS
    from kazma_ui.app import create_app

    for name in list(os.environ):
        if name.endswith("_API_KEY") or name in ("KAZMA_MODEL", "KAZMA_PROVIDER", "KAZMA_SECRET"):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("KAZMA_DB_BACKEND", "sqlite")

    fake = ThreadingHTTPServer(("127.0.0.1", _free_port()), _FakeOllama)
    threading.Thread(target=fake.serve_forever, daemon=True).start()
    monkeypatch.setitem(PROVIDER_PRESETS["ollama"], "base_url", f"http://127.0.0.1:{fake.server_port}/v1")

    with (
        TemporaryDirectory() as tmp,
        background_memory_contained(),
        isolated_browser_config(tmp) as config_path,
    ):
        store = ConfigStore(db_path=os.path.join(tmp, "settings.db"), yaml_path=config_path)
        set_config_store(store)
        port = _free_port()
        app = create_app(config_path=config_path)
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{port}"
        try:
            _wait_live(base)
            yield base
        finally:
            server.should_exit = True
            thread.join(timeout=10.0)
            fake.shutdown()
            store.close()
            from kazma_core.shutdown import reset_shutdown, uninstall_shutdown_signal_hooks

            uninstall_shutdown_signal_hooks()
            reset_shutdown()
            from kazma_core.model_registry import reset_model_registry
            from kazma_ui.session_manager import reset_session_manager

            reset_session_manager()
            reset_model_registry()


def test_the_guide_takes_a_fresh_install_to_a_working_model(fresh_kazma: str) -> None:
    from playwright.sync_api import sync_playwright

    base = fresh_kazma
    assert httpx.get(f"{base}/api/setup/status", timeout=10).json()["ready"] is False
    host = base.split("//", 1)[1].split(":", 1)[0]
    errors: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            # English: the chat page's card -> the guide -> a model on this computer.
            pg = browser.new_context(viewport={"width": 1280, "height": 900}, locale="en-US").new_page()
            pg.on("pageerror", lambda exc: errors.append(str(exc)))
            pg.goto(base + "/")
            pg.locator("#setup-wall-start").wait_for(state="visible", timeout=30000)
            pg.locator("#setup-wall-start").click()
            pg.wait_for_function("location.pathname === '/setup'", timeout=15000)
            pg.locator("#setup-step-welcome").wait_for(state="visible", timeout=15000)
            expect(pg.locator("#setup-step-welcome h2")).to_have_text("Welcome to Kazma", use_inner_text=True)
            pg.locator("#setup-start").click()
            pg.locator("#setup-choose-local").click()
            ollama = pg.locator(".setup-server", has_text="Ollama")
            ollama.get_by_text("Running", exact=True).wait_for(state="visible", timeout=15000)
            ollama.locator("button").click()
            # The models found are on screen, as options of a visible list.
            picker = pg.locator("#setup-model")
            picker.wait_for(state="visible", timeout=20000)
            pg.wait_for_function("document.querySelectorAll('#setup-model option').length === 4", timeout=20000)
            eventually(picker.locator("option"), lambda at: at.all_inner_texts(),
                       lambda options: sorted(options[:3]) == sorted(MODELS) and options[3:] == ["Another model…"])
            expect(pg.locator("#setup-step-model")).to_contain_text("3 models found.", use_inner_text=True)
            stays_hidden(pg.locator("#setup-model-name"))
            guide = "Alpine.$data(document.querySelector('.setup-guide'))"
            picker.select_option("m:third-model")
            pg.wait_for_function(guide + ".model === 'third-model'")
            # "Another model": a name the server did not list, typed.
            picker.select_option("other")
            typed = pg.locator("#setup-model-name")
            typed.wait_for(state="visible", timeout=5000)
            expect(typed).to_have_value("")
            expect(pg.locator("#setup-use-model")).to_be_disabled()
            typed.fill(MODEL)
            pg.wait_for_function("(model) => " + guide + ".model === model", arg=MODEL)
            pg.locator("#setup-use-model").click()
            pg.locator("#setup-check-ok").wait_for(state="visible", timeout=60000)
            pg.locator("#setup-next").click()
            # The projects folder (step 3) and the memory model (step 4) are
            # left as they are: each says what it is, and Next goes on.
            pg.locator("#setup-to-memory-model").click()
            said = pg.locator("#memory-model-explanation")
            said.wait_for(state="visible", timeout=15000)
            expect(said).to_contain_text("Standard (bge-m3)", use_inner_text=True)
            expect(said).to_contain_text("Model size", use_inner_text=True)
            pg.locator("#setup-to-extras").click()
            pg.locator("#setup-to-done").click()
            done = pg.locator("#setup-step-done")
            done.wait_for(state="visible")
            expect(done).to_contain_text("Kazma is ready", use_inner_text=True)
            expect(done).to_contain_text(MODEL, use_inner_text=True)
            status = httpx.get(f"{base}/api/setup/status", timeout=10).json()
            assert status["ready"] is True and status["active_provider"] == "ollama"
            assert status["active_model"] == MODEL

            # Arabic: opened again from Settings, by the button there.
            ctx = browser.new_context(viewport={"width": 1280, "height": 900})
            ctx.add_cookies([{"name": "kazma-lang", "value": "ar", "domain": host, "path": "/"}])
            ar = ctx.new_page()
            ar.on("pageerror", lambda exc: errors.append(str(exc)))
            ar.goto(base + "/settings?tab=providers_connectors")
            ar.locator("#settings-setup-guide").wait_for(state="visible", timeout=30000)
            ar.locator("#settings-setup-guide").click()
            ar.wait_for_function("location.pathname === '/setup'", timeout=15000)
            ar.locator("#setup-step-welcome").wait_for(state="visible", timeout=15000)
            assert ar.evaluate("document.documentElement.dir") == "rtl"
            expect(ar.locator("#setup-step-welcome h2")).to_have_text("مرحبًا بك في كاظمه", use_inner_text=True)
            # Saving Ollama before the switch let Kazma fall back to it from the
            # placeholder provider; the switch ends that notice.
            expect(ar.locator("body")).not_to_contain_text("Model fallback", use_inner_text=True)
            expect(ar.locator("#setup-start")).to_contain_text("غيّر النموذج", use_inner_text=True)  # ready: change it
            ar.locator("#setup-start").click()
            ar.locator("#setup-choose-cloud").click()
            # The list shows the provider the guide uses: a fresh install's
            # placeholder ("custom") was chosen while the list showed OpenAI.
            eventually(ar.locator("#setup-provider"), lambda at: at.input_value(), lambda value: ar.evaluate(
                "Alpine.$data(document.querySelector('.setup-guide')).provider" ) == value == "openai")
            ar.locator("#setup-provider").select_option("deepseek")
            expect(ar.locator("a[href='https://platform.deepseek.com/api_keys']")).to_be_visible()
            ar.locator("#setup-connect").click()
            ar.locator("#setup-error").wait_for(state="visible", timeout=15000)
            expect(ar.locator("#setup-error")).to_contain_text("أدخل مفتاح API الخاص بالمزوّد.", use_inner_text=True)
        finally:
            browser.close()
    assert errors == [], errors
