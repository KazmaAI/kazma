"""Embedding credentials follow the selected server."""

from __future__ import annotations

import pytest
from kazma_core.memory import embedder, health
from kazma_core.provider_endpoints import ENDPOINTS

OPENAI = "https://api.openai.com/v1"
NVIDIA = "https://integrate.api.nvidia.com/v1"
VOYAGE = "https://api.voyageai.com/v1"
CUSTOM = "https://embed.example.invalid/v1"
KEYS = {"OPENAI_API_KEY": "demo-openai", "NVIDIA_API_KEY": "demo-nvidia",
        "NGC_API_KEY": "demo-ngc", "VOYAGE_API_KEY": "demo-voyage"}


@pytest.fixture
def settings(monkeypatch):
    for name in (*KEYS, "MY_EMBED_KEY", "KAZMA_EMBED_API_KEY", "KAZMA_EMBED_PROVIDER", "KAZMA_EMBED_BASE_URL",
                 "KAZMA_EMBED_FLEET", "KAZMA_EMBED_MODEL", "KAZMA_VECTOR_MODEL"):
        monkeypatch.delenv(name, raising=False)
    cfg = {"provider": "openai-compatible", "base_url": OPENAI}
    monkeypatch.setattr("kazma_core.config_loader.install_yaml_section", lambda *_: {})
    monkeypatch.setattr(embedder, "_store_embedding_overrides", lambda: dict(cfg))
    monkeypatch.setattr(embedder, "_embedder", None)
    return cfg


@pytest.mark.parametrize("url, expected", [
    (OPENAI, "demo-openai"), (NVIDIA, "demo-nvidia"), (VOYAGE, "demo-voyage"),
    ("https://API.OPENAI.COM/v1/", "demo-openai"), ("https://api.openai.com:443/v1", "demo-openai"), (CUSTOM, ""),
    ("https://ai.api.nvidia.com/v1/retrieval/nvidia", "demo-nvidia"),
    ("https://api.openai.com.example.invalid/v1", ""), (CUSTOM + "/api.openai.com", ""),
    ("https://api.openai.com@embed.example.invalid/v1", ""), ("http://api.openai.com/v1", ""),
])
def test_key_follows_address(settings, monkeypatch, url, expected):
    settings["base_url"] = url
    for name, value in KEYS.items():
        monkeypatch.setenv(name, value)
    cfg = embedder._read_embedding_config()
    assert cfg["api_key"] == expected
    plan = embedder._plan_embedder(cfg)
    assert plan.get("api_key", "") == expected
    assert plan["fell_back"] is (not expected)
    public = embedder.get_embedding_config()
    assert public["api_key_present"] is bool(expected)
    assert "api_key" not in public


@pytest.mark.parametrize("url, name", [(OPENAI, "NVIDIA_API_KEY"), (NVIDIA, "OPENAI_API_KEY"),
                                      (CUSTOM, "NGC_API_KEY"), (VOYAGE, "OPENAI_API_KEY")])
def test_plan_requires_a_matching_key(settings, monkeypatch, url, name):
    monkeypatch.setenv(name, KEYS[name])
    settings.update(base_url=url, model="demo-model", dim=2, api_key="")
    assert embedder._plan_embedder(settings)["why"] == "no_api_key"


@pytest.mark.parametrize("provider, url, name", [
    ("openai", OPENAI, "OPENAI_API_KEY"), ("voyage", VOYAGE, "VOYAGE_API_KEY"),
    ("nim", NVIDIA, "NGC_API_KEY"), ("remote", CUSTOM, "MY_EMBED_KEY"),
])
def test_one_key_builds_the_selected_embedder(settings, monkeypatch, provider, url, name):
    settings.update(provider=provider, base_url="" if provider in embedder.HOSTED_PRESETS else url)
    if url == CUSTOM:
        settings["api_key_env"] = name
    monkeypatch.setenv(name, "demo-only")
    remote = embedder.get_embedder()
    assert isinstance(remote, embedder.OpenAICompatibleEmbedder)
    assert (remote._base_url, remote._api_key) == (url, "demo-only")


@pytest.mark.parametrize("provider", embedder.HOSTED_PRESETS)
def test_embedding_key_takes_priority(provider):
    cfg = embedder.apply_hosted_fleet_defaults(
        {"provider": provider}, environ={**KEYS, "KAZMA_EMBED_API_KEY": "demo-embed", "KAZMA_EMBED_FLEET": "1"},
    )
    assert cfg["api_key"] == "demo-embed"


def _check_remote(url, key):
    cfg = embedder._read_embedding_config()
    assert (cfg["base_url"], cfg["api_key"]) == (url, key)
    plan = embedder._plan_embedder(cfg)
    assert (plan["kind"], plan["base_url"], plan["api_key"]) == ("remote", url, key)


@pytest.mark.parametrize("provider, variable, named", [
    ("openai", "OPENAI_API_KEY", True), ("voyage", "KAZMA_EMBED_API_KEY", False),
    ("openai", "OPENAI_API_KEY", False),
])
def test_yaml_preset_uses_its_address(settings, monkeypatch, health_row, provider, variable, named):
    settings.clear()
    block = {"provider": provider, "base_url": NVIDIA, "model": embedder.DEFAULT_MODEL}
    if named:
        block["api_key_env"] = variable
    monkeypatch.setattr("kazma_core.config_loader.install_yaml_section", lambda *_: block)
    monkeypatch.setenv(variable, "demo-only")
    _check_remote(embedder.HOSTED_PRESETS[provider]["base_url"], "demo-only")
    assert health_row()["status"] == "ok"


def test_preset_health_names_its_key(settings, monkeypatch, health_row):
    settings.clear()
    monkeypatch.setattr("kazma_core.config_loader.install_yaml_section",
                        lambda *_: {"provider": "openai", "base_url": NVIDIA})
    detail = health_row()["detail"]
    assert "OPENAI_API_KEY" in detail and "NVIDIA_API_KEY" not in detail


def test_preset_over_saved_example_and_explicit_address(settings, monkeypatch):
    settings["base_url"] = NVIDIA
    monkeypatch.setenv("KAZMA_EMBED_PROVIDER", "openai")
    monkeypatch.setenv("KAZMA_EMBED_API_KEY", "demo-only")
    _check_remote(OPENAI, "demo-only")
    monkeypatch.setenv("KAZMA_EMBED_BASE_URL", NVIDIA)
    _check_remote(NVIDIA, "demo-only")


@pytest.mark.parametrize("model", ["nvidia/demo", "baai/bge-m3", "snowflake/demo"])
def test_maker_qualified_model_keeps_its_address(settings, monkeypatch, model):
    settings.clear()
    monkeypatch.setattr("kazma_core.config_loader.install_yaml_section",
                        lambda *_: {"provider": "local", "base_url": NVIDIA})
    monkeypatch.setenv("KAZMA_EMBED_PROVIDER", "openai")
    monkeypatch.setenv("KAZMA_EMBED_MODEL", model)
    monkeypatch.setenv("NVIDIA_API_KEY", "demo-nvidia")
    _check_remote(NVIDIA, "demo-nvidia")
    assert embedder._read_embedding_config()["model"] == model


@pytest.mark.parametrize("model", [embedder.DEFAULT_MODEL, embedder.LIGHT_MODEL,
                                  "intfloat/multilingual-e5-large", "text-embedding-3-large"])
@pytest.mark.parametrize("example", [NVIDIA, NVIDIA + "/", NVIDIA.replace("integrate", "Integrate")])
def test_a_preset_leaves_the_example_and_its_key(settings, monkeypatch, model, example):
    """NVIDIA's key, named for the example address, stays behind with it."""
    settings.update(provider="local", base_url=example, model=model, api_key_env="NVIDIA_API_KEY")
    monkeypatch.setenv("KAZMA_EMBED_PROVIDER", "openai")
    monkeypatch.setenv("NVIDIA_API_KEY", "demo-nvidia")
    assert embedder._read_embedding_config()["api_key"] == ""
    monkeypatch.setenv("OPENAI_API_KEY", "demo-openai")
    _check_remote(OPENAI, "demo-openai")
    sent = embedder._read_embedding_config()["model"]
    assert sent == ("text-embedding-3-small" if "/" in model else model)


@pytest.mark.parametrize("provider, address, named, url, key", [
    ("voyage", NVIDIA, "OPENAI_API_KEY", VOYAGE, "demo-embed"), ("openai", "", "NGC_API_KEY", OPENAI, "demo-embed"),
    ("openai", " ", "OPENAI_API_KEY", OPENAI, "demo-openai"), ("voyage", "", "MY_EMBED_KEY", VOYAGE, "demo-own"),
    ("voyage", CUSTOM, "OPENAI_API_KEY", CUSTOM, "demo-openai"),
])
def test_a_presets_address_gets_no_other_providers_key(settings, monkeypatch, provider, address, named, url, key):
    settings.update(provider=provider, base_url=address, model="demo/model", api_key_env=named)
    for name, value in {**KEYS, "MY_EMBED_KEY": "demo-own", "KAZMA_EMBED_API_KEY": "demo-embed"}.items():
        monkeypatch.setenv(name, value)
    _check_remote(url, key)
    assert (embedder._read_embedding_config()["model"] == "demo/model") is (url == CUSTOM)


@pytest.mark.parametrize("region, url", ENDPOINTS["openai"])
def test_openai_regions_use_openai_key(settings, monkeypatch, region, url):
    settings["base_url"] = url
    monkeypatch.setenv("OPENAI_API_KEY", "demo-openai")
    _check_remote(url, "demo-openai")


def test_fleet_prefers_the_preset_key(settings, monkeypatch):
    settings.clear()
    monkeypatch.setenv("KAZMA_EMBED_FLEET", "1")
    monkeypatch.setenv("OPENAI_API_KEY", "demo-openai")
    monkeypatch.setenv("KAZMA_EMBED_API_KEY", "demo-embed")
    _check_remote(OPENAI, "demo-openai")
    monkeypatch.delenv("OPENAI_API_KEY")
    _check_remote(OPENAI, "demo-embed")


def test_named_preset_respects_the_configured_address(settings, monkeypatch):
    settings.update(provider="openai")
    monkeypatch.setenv("KAZMA_EMBED_BASE_URL", CUSTOM)
    monkeypatch.setenv("OPENAI_API_KEY", "demo-openai")
    assert not embedder.get_embedding_config()["api_key_present"]
    monkeypatch.setenv("KAZMA_EMBED_API_KEY", "demo-embed")
    assert embedder._read_embedding_config()["api_key"] == "demo-embed"
    settings["api_key_env"] = "OPENAI_API_KEY"
    assert embedder._read_embedding_config()["api_key"] == "demo-openai"


@pytest.mark.parametrize("name", ["OPENAI_API_KEY", "NVIDIA_API_KEY", "MY_EMBED_KEY"])
def test_gateway_uses_the_named_key(settings, monkeypatch, health_row, name):
    settings.clear()
    gateway = {"provider": "openai-compatible", "base_url": CUSTOM, "api_key_env": name, "dim": 1536}
    monkeypatch.setattr("kazma_core.config_loader.install_yaml_section", lambda *_: gateway)
    monkeypatch.setenv(name, "demo-gateway")
    cfg = embedder._read_embedding_config()
    assert cfg["api_key"] == "demo-gateway"
    assert embedder.get_embedding_config()["api_key_present"]
    plan = embedder._plan_embedder(cfg)
    assert (plan["kind"], plan["base_url"], plan["dim"], plan["api_key"]) == (
        "remote", CUSTOM, 1536, "demo-gateway")
    assert health_row()["status"] == "ok"


def test_first_nonblank_embedding_key_wins(settings, monkeypatch):
    settings["api_key_env"] = "MY_EMBED_KEY"
    monkeypatch.setenv("MY_EMBED_KEY", "demo-choice")
    monkeypatch.setenv("KAZMA_EMBED_API_KEY", "demo-embed")
    monkeypatch.setenv("OPENAI_API_KEY", "demo-openai")
    assert embedder._read_embedding_config()["api_key"] == "demo-choice"
    monkeypatch.setenv("MY_EMBED_KEY", " ")
    assert embedder._read_embedding_config()["api_key"] == "demo-embed"
    monkeypatch.setenv("KAZMA_EMBED_API_KEY", "")
    assert embedder._read_embedding_config()["api_key"] == "demo-openai"


def test_openai_preset_over_the_local_defaults(settings, monkeypatch):
    settings.clear()
    monkeypatch.setattr("kazma_core.config_loader.install_yaml_section",
                        lambda *_: {"provider": "local", "base_url": NVIDIA})
    monkeypatch.setenv("KAZMA_EMBED_PROVIDER", "openai")
    monkeypatch.setenv("OPENAI_API_KEY", "demo-only")
    remote = embedder.get_embedder()
    assert isinstance(remote, embedder.OpenAICompatibleEmbedder)
    assert remote._base_url == OPENAI
    assert remote._api_key == "demo-only"


@pytest.fixture
def health_row(monkeypatch):
    monkeypatch.setattr("kazma_core.memory.v2_health.build_v2_health", lambda: {})
    monkeypatch.setattr("kazma_core.memory.backends.get_backends_cfg", lambda: {})
    monkeypatch.setattr("kazma_core.memory.forget_journal.health", lambda: {
        "failing": [], "oldest_pending_s": 0, "oldest_remote_delete_s": 0, "entries": 0,
    })

    def read():
        return next(c for c in health.build_memory_health()["components"] if c["id"] == "embedder")

    return read


@pytest.mark.parametrize("fallback", [False, True])
@pytest.mark.parametrize("url, name, expected", [
    (OPENAI, "NVIDIA_API_KEY", "warn"), (NVIDIA, "OPENAI_API_KEY", "warn"),
    (OPENAI, "OPENAI_API_KEY", "ok"), (VOYAGE, "VOYAGE_API_KEY", "ok"),
    (CUSTOM, "KAZMA_EMBED_API_KEY", "ok"),
])
def test_health_reports_the_selected_key(settings, monkeypatch, health_row, url, name, expected, fallback):
    settings["base_url"] = url
    monkeypatch.setenv(name, "demo-only")
    if fallback:
        def unavailable():
            raise OSError("settings unavailable")

        monkeypatch.setattr(embedder, "get_embedding_config", unavailable)
        monkeypatch.setattr(health, "_read_memory_cfg", lambda: {"embedding": settings})
    row = health_row()
    assert row["status"] == expected
    assert "demo-only" not in str(row)


@pytest.mark.parametrize("sample, status", [([1.0], "warn"), ([], "error")])
def test_health_names_the_missing_remote_key_with_a_local_model(settings, monkeypatch, health_row, sample, status):
    monkeypatch.setenv("NVIDIA_API_KEY", "demo-nvidia")
    local = embedder.LocalSentenceTransformerEmbedder(allow_download=False)
    monkeypatch.setattr(local, "encode", lambda text: sample)
    monkeypatch.setattr(embedder, "_embedder", local)
    monkeypatch.setattr(health, "_health_embed_cache", {})
    monkeypatch.setattr(health, "_health_embed_cache_ts", 0.0)
    row = health_row()
    assert row["status"] == status
    assert "no API key" in row["detail"]
    assert "NVIDIA" not in row["detail"]
    assert "OPENAI_API_KEY" in row["detail"]


@pytest.mark.parametrize("url, configured, names", [
    (OPENAI, "MY_EMBED_KEY", "MY_EMBED_KEY or KAZMA_EMBED_API_KEY or OPENAI_API_KEY"),
    (NVIDIA, "", "KAZMA_EMBED_API_KEY or NVIDIA_API_KEY or NGC_API_KEY"),
    (VOYAGE, "VOYAGE_API_KEY", "VOYAGE_API_KEY or KAZMA_EMBED_API_KEY"),
    (CUSTOM, "OPENAI_API_KEY", "OPENAI_API_KEY or KAZMA_EMBED_API_KEY"),
    (CUSTOM, "KAZMA_PRIVATE_TEST", "KAZMA_EMBED_API_KEY"),
])
def test_health_and_log_name_the_available_key_variables(
    settings, monkeypatch, health_row, caplog, url, configured, names,
):
    settings.update(base_url=url, api_key_env=configured)
    monkeypatch.setenv("KAZMA_PRIVATE_TEST", "demo-private")
    row = health_row()
    assert row["status"] == "warn"
    assert names in row["detail"]
    assert "KAZMA_PRIVATE_TEST" not in row["detail"]
    assert isinstance(embedder.get_embedder(), embedder.LocalSentenceTransformerEmbedder)
    assert names in caplog.text
    assert "demo-private" not in caplog.text
