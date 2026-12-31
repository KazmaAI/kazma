"""Where a model server is, is decided by the host its address connects to."""
from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace

import pytest

from kazma_core import llm_gateway
from kazma_core.llm_provider import LLMConfig, LLMProvider
from kazma_core.memory.local_model import _local_ref
from kazma_core.provider_check import credentials_problem
from kazma_core.provider_setup import rows_at
from kazma_core.runtime.live_llm import url_is_cloud, url_is_local, url_needs_no_key
from kazma_core.url_utils import url_is_this_pc
from kazma_ui import health

CLOUD = ("https://api.deepseek.com/v1", "sk-test-provider")
THIS_PC = [
    "http://127.0.0.1:4000", "http://localhost:4000", "localhost:4000", "http://LocalHost:4000/v1",
    "http://[::1]:4000", "http://0.0.0.0:4000", "http://[::]:4000", "http://localhost.:4000",
    "http://127.0.0.2:4000", "http://[::ffff:127.0.0.1]:4000", "http://user:word@localhost:4000",
]
OWN_NETWORK = [
    "http://host.docker.internal:4000", "http://192.168.1.20:4000", "http://gpu-box:4000", "http://lmstudio:1234",
    "http://gpu_box:8000", "http://llm.lan:4000", "http://[fd00::1]:4000", "http://nim.localhost:8000",
]
ELSEWHERE = [
    "https://localhost.example.com/v1", "https://api.example.com/v1?from=localhost", "https://api.example.com/127.0.0.1",
    "https://localhost@api.example.com/v1", "https://127.0.0.1.example.com", "https://api.example.com/v1#:11434",
    "https://my-localhost.example.com", "https://api\u3002example\u3002com/v1", "https://api.deepseek.com/v1", "https://8.8.8.8", "",
    "https://[invalid", "https://api%2eexample/v1", "https://api.example.com\\.local/v1",
]
RENTED = ["http://8.8.8.8:11434/v1", "https://ollama.example.com:11434", "https://lmstudio.example.com/v1", "https://models.example.org/LMStudio/v1"]


@pytest.fixture
def gateway(monkeypatch):
    for name in ("KAZMA_LITELLM", "LITELLM_MASTER_KEY", "LITELLM_API_KEY", "KAZMA_LITELLM_KEY", "KAZMA_LITELLM_LOCAL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(llm_gateway, "_store_get", lambda key, default="": default)
    monkeypatch.setattr(llm_gateway, "_yaml_gateway", dict)
    return lambda url: monkeypatch.setenv("KAZMA_LITELLM_URL", url)


@pytest.mark.parametrize("url", THIS_PC)
def test_a_server_on_this_pc(gateway, url):
    assert url_is_this_pc(url) and url_is_local(url) and url_needs_no_key(url) and not url_is_cloud(url)
    gateway(url)
    address, key, via = llm_gateway.resolve_generic_egress(*CLOUD)
    assert via and key == CLOUD[1] and address != CLOUD[0]


@pytest.mark.parametrize("url", OWN_NETWORK)
def test_a_server_on_the_network(gateway, url):
    assert not url_is_this_pc(url) and url_is_local(url) and url_needs_no_key(url) and not url_is_cloud(url)
    gateway(url)
    assert llm_gateway.resolve_generic_egress(*CLOUD) == (*CLOUD, False)


@pytest.mark.parametrize("url", ELSEWHERE)
def test_a_server_elsewhere(gateway, url):
    assert not url_is_this_pc(url) and not url_is_local(url) and not url_needs_no_key(url)
    assert url_is_cloud(url) == bool(url)
    gateway(url)
    assert llm_gateway.resolve_generic_egress(*CLOUD) == (*CLOUD, False)


@pytest.mark.parametrize("url", RENTED)
def test_a_rented_server_needs_no_key_and_is_not_on_the_network(url):
    assert url_needs_no_key(url) and not url_is_cloud(url) and not url_is_local(url) and not url_is_this_pc(url)
    assert credentials_problem(None, {"name": "mine", "base_url": url}) is None
    assert LLMProvider(LLMConfig(base_url=url, api_key="")).config.api_key == "not-needed"
    row = {"name": "mine", "base_url": url, "enabled": True}
    pages = SimpleNamespace(list_providers=lambda: [row], get_active_profile=dict, resolve_provider_credentials=lambda _: (url, ""))
    assert [r["local"] for r in rows_at(pages, dict(row, name="new"))] == [True]  # its setup asks for no key


@pytest.mark.parametrize("url,local", [
    ("http://127.0.0.1:11434/v1", True), ("http://192.168.1.20:8000/v1", True),
    ("https://localhost.example.com/v1", False), (RENTED[0], False),
])
def test_a_turn_is_local_only_by_the_host_that_saw_it(url, local):
    client = SimpleNamespace(provider_name="mine", config=SimpleNamespace(base_url=url, model="m"), _direct_base_url=url)
    assert bool(_local_ref(client)) is local


@pytest.mark.parametrize("url,status", [
    ("http://localhost:1234/v1", "ok"), ("http://192.168.1.20:8000/v1", "ok"), (RENTED[0], "ok"),
    ("https://api.example.com/v1?from=localhost", "degraded"),
])
def test_health_asks_for_a_key_only_where_one_is_needed(monkeypatch, url, status):
    profile = {"model": "m", "base_url": url, "api_key": ""}
    monkeypatch.setattr("kazma_core.model_registry.get_model_registry",
                        lambda: SimpleNamespace(get_active_profile=lambda: profile))
    assert health.check_llm_provider()["status"] == status


# ── the gate: no code reads "this computer" out of an address's text ──
_NAMES = {"localhost", "127.0.0.1", "0.0.0.0", "::1", "[::1]", ":11434", "://localhost", "://127.0.0.1", "://[::1]"}
PACKAGES = ("kazma-core", "kazma-ui", "kazma-gateway", "kazma-cli", "kazma-tui", "kazma-skills")


def text_searches(source: str) -> list[int]:
    """Lines with ``"localhost" in url`` or ``for t in ("localhost", ...)``."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Compare) and isinstance(node.ops[0], (ast.In, ast.NotIn)):
            found += [node.lineno] * (isinstance(node.left, ast.Constant) and node.left.value in _NAMES)
        elif isinstance(node, ast.comprehension) and isinstance(node.iter, (ast.Tuple, ast.List, ast.Set)):
            found += [i.lineno for i in node.iter.elts if isinstance(i, ast.Constant) and i.value in _NAMES][:1]
    return found


def test_no_code_searches_an_address_for_this_computers_name():
    root = Path(__file__).resolve().parents[1]
    found = [f"{path.relative_to(root).as_posix()}:{line}" for package in PACKAGES
             for path in sorted((root / package).rglob("*.py")) if "tests" not in path.parts
             for line in text_searches(path.read_text(encoding="utf-8"))]
    assert not found, f"Ask kazma_core.url_utils.url_is_this_pc (or live_llm.url_is_local): {found}"


def test_negative_control_the_gate_sees_a_text_search():
    assert text_searches('a = "localhost" in url\nb = any(h in url for h in ("127.0.0.1", "x"))\n') == [1, 2]
    assert not text_searches('a = host in ("localhost", "127.0.0.1")\nb = "x" in url\n')
