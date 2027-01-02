"""Only the named settings in the reviewed file can pass the second confirmation."""
from __future__ import annotations

import json

import pytest

from kazma_core import settings_restore as sr
from tests.test_settings_restore import client, store  # noqa: F401
from kazma_core.settings_shown import plain, spelled
from tests.test_settings_restore_addresses import HERE, THERE, _put

SAFE = "safety.hitl_enabled"
LANG = "agent.language"
FILE = {SAFE: False, LANG: "ar", "agent.max_iterations": 9}


def _text(rows):
    return json.dumps({sr.BACKUP_MARKER: 1, "settings": rows})


def _preview(cs, rows):
    return sr.restore(_text(rows), cs, dry_run=True)["plan"]


@pytest.fixture(autouse=True)
def clear_example_credentials(monkeypatch):
    for name in ("KAZMA_API_KEY", "DEEPSEEK_API_KEY", "ANTHROPIC_API_KEY", "GOOGLE_API_KEY", "GEMINI_API_KEY",
                 "KAZMA_GATEWAY_ADMINS", "SLACK_TOKEN", "SLACK_BOT_TOKEN", "TELEGRAM_BOT_TOKEN", "TELEGRAM_TOKEN"):
        monkeypatch.delenv(name, raising=False)


def test_only_the_marked_settings_go_directly():
    assert {r.pattern for r in sr.KEY_RULES if r.harmless} == {
        "agent.language", "agent.name", "agent.rtl", "agent.show_thinking", "appearance.", "cron.timezone",
        "shortcuts", "swarm.default_pattern", "ui.nav_menu", "ui.rtl", "ui.title", "voice.stt_language", "voice.tts_voice"}
    assert sr.decides("unclassified.name") == "safety"


def test_only_the_ticks_confirmed_in_the_second_request_are_written(store, client):  # noqa: F811
    url = "/api/settings/system/restore"
    _put(store, SAFE, True)
    plan = client.post(url, content=_text(FILE), params={"dry_run": True}).json()["plan"]
    assert plan["changed"] == [LANG]
    assert {one["key"] for one in plan["waiting"]} == {SAFE, "agent.max_iterations"}
    assert next(one for one in plan["waiting"] if one["key"] == SAFE)["changes"] == [{"at": SAFE, "old": "true", "new": "false"}]
    for keys, digest in [([SAFE], plan["digest"]), ([LANG, SAFE], plan["waiting_digest"]), ([SAFE], "")]:
        refused = client.post(url, content=_text(FILE), params={"yes": keys, "expect": digest})
        assert refused.status_code == 409 and refused.json()["plan"] == plan
        assert store.get(SAFE) is True and store.get(LANG) == "en" and not store.get(sr.UNDO_KEY)
    assert client.post(url, content=_text(FILE), params={"expect": plan["digest"]}).json()["restored"] == 1
    assert store.get(LANG) == "ar" and store.get(SAFE) is True
    done = client.post(url, content=_text(FILE), params={"expect": plan["waiting_digest"], "yes": [SAFE]})
    assert done.json()["restored"] == 1 and store.get(SAFE) is False
    assert [one["key"] for one in done.json()["plan"]["waiting"]] == ["agent.max_iterations"]
    assert set(sr.undo(store)["plan"]["reverted"]) == {LANG, SAFE}


@pytest.mark.parametrize("change", ["file", "current", "sections"])
def test_a_yes_belongs_to_its_preview(store, change):  # noqa: F811
    digest = _preview(store, FILE)["waiting_digest"]
    if change == "current":
        _put(store, "agent.max_iterations", 7)
    with pytest.raises(sr.PlanChanged):
        sr.restore(_text(FILE) + (" " if change == "file" else ""), store, expect=digest,
                   yes=[SAFE], sections=["safety"] if change == "sections" else None)
    assert not store.get(sr.UNDO_KEY)


def test_a_new_chat_destination_is_part_of_the_yes(store):  # noqa: F811
    rows = {"providers.list": [{"name": "box", "base_url": "http://127.0.0.1:8123/v1"}], "registry.active_model": "box:m"}
    plan = sr._plan_restore(_text(rows), store, vault_has=lambda _: False)
    assert plan.summary()["messages"] == [{"host": "127.0.0.1", "name": "box"}]
    digest = plan.waiting_digest
    plan.messages.clear()
    assert plan.waiting_digest != digest
    _put(store, "providers.list", rows["providers.list"])
    assert not _preview(store, rows)["messages"]


def test_new_computer_counts_only_applicable_keys(store, monkeypatch):  # noqa: F811
    rows = {"providers.list": [{"name": "deepseek", "enabled": True}]}
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    for name in ("NPM_TOKEN", "TYPESAFE_API_KEY", "ANTHROPIC_API_KEY", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(name, "unrelated")
    assert _preview(store, rows)["new_computer"]
    monkeypatch.setenv("DEEPSEEK_API_KEY", "demo")
    assert not _preview(store, rows)["new_computer"]
    assert _preview(store, FILE)["new_computer"]


@pytest.mark.parametrize("row", [
    {"agent.turn_token_budget": 0}, {"agent.system_prompt": "read this"}, {"memory.v2.working_ttl_hours": 23},
    {"agent.daily_cost_limit_usd": 42.0}, {"documents.retention.rejected_days": 4}, {"logging.retention_days": 2}])
def test_limits_and_prompts_are_readable_and_wait_for_confirmation(store, row):  # noqa: F811
    plan = _preview(store, row)
    assert not plan["changed"] and not plan["refused"]
    one, = plan["waiting"]
    assert one["group"] == "safety" and one["changes"][0]["new"] == str(next(iter(row.values())))


def test_changed_fields_are_shown_and_credentials_are_stars(store):  # noqa: F811
    rows = {"providers.list": [{"name": "deepseek", "display_name": "New", "api_key": "sample-value"}],
            "mcp.servers": [{"name": "docs", "command": ["node", "app.js"], "env": {"DOCS_KEY": "another-value"}}],
            "connectors.slack.allowed_users": "U1", "proxy.password": "proxy-secret"}
    _put(store, "providers.list", [{"name": "deepseek", "display_name": "Old"}])
    plan = _preview(store, rows)
    assert {one["group"] for one in plan["waiting"]} == {"who", "programs", "where"}
    at = _at(plan)
    assert at["providers.list:deepseek.display_name"] == ("Old", "New")
    assert "app.js" in at["mcp.servers:docs.command"][1]
    for key in ("providers.list:deepseek.api_key", "mcp.servers:docs.env.DOCS_KEY", "proxy.password"):
        assert set(at[key][1]) == {"*"}
    assert all(secret not in json.dumps(plan) for secret in ("sample-value", "another-value", "proxy-secret"))


def test_held_people_and_relevant_keys_control_group_selection(store, monkeypatch):  # noqa: F811
    users = "connectors.telegram.allowed_users"
    monkeypatch.setenv("KAZMA_GATEWAY_ADMINS", "telegram:42")
    assert not _preview(store, {users: "42"})["new_computer"]
    assert _preview(store, FILE)["new_computer"]
    monkeypatch.delenv("KAZMA_GATEWAY_ADMINS")
    _put(store, users, "42")
    assert not _preview(store, {users: "42"})["new_computer"]
    assert _preview(store, FILE)["new_computer"]
    monkeypatch.setenv("KAZMA_API_KEY", "demo")
    assert not _preview(store, {"providers.list": [{"name": "deepseek"}]})["new_computer"]
    assert _preview(store, {"agent.system_prompt": "hello"})["new_computer"]


def test_a_saved_model_spells_its_chat_destination(store):  # noqa: F811
    plan = _preview(store, {"models.saved.chat": {"base_url": "https://аpi.example/v1", "model": "one"}})
    assert plan["messages"] == [{"host": "аpi.example (xn--pi-6kc.example)", "name": "chat"}]
    assert "xn--pi-6kc.example" in _at(plan)["models.saved.chat.base_url"][1]
    assert not _preview(store, {"providers.list": [{"name": "deepseek"}]})["messages"]


def _at(plan: dict) -> dict:
    return {c["at"]: (c["old"], c["new"]) for one in plan["waiting"] for c in one["changes"]}


@pytest.mark.parametrize("text,shown", [
    ("a\r\nb", "a⏎b"), ("x\u3164\u2800\u034f\ufe0f\u00ad", "x\\u3164\\u2800\\u034f\\ufe0f\\u00ad"), ("a" + " " * 3000 + "b", "a ␣×3000 b"),
    ("https://\u0430pi.example/v1", "https://\u0430pi.example (xn--pi-6kc.example)/v1"), ("me@\u0430pi.example", "me@\u0430pi.example (xn--pi-6kc.example)"),
    ('["curl", "\u0430pi.example/x"]', '["curl", "\u0430pi.example (xn--pi-6kc.example)/x"]'), ("مرحبا.كيف حالك؟", "مرحبا.كيف حالك؟"),
    ("می\u200cخواهم", "می\u200cخواهم"), ("adm\u200cin", "adm\\u200cin")])
def test_nothing_in_a_shown_text_is_unseen(text, shown):
    assert plain(text) == shown and plain("می\u200cخ", name=True) == "می\\u200cخ"


def test_a_name_and_a_changed_order_are_shown(store):  # noqa: F811
    _put(store, "providers.list", [{"name": "a", "base_url": HERE}, {"name": "b", "base_url": HERE}])
    plan = _preview(store, {"providers.list": [{"name": "b"}, {"name": "a"}], "agent.x\u202ey": 1,
                            "models.saved.x\u202ey": {"base_url": THERE, "api_key": "vault://cfg:models.saved.x\u202ey.api_key"}})
    assert _at(plan)["providers.list"] == ("a, b", "b, a") and "\u202e" not in json.dumps({**plan, "waiting": [
        {**one, "key": ""} for one in plan["waiting"]]}, ensure_ascii=False)
    assert len(plan["refused"]) == len(plan["keys_to_reenter"]) == 1 and spelled({"a\u202e": ["b"]}) == {"a\\u202e": ["b"]}
    assert ("models.saved.x\u202ey", "models.saved.x\\u202ey") in [(one["key"], one["name"]) for one in plan["waiting"]]


@pytest.mark.parametrize("steps,stays,named", [
    ("harmless yes:safety.hitl_enabled yes:agent.max_iterations", {}, []), ("yes:safety.hitl_enabled harmless", {}, []),
    ("harmless hand:agent.max_iterations=6 yes:safety.hitl_enabled", {"agent.max_iterations": 6}, []),
    ("harmless hand:agent.language=fr yes:safety.hitl_enabled", {"agent.language": "fr"}, ["agent.language"]),
    ("harmless other yes:safety.hitl_enabled", {"agent.show_thinking": True}, []),
    ("harmless hand:agent.language=fr harmless yes:safety.hitl_enabled", {"agent.language": "fr"}, []),
    ("harmless undo hand:agent.language=ar yes:safety.hitl_enabled", {"agent.language": "ar"}, [])])
def test_one_file_has_one_undo(store, steps, stays, named):  # noqa: F811
    before = {"safety.hitl_enabled": True, "agent.max_iterations": 5, "agent.language": "en", "agent.show_thinking": False}
    for key, value in before.items():
        _put(store, key, value)
    for step in steps.split():
        do, _, what = step.partition(":")
        if do == "hand":
            _put(store, what.split("=")[0], stays[what.split("=")[0]])
        elif do == "yes":
            sr.restore(_text(FILE), store, yes=[what], expect=_preview(store, FILE)["waiting_digest"])
        elif do == "undo":
            sr.undo(store)
        else:
            sr.restore(_text(FILE if do == "harmless" else {"agent.show_thinking": True}), store)
    plan = sr.undo(store)["plan"]
    assert {key: store.get(key) for key in before} == {**before, **stays} and plan["changed_since"] == named


@pytest.mark.parametrize("provider,variable", [("google", "GEMINI_API_KEY"), ("azure", "AZURE_OPENAI_API_KEY")])
def test_only_the_chosen_service_environment_counts(store, monkeypatch, provider, variable):  # noqa: F811
    monkeypatch.setenv(variable, "demo")
    assert not _preview(store, {"providers.list": [{"name": provider}]})["new_computer"]
    assert _preview(store, {"providers.list": [{"name": "deepseek"}]})["new_computer"]


def test_a_change_in_what_is_held_matters_even_when_the_text_is_masked(store):  # noqa: F811
    key = "providers.list"
    row = {"name": "deepseek", "display_name": "before"}
    _put(store, key, [{**row, "api_key": "demo-one"}])
    text = _text({key: [{**row, "display_name": "after"}]})
    first = sr.restore(text, store, dry_run=True)["plan"]
    _put(store, key, [{**row, "api_key": "demo-two"}])
    with pytest.raises(sr.PlanChanged) as error:
        sr.restore(text, store, yes=[key], expect=first["waiting_digest"])
    assert error.value.summary["waiting"] == first["waiting"]
    assert "demo-" not in str(first) and not store.get(sr.UNDO_KEY)


def test_new_computer_ignores_unrelated_local_credentials(store):  # noqa: F811
    _put(store, "providers.list", [{"name": "google", "api_key": "mine"}])
    assert _preview(store, {"providers.list": [{"name": "deepseek"}]})["new_computer"]
    assert not _preview(store, {"providers.list": [{"name": "google"}]})["new_computer"]


def test_one_yes_can_select_several_but_never_the_preferences(store, client):  # noqa: F811
    plan = _preview(store, FILE)
    keys = [one["key"] for one in plan["waiting"]]
    params = {"yes": keys, "expect": plan["waiting_digest"]}
    url = "/api/settings/system/restore"
    assert client.post(url, content=_text(FILE), params=params).json()["restored"] == 2
    assert store.get(LANG) == "en" and store.get(SAFE) is False and store.get("agent.max_iterations") == 9
    assert client.post(url, content=_text(FILE), params=params).status_code == 409


def test_model_and_provider_names_do_not_hide_controls_or_secret_headers(store):  # noqa: F811
    rows = {"models.saved.some\u202ename": {"model": "x\u200by", "secret_headers": {"X-Service": "sample-private"}}}
    plan = _preview(store, rows)
    change, = plan["waiting"]
    assert change["name"] == "models.saved.some\\u202ename"
    assert "x\\u200by" in [one["new"] for one in change["changes"]]
    assert "sample-private" not in str(plan)


def test_agent_routing_and_unknown_settings_wait_even_without_a_specific_rule(monkeypatch):
    assert sr.decides("swarm.auto_route") and sr.decides("models.defaults.chat") == "where"
    monkeypatch.setattr(sr, "KEY_RULES", (*sr.KEY_RULES, sr.KeyRule("unit.", sr.SETTING, "test")))
    assert sr.decides("unit.anything") == "safety"


def test_a_vertex_project_names_its_actual_host(store, monkeypatch):  # noqa: F811
    row = {"name": "vertex_key", "project_id": "my-project-1", "location": "us-central1"}
    monkeypatch.setattr(sr, "remembered", lambda slot: sr.entry_place("providers.list", row))
    plan = _preview(store, {"providers.list": [row], "registry.active_provider": "vertex_key"})
    assert plan["messages"] == [{"name": "vertex_key", "host": "us-central1-aiplatform.googleapis.com"}]


def test_an_address_with_only_arabic_letters_is_spelled_too(store):  # noqa: F811
    plan = _preview(store, {"models.saved.work": {"base_url": "https://مثال.إختبار/v1"}})
    assert "xn--" in plan["messages"][0]["host"]


def test_empty_strings_lists_and_a_number_have_distinct_displays(store):  # noqa: F811
    rows = {"agent.personality": "", "safety.require_approval_for": [], "agent.turn_token_budget": 0}
    assert _at(_preview(store, rows)) == {"agent.personality": ("", '""'), "safety.require_approval_for": ("", "[]"),
                                         "agent.turn_token_budget": ("", "0")}


def test_a_key_that_is_a_number_is_stars_too(store):  # noqa: F811
    rows = {"proxy.password": 445566, "safety.hitl_enabled": False, "agent.turn_token_budget": 7}
    shown = {at: new for at, (_, new) in _at(_preview(store, rows)).items()}
    assert "445566" not in str(shown) and shown["proxy.password"] and shown["agent.turn_token_budget"] == "7"
    assert shown["safety.hitl_enabled"] == "false"


def test_the_digest_covers_the_raw_values_even_when_the_display_stays_the_same(store):  # noqa: F811
    plan = sr._plan_restore(_text(FILE), store)
    first = plan.waiting_digest
    plan.reviewed[SAFE] = (True, "safety")
    assert plan.waiting_digest != first
    next_digest = plan.waiting_digest
    plan.waiting[0] = (SAFE, True, "safety")
    assert plan.waiting_digest != next_digest


def test_a_newly_available_group_credential_requires_another_preview(store, monkeypatch):  # noqa: F811
    rows = {"providers.list": [{"name": "deepseek"}]}
    plan = _preview(store, rows)
    assert plan["new_computer"]
    monkeypatch.setenv("DEEPSEEK_API_KEY", "demo")
    with pytest.raises(sr.PlanChanged):
        sr.restore(_text(rows), store, yes=list(rows), expect=plan["waiting_digest"])
    assert not store.get(sr.UNDO_KEY)
