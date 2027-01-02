"""Only the named settings in the reviewed file can pass the second confirmation."""
from __future__ import annotations

import json

import pytest

from kazma_core import settings_restore as sr
from tests.test_settings_restore import client, store  # noqa: F401
from tests.test_settings_restore_addresses import _put

SAFE = "safety.hitl_enabled"
LANG = "agent.language"
FILE = {SAFE: False, LANG: "ar", "agent.max_iterations": 9}


def _text(rows):
    return json.dumps({sr.BACKUP_MARKER: 1, "settings": rows})


def _preview(cs, rows):
    return sr.restore(_text(rows), cs, dry_run=True)["plan"]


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
