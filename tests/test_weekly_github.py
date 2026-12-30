"""Only complete, job-local GitHub reads may establish who left."""
from __future__ import annotations

import json
from urllib.parse import urlsplit

import httpx
import pytest
from kazma_core.cron.scheduler import CronScheduler
from kazma_core.cron.store import FireResult
from kazma_skills.native.git_github_manager import tools
from kazma_ui import i18n

from tests.test_cron_fire_record import _ReplyGraph, _ago, _fire, _insert, _store, capture  # noqa: F401
from tests.test_github_read import _patch_fetch


@pytest.mark.asyncio
@pytest.mark.parametrize("broken", [
    {"name": "missing login"},
    {"type": "Bot"},
    {"login": "[bot]"},
    {"login": "ab cd"}, {"login": "a](b"},
    {"login": "bad name[bot]", "type": "Bot"},
])
async def test_no_partial_or_organization_suggestion(monkeypatch, broken):
    mode = "complete"

    async def fake(method, url, **kwargs):
        assert method == "GET"
        if urlsplit(url).path.endswith("/following"):
            return httpx.Response(200, json=[{"login": "Club", "type": "Organization"}, {"login": "Ada"}])
        if mode == "broken":
            return httpx.Response(200, json=[broken])
        return httpx.Response(200, json=[])

    _patch_fetch(monkeypatch, fake, "local-test-only")
    result = await tools.github_follow_back("example")
    assert '"not_following_back":["Ada"]' in result and '"following_count":2' in result
    mode = "broken"
    incomplete = await tools.github_follow_back("example")
    assert '"complete":false' in incomplete and "Ada" not in incomplete


@pytest.mark.asyncio
@pytest.mark.parametrize("bot", [
    {"type": "Bot", "login": "helper[bot]"},
    {"login": "helper[bot]"},
    {"type": "Bot", "login": "helper"},
])
async def test_bot_rows_do_not_interrupt_the_comparison(monkeypatch, bot):
    async def fake(method, url, **kwargs):
        name = "Ada" if urlsplit(url).path.endswith("/following") else "Bea"
        return httpx.Response(200, json=[bot, {"login": name}])

    _patch_fetch(monkeypatch, fake, "local-test-only")
    result = await tools.github_follow_back("example")
    assert '"complete":true' in result
    assert '"following_count":1' in result and '"followers_count":1' in result
    assert '"not_following_back":["Ada"]' in result
    assert '"not_followed_back":["Bea"]' in result


@pytest.mark.parametrize("side", ["following", "followers"])
async def test_listed_logins(monkeypatch, side):
    async def fake(method, url, **kwargs):
        names = ["Ada", "zed-", "ab--cd", "ada_acme"] if urlsplit(url).path.endswith(side) else ["Ada"]
        return httpx.Response(200, json=[{"login": name, "type": "User"} for name in names])

    _patch_fetch(monkeypatch, fake, "local-test-only")
    result = await tools.github_follow_back("example")
    assert '"complete":true' in result
    key = "not_following_back" if side == "following" else "not_followed_back"
    assert f'"{key}":["ab--cd","ada_acme","zed-"]' in result


@pytest.mark.asyncio
@pytest.mark.parametrize("named_language", [None, "en", "ar"])
async def test_full_lists_belong_to_one_task(tmp_path, monkeypatch, capture, named_language):
    people = ["Ada", "Bea"] if named_language else ["Ada", "Bea", "zed-"]
    failure = False

    async def fake(method, url, **kwargs):
        assert method == "GET"
        path = urlsplit(url).path
        if path == "/user":
            return httpx.Response(200, json={"login": "Owner"})
        if path.endswith("/following"):
            return httpx.Response(200, json=[{"login": "Club", "type": "Organization"}, {"login": "Ada"}])
        if failure:
            return httpx.Response(200, json=[None])
        rows = [{"login": name} for name in people]
        return httpx.Response(200, json=[*rows, {"login": "helper[bot]", "type": "Bot"}])

    class Read(_ReplyGraph):
        async def ainvoke(self, state, config=None):
            for user in ["Owner"] if named_language else ["", "Owner"]:
                await tools.github_follow_back(user)
            return await super().ainvoke(state, config)

    _patch_fetch(monkeypatch, fake, "local-test-only")
    store = await _store(tmp_path)
    try:
        scheduler = CronScheduler(store=store, graph_builder=lambda: Read("wrong guess"))
        for key in ("cron-week1", "cron-week2"):
            await _insert(store, job_id=key, timing="daily at 9am", next_run=_ago(seconds=5),
                          prompt="[github-weekly]\nCall github_follow_back without a user.")
        if named_language:
            monkeypatch.setattr(i18n, "install_language", lambda: named_language)
        first = await _fire(scheduler, store, "cron-week1")
        assert "wrong guess" not in capture["sent"][-1][1]
        assert "github_snapshot" not in first.to_dict()
        if named_language:
            assert not first.github_snapshot
            assert ("اسم مستخدم" if named_language == "ar" else "username") in capture["sent"][-1][1]
            return
        assert first.github_snapshot and json.loads(first.github_snapshot)["followers"] == people
        people[:] = ["bea", "Cora"]
        for failure in (True, False):
            await store._db.execute("UPDATE cron_jobs SET next_run = ? WHERE job_id = 'cron-week1'", (_ago(seconds=2),))
            job = await _fire(scheduler, store, "cron-week1")
            if failure:
                assert job.github_snapshot == first.github_snapshot
        body = capture["sent"][-1][1]
        assert "Club" not in body and "https://github.com/Ada" in body
        assert "🆕[Cora]" in body and "🆕[bea]" not in body
        assert "Ada" in body.split("📊")[0]
        assert "https://github.com/zed-" in body.split("📊")[0]
        await _fire(scheduler, store, "cron-week2")
        assert "Ada" not in capture["sent"][-1][1].split("📊")[0]
    finally:
        await store.close()


@pytest.mark.parametrize("running", [False, True])
@pytest.mark.parametrize("cancel", [False, True])
async def test_snapshot_cleared(tmp_path, running, cancel):
    store = await _store(tmp_path)
    try:
        await _insert(store, job_id="week", timing="daily at 9am", next_run=_ago(seconds=1), github_snapshot="old")
        assert (await store.get("week")).github_snapshot == "old"
        if running:
            assert await store.claim_job("week")
        if cancel:
            assert await store.cancel("week") == ("cancel_pending" if running else "cancelled")
        else:
            assert await store.update_job("week", prompt="changed") == ("edit_pending" if running else "rescheduled")
        if running:
            result = FireResult(True, "delivering", github_snapshot="new")
            assert await store.finish_fire("week", owner="", result=result, advance=lambda *_: None)
        assert (await store.get("week")).github_snapshot == ""
    finally:
        await store.close()


@pytest.mark.parametrize("language", ["ar", "en"])
def test_every_profile_survives_telegram_splitting(monkeypatch, language):
    from kazma_core.cron.weekly_github import report
    from kazma_gateway.adapters.telegram_send import chunk_message
    from kazma_gateway.telegram_format import md_to_tg_html

    monkeypatch.setattr(i18n, "install_language", lambda: language)
    names = [f"user-{i}" for i in range(260)]
    now = dict(followers=names, following=[], not_followed_back=names, not_following_back=[], day="2026-12-28")
    text = report(now, None, {})
    assert ("أول فحص" if language == "ar" else "First complete") in text
    chunks = chunk_message(md_to_tg_html(text), parse_mode="HTML")
    assert len(chunks) > 1
    assert all(part.count("<a ") == part.count("</a>") for part in chunks)
    for name in names:
        assert any(f'<a href="https://github.com/{name}">{name}</a>' in part for part in chunks)


def test_weekly_data_never_crosses_account_or_space():
    from datetime import date
    from types import SimpleNamespace

    from kazma_core.cron.weekly_github import record, weekly_check

    job = SimpleNamespace(kind="task", prompt="[github-weekly]", capabilities="read",
                          timing="daily at 9am", tenant_id="space-a", github_snapshot="")
    def read(login):
        result = dict(complete=True, not_following_back=[], not_followed_back=[])
        with weekly_check(job, date(2026, 12, 28)) as check:
            record(login, ["Example"], [], result)
        return check, result

    first, _ = read("Owner")
    job.github_snapshot = first.snapshot
    assert read("Other")[1]["weekly"] == {"baseline": True}
    assert "since" in read("owner")[1]["weekly"]
    job.tenant_id = "space-b"
    assert read("Owner")[1]["weekly"] == {"baseline": True}
    job.capabilities = "read_write"
    assert read("Owner")[0] is None
    job.capabilities, job.prompt = "read", "ordinary task"
    assert read("Owner")[0] is None
