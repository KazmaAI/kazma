"""Kazma answers before the local memory model is loaded: the model loads beside it."""
from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest
from kazma_ui import app
from starlette.testclient import TestClient


@pytest.fixture
def model(monkeypatch):
    """A memory model that takes as long to load as the test wants."""
    seen = SimpleNamespace(asked=threading.Event(), loaded=threading.Event(), calls=0, vector=[0.0], said=[])

    def encode(_text):
        seen.calls += 1
        seen.asked.set()
        if not seen.loaded.wait(timeout=20):
            raise RuntimeError("nothing was served while the model was loading")
        return seen.vector

    monkeypatch.setenv("KAZMA_EMBEDDER_PREWARM", "1")
    monkeypatch.delenv("KAZMA_DEMO_MODE", raising=False)
    monkeypatch.setattr("kazma_core.memory.embedder.get_embedder", lambda: SimpleNamespace(encode=encode, dim=1))
    for level in ("info", "warning"):  # at the logger: an app's first start sets logging up anew
        monkeypatch.setattr(app.logger, level, lambda text, *args, **_: seen.said.append(text % args))
    yield seen
    seen.loaded.set()


@pytest.mark.parametrize(("vector", "line"), [([0.0], "V2 embedder ready after"), ([], "V2 embedder gave no vector")])
def test_kazma_is_ready_while_the_memory_model_loads(model, vector, line):
    model.vector = vector
    with TestClient(app.create_app()) as client:
        assert model.asked.wait(timeout=20), "the model is loaded at the start, without waiting for a question"
        assert client.get("/health/live").status_code == 200
        assert not any("V2 embedder" in said for said in model.said)
        model.loaded.set()
    assert [said for said in model.said if "V2 embedder" in said and line in said]  # the stop waits for it
    assert model.calls == 1


def test_switched_off_the_start_asks_for_no_model(model, monkeypatch):
    monkeypatch.setenv("KAZMA_EMBEDDER_PREWARM", "0")
    with TestClient(app.create_app()) as client:
        assert client.get("/health/live").status_code == 200
    assert not model.asked.is_set()
