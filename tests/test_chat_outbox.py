"""Chat-app replies go through an outbox (resilience plan F3).

Live: 57 Slack timeouts, about 65 Discord drops and 15 Telegram failures each
lost a reply -- ``GatewayManager.send`` tried once. Now a durable reply is kept
(``chat_outbox.db``) until the platform takes it. Held here:

* a reply nothing of which arrived is tried again, for up to two hours, then
  is undeliverable: one alert, never a silent loss;
* a reply whose answer was lost (a read timeout after it left) or that partly
  arrived is never sent again; the next reply in that chat says an earlier
  message may not have reached them, in their language;
* the adapters say what each part did (``send_report``), so a read timeout
  is told from a refused connection;
* a real process killed at each stage of a send leaves exactly one delivery,
  or one honest state, never two deliveries;
* the agent's sends and scheduled deliveries are not kept here (their caller
  keeps its own retries): two outboxes would deliver twice.

Each rule has a negative control: the manager without an outbox loses the
reply.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import httpx
import pytest

from kazma_gateway import chat_outbox, send_report
from kazma_gateway.chat_outbox import GIVE_UP_AFTER_S, ChatOutbox
from kazma_gateway.gateway import BaseAdapter, GatewayManager, OutboundMessage

ROOT = Path(__file__).resolve().parents[1]


class _Fake(BaseAdapter):
    """A chat app that records what it was given and answers as scripted."""

    name = "telegram"

    def __init__(self, answers=None) -> None:
        super().__init__()
        self.answers = list(answers or [])
        self.delivered: list[str] = []
        self.calls = 0

    async def listen(self, queue, shutdown_event) -> None:  # pragma: no cover
        return None

    async def send(self, outbound: OutboundMessage) -> bool:
        self.calls += 1
        answer = self.answers.pop(0) if self.answers else "ok"
        if answer == "ok":
            send_report.part_delivered()
            self.delivered.append(outbound.text)
            return True
        if answer == "refused":
            return False
        if answer == "read_timeout":
            send_report.part_failed(httpx.ReadTimeout("lost"))
            return False
        if answer == "connect_error":
            send_report.part_failed(httpx.ConnectError("refused"))
            return False
        if answer == "partial":
            send_report.part_delivered()
            self.delivered.append(outbound.text + " [first part]")
            return False
        raise AssertionError(answer)


def _manager(tmp_path, adapter, *, outbox=True):
    manager = GatewayManager()
    manager.add_adapter(adapter)
    store = ChatOutbox(tmp_path / "chat_outbox.db") if outbox else None
    if store is not None:
        manager.set_outbox(store)
    return manager, store


def _reply(text="Your report is ready.", **kw) -> OutboundMessage:
    return OutboundMessage(target_id="telegram:42", text=text, context_metadata={"chat_id": 42}, **kw)


def _due(store: ChatOutbox, seconds: float) -> None:
    """Move every pending row's next try *seconds* earlier."""
    import sqlite3

    conn = sqlite3.connect(store.path)
    try:
        with conn:
            conn.execute("UPDATE outbox SET next_attempt_at = next_attempt_at - ?, "
                         "created_at = created_at - ? WHERE state = 'pending'", (seconds, seconds))
    finally:
        conn.close()


def _states(store: ChatOutbox) -> dict[str, int]:
    return store.counts()


# -- the outbox ------------------------------------------------------------------------


@pytest.mark.parametrize("first,second", [("one", "two"), ("الأول", "الثاني")])
@pytest.mark.parametrize("path", ["direct", "younger due", "refused again"])
async def test_order_after_restart(tmp_path, path, first, second):
    app = _Fake(["refused"])
    manager, box = _manager(tmp_path, app)
    assert not await manager.send(_reply(first))
    manager, box = _manager(tmp_path, app)
    box.recover()
    if path == "direct":
        assert (await manager.send_result(_reply(second))).outcome == "sent"
    else:
        box.begin(_reply(second), pending=True)
        if path == "refused again":
            _due(box, 31)
            app.answers.append("refused")
            await manager._drain_outbox_once()
            assert app.calls == 2 and not app.delivered and box.counts() == {"pending": 2}
            _due(box, 61)
        await manager._drain_outbox_once()
    assert [t.splitlines()[-1] for t in app.delivered] == [first, second]


async def test_half_hour_outage(tmp_path):
    attempts = []

    class Offline(_Fake):
        async def send(self, outbound):
            attempts.append(outbound.text)
            return await super().send(outbound)

    app = Offline(["refused"] * 5)
    manager, box = _manager(tmp_path, app)
    chats = "12121"
    for i, chat in enumerate(chats):
        assert not await manager.send(OutboundMessage(f"telegram:{chat}", f"{chat}.{i}"))
    assert attempts == ["1.0", "2.1", "1.0", "2.1", "1.0"] and box.counts() == {"pending": 5}
    _due(box, 1800)
    await manager._drain_outbox_once()
    arrived = [t.splitlines()[-1] for t in app.delivered]
    for chat in "12":
        assert [t for t in arrived if t.startswith(chat)] == [f"{c}.{i}" for i, c in enumerate(chats) if c == chat]
    assert len(app.delivered) == 5 and not await manager._drain_outbox_once()


async def test_two_minute_limit(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from kazma_gateway import gateway

    for module in (gateway, chat_outbox):
        monkeypatch.setattr(module, "time", SimpleNamespace(time=lambda: 1000))

    class RefusesOne(_Fake):
        async def send(self, outbound):
            if outbound.text.endswith("bad"):
                self.answers.append("refused")
            return await super().send(outbound)

    app = RefusesOne()
    manager, box = _manager(tmp_path, app)
    assert not await manager.send(_reply("bad"))
    assert (await manager.send_result(_reply("two"))).outcome == "not_sent"
    _due(box, 119)
    await manager._drain_outbox_once()
    assert not app.delivered
    _due(box, 1)
    await manager._drain_outbox_once()
    assert len(app.delivered) == 1 and app.delivered[0].endswith("two")
    assert await manager.send(_reply("three"))
    assert app.delivered[-1] == "three" and box.counts() == {"sent": 2, "pending": 1}


async def test_concurrent_handover(tmp_path):
    app, order = _Fake(["refused"]), []
    manager, box = _manager(tmp_path, app)

    async def writer():
        for _ in range(5):
            order.append(str(len(order)))
            await manager.send(_reply(order[-1]))

    await asyncio.gather(*(writer() for _ in range(10)))
    assert app.delivered == order and box.counts() == {"sent": 50}


async def test_slow_chats_hold_nobody_up(tmp_path):
    back = asyncio.Event()

    class Slow(_Fake):
        async def send(self, outbound):
            if outbound.text.startswith("slow"):
                await back.wait()
            return await super().send(outbound)

    app = Slow()
    manager, box = _manager(tmp_path, app)
    for i in range(25):  # more chats than the poller takes at once, all kept and due
        box.begin(_reply("kept") if i == 10 else OutboundMessage(f"telegram:{i}", f"slow {i}"), pending=True)
    await manager._drain_outbox_once(wait=False)
    waiting = [asyncio.create_task(manager.send(OutboundMessage(f"telegram:{i}", f"slow {i}"))) for i in range(50, 80)]
    async with asyncio.timeout(20):
        while sum(box.counts().values()) < 55:  # all thirty are on their way
            await asyncio.sleep(0.01)
        assert await manager.send(_reply("quick"))
        assert app.delivered == ["kept", "quick"]
        back.set()
        assert all(await asyncio.gather(*waiting))
        while box.counts() != {"sent": 56}:
            await manager._drain_outbox_once()
            await asyncio.sleep(0.01)
    assert len(app.delivered) == len(set(app.delivered)) == 56


async def test_held_replies_keep_the_first_ones_pace(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from kazma_gateway import gateway

    clock = [1000.0]
    for module in (gateway, chat_outbox):
        monkeypatch.setattr(module, "time", SimpleNamespace(time=lambda: clock[0]))
    app = _Fake(["refused"] * 50)
    manager, box = _manager(tmp_path, app)
    assert not await manager.send(_reply("one"))
    clock[0] += 5
    said = await manager.send_result(_reply("two"))
    assert said.outcome == "not_sent" and "kept and follows it" in said and app.calls == 2
    tries = []
    for _ in range(18):  # the poller's passes until the first one is over three minutes old
        clock[0] += 10
        before = app.calls
        await manager._drain_outbox_once()
        tries += [round(clock[0] - 1000)] * (app.calls - before)
    assert tries == [35, 105, 125, 125, 155, 155], "the first at its own pace, both from two minutes on"
    app.answers.clear()
    clock[0] += 900
    while await manager._drain_outbox_once():
        pass
    assert [t.splitlines()[-1] for t in app.delivered] == ["one", "two"]


async def test_receipt_beyond_a_full_batch(tmp_path):
    app = _Fake(["refused"] + ["ok"] * 20 + ["partial"])
    manager, box = _manager(tmp_path, app)
    for i in range(21):
        box.begin(_reply(str(i)), pending=True)
    _due(box, 121)
    assert (await manager.send_result(_reply("last"))).outcome == "partial"
    assert [t.splitlines()[-1] for t in app.delivered] == [str(i) for i in range(1, 21)] + ["last [first part]"]
    assert app.calls == 22 and box.counts() == {"sent": 20, "partial": 1, "pending": 1}


@pytest.mark.parametrize("sending", [True, False])
async def test_one_waiting_copy(tmp_path, sending):
    app, reply = _Fake(), _reply(reply_id="same")
    manager, box = _manager(tmp_path, app)
    row = box.begin(reply)
    if not sending:
        box.finish(row, "not_sent")
    result = await manager.send_result(reply)
    if sending:
        box.finish(row, "not_sent")
    _due(box, 31)
    await manager._drain_outbox_once()
    assert app.delivered == [reply.text]
    assert result.outcome == ("unknown" if sending else "not_sent")
    assert await manager.send(reply) and app.calls == 2


async def test_first_card_checks_the_question(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock

    app = _Fake()
    manager, _ = _manager(tmp_path, app)
    card = OutboundMessage("telegram:42", "approve?", context_metadata={"approval_card": "t~g"})
    monkeypatch.setattr("kazma_gateway.adapters.markup.closed_card_reason", AsyncMock(side_effect=["timed_out", ""]))
    result = await manager.send_result(card)
    assert app.calls == 0 and result == "Error: approval: timed_out"
    assert await manager.send(card)


def test_a_refused_reply_is_tried_again_and_delivered_once(tmp_path):
    adapter = _Fake(["refused", "ok"])
    manager, store = _manager(tmp_path, adapter)
    assert asyncio.run(manager.send(_reply())) is False
    assert _states(store) == {"pending": 1}
    assert asyncio.run(manager._drain_outbox_once()) == 0     # not due yet
    _due(store, 31)
    assert asyncio.run(manager._drain_outbox_once()) == 1
    assert adapter.delivered == ["Your report is ready."]
    assert _states(store) == {"sent": 1}
    assert asyncio.run(manager._drain_outbox_once()) == 0


def test_without_the_outbox_a_refused_reply_is_lost(tmp_path):
    # The negative control: the manager before F3.
    adapter = _Fake(["refused", "ok"])
    manager, _store = _manager(tmp_path, adapter, outbox=False)
    assert asyncio.run(manager.send(_reply())) is False
    assert asyncio.run(manager._drain_outbox_once()) == 0
    assert adapter.delivered == []


def test_a_reply_whose_answer_was_lost_is_never_sent_twice(tmp_path):
    adapter = _Fake(["read_timeout"])
    manager, store = _manager(tmp_path, adapter)
    assert asyncio.run(manager.send(_reply())) is False
    assert _states(store) == {"unknown": 1}
    _due(store, 10_000)
    assert asyncio.run(manager._drain_outbox_once()) == 0
    assert adapter.calls == 1
    # The next reply to that chat says so, once.
    asyncio.run(manager.send(_reply("Here is the next answer.")))
    asyncio.run(manager.send(_reply("And another.")))
    assert adapter.delivered[0].startswith("(An earlier message may not have reached you in full.)")
    assert adapter.delivered[1] == "And another."


def test_a_refused_connection_is_tried_again(tmp_path):
    # Control for the one above: the request never left, so it is not
    # "unknown" -- it is tried again.
    adapter = _Fake(["connect_error", "ok"])
    manager, store = _manager(tmp_path, adapter)
    asyncio.run(manager.send(_reply()))
    assert _states(store) == {"pending": 1}
    _due(store, 31)
    asyncio.run(manager._drain_outbox_once())
    assert adapter.delivered == ["Your report is ready."]


def test_a_partly_delivered_reply_is_not_sent_again(tmp_path):
    adapter = _Fake(["partial"])
    manager, store = _manager(tmp_path, adapter)
    asyncio.run(manager.send(_reply()))
    assert _states(store) == {"partial": 1}
    _due(store, 10_000)
    assert asyncio.run(manager._drain_outbox_once()) == 0
    assert adapter.calls == 1


def test_the_notice_is_in_their_language(tmp_path):
    adapter = _Fake(["read_timeout", "ok"])
    manager, _store = _manager(tmp_path, adapter)
    asyncio.run(manager.send(_reply()))
    asyncio.run(manager.send(_reply("تقريرك جاهز الآن.")))
    assert adapter.delivered[0].startswith("(ربما لم تصلك إحدى الرسائل السابقة كاملة.)")
    assert adapter.delivered[0].endswith("تقريرك جاهز الآن.")


def test_a_late_reply_says_it_is_late(tmp_path):
    adapter = _Fake(["refused", "ok"])
    manager, store = _manager(tmp_path, adapter)
    asyncio.run(manager.send(_reply()))
    _due(store, 120)
    asyncio.run(manager._drain_outbox_once())
    assert adapter.delivered[0].startswith("(Sent late: Kazma could not reach the chat app earlier.)")


def test_after_two_hours_a_reply_is_undeliverable_with_one_alert(tmp_path, monkeypatch):
    alerts = []
    from kazma_core.observability import ops_alerts

    monkeypatch.setattr(ops_alerts, "alert", lambda key, title, detail="", **kw: alerts.append((key, title, detail)))
    adapter = _Fake(["refused"] * 20)
    manager, store = _manager(tmp_path, adapter)
    asyncio.run(manager.send(_reply("secret plans for the weekend")))
    _due(store, GIVE_UP_AFTER_S + 1)
    asyncio.run(manager._drain_outbox_once())
    assert _states(store) == {"undeliverable": 1}
    assert len(alerts) == 1 and alerts[0][0] == "chat.reply_undeliverable.telegram"
    assert "secret plans" not in json.dumps(alerts)       # never the reply's text
    assert adapter.calls == 1                              # given up, not sent again


def test_the_waits_double_to_fifteen_minutes():
    waits = [chat_outbox._retry_wait(n) for n in range(1, 9)]
    assert waits == [30, 60, 120, 240, 480, 900, 900, 900]


def test_a_settled_row_keeps_no_text_and_is_purged_after_a_week(tmp_path):
    adapter = _Fake(["ok"])
    manager, store = _manager(tmp_path, adapter)
    asyncio.run(manager.send(_reply("words")))
    import sqlite3

    conn = sqlite3.connect(store.path)
    try:
        assert conn.execute("SELECT payload FROM outbox").fetchone()[0] is None
    finally:
        conn.close()
    import time

    assert store.prune(time.time() + 8 * 86400) == 1


def test_the_agents_sends_are_not_kept_here(tmp_path):
    # make_gateway_send_handler's sends: the caller reads the answer and
    # keeps its own retries (the scheduled jobs' outbox).
    adapter = _Fake(["refused"])
    manager, store = _manager(tmp_path, adapter)
    asyncio.run(manager.send(_reply(durable=False)))
    assert _states(store) == {}

    from kazma_gateway.agent_handler.graph import make_gateway_send_handler

    class _Store:
        async def get(self, _key):
            return None

    sent = []

    class _Manager:
        async def send(self, outbound):
            sent.append(outbound)
            return True

    asyncio.run(make_gateway_send_handler(_Manager(), _Store())("discord:9", "hello"))
    assert sent and sent[0].durable is False


def test_an_interaction_reply_is_not_kept(tmp_path):
    adapter = _Fake(["refused"])
    manager, store = _manager(tmp_path, adapter)
    asyncio.run(manager.send(OutboundMessage(target_id="telegram:42", text="x",
                                             context_metadata={"native_reply_id": "abc"})))
    assert _states(store) == {}


# -- the adapters' reports ---------------------------------------------------------------


class _Http:
    def __init__(self, answers) -> None:
        self.answers = list(answers)

    async def post(self, url, json=None, **kw):
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return httpx.Response(200, json=answer, request=httpx.Request("POST", "https://api.example" + url))


async def _rate():
    return None


@pytest.mark.parametrize("exc, uncertain", [
    (httpx.ReadTimeout("lost"), True),
    (httpx.WriteTimeout("lost"), True),
    (httpx.RemoteProtocolError("dropped"), True),
    (httpx.ConnectError("refused"), False),
    (httpx.ConnectTimeout("refused"), False),
])
def test_telegram_says_whether_a_failed_part_may_have_arrived(exc, uncertain):
    from kazma_gateway.adapters.telegram_send import send_chunks_with_retry

    async def run():
        with send_report.reporting() as report:
            ok = await send_chunks_with_retry(http=_Http([{"ok": True, "result": {}}, exc]), chat_id=1,
                                              chunks=["one", "two"], parse_mode=None, reply_markup=None,
                                              rate_acquire=_rate)
        return ok, report

    ok, report = asyncio.run(run())
    assert ok is False
    assert report.parts == 1
    assert report.uncertain is uncertain


def test_discord_and_slack_report_their_parts():
    from kazma_gateway.adapters.discord import DiscordAdapter
    from kazma_gateway.adapters.slack import SlackAdapter

    discord = DiscordAdapter.__new__(DiscordAdapter)
    BaseAdapter.__init__(discord)
    discord._http = _Http([httpx.ReadTimeout("lost")])

    class _Limiter:
        async def acquire(self):
            return None

    discord._rate_limiter = _Limiter()

    async def no_typing(*a, **k):
        return None

    discord._trigger_typing = no_typing

    async def run_discord():
        with send_report.reporting() as report:
            ok = await discord.send(OutboundMessage(target_id="discord:7", text="hi",
                                                    context_metadata={"channel_id": "7"}))
        return ok, report

    ok, report = asyncio.run(run_discord())
    assert ok is False and report.uncertain is True

    slack = SlackAdapter.__new__(SlackAdapter)
    BaseAdapter.__init__(slack)
    slack._http = _Http([{"ok": True, "ts": "1"}])
    slack._trigger_typing = no_typing
    slack._headers = lambda: {}

    async def run_slack():
        with send_report.reporting() as report:
            ok = await slack.send(OutboundMessage(target_id="slack:C1", text="hi",
                                                  context_metadata={"channel_id": "C1"}))
        return ok, report

    ok, report = asyncio.run(run_slack())
    assert ok is True and report.parts == 1


# -- a real process killed at each stage ------------------------------------------------------

_CHILD = textwrap.dedent("""
    import asyncio, os, sys
    from kazma_gateway import send_report
    from kazma_gateway.chat_outbox import ChatOutbox
    from kazma_gateway.gateway import BaseAdapter, GatewayManager, OutboundMessage

    stage = os.environ["STAGE"]
    log = os.environ["DELIVERED"]

    class Fake(BaseAdapter):
        name = "telegram"
        async def listen(self, queue, shutdown_event):
            return None
        async def send(self, outbound):
            if stage == "before_send":
                os._exit(9)                       # the row is 'sending', nothing left
            if stage == "refused":
                return False
            with open(log, "a", encoding="utf-8") as fh:
                fh.write(outbound.text + "\\n")
            send_report.part_delivered()
            if stage == "after_delivery":
                os._exit(9)                       # it arrived; nothing recorded it
            return True

    manager = GatewayManager()
    manager.add_adapter(Fake())
    if os.environ.get("OUTBOX") == "1":
        manager.set_outbox(ChatOutbox(os.environ["DB"]))
    asyncio.run(manager.send(OutboundMessage(target_id="telegram:42", text="the reply",
                                             context_metadata={"chat_id": 42})))
    os._exit(9)                                   # killed after the send returned
""")


def _run_child(tmp_path, stage, *, outbox=True):
    env = {**os.environ, "STAGE": stage, "DELIVERED": str(tmp_path / "delivered.txt"),
           "DB": str(tmp_path / "chat_outbox.db"), "OUTBOX": "1" if outbox else "0",
           "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}
    proc = subprocess.run([sys.executable, "-c", _CHILD], env=env, capture_output=True, text=True,
                          timeout=120, check=False)
    assert proc.returncode == 9, proc.stderr[-2000:]


def _recover_and_drain(tmp_path) -> tuple[list[str], dict[str, int]]:
    adapter = _Fake(["ok"] * 5)
    manager, store = _manager(tmp_path, adapter)
    store.recover()
    _due(store, 100)
    asyncio.run(manager._drain_outbox_once())
    log = tmp_path / "delivered.txt"
    before = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return before + adapter.delivered, store.counts()


@pytest.mark.parametrize("stage, deliveries, state", [
    ("before_send", 0, "unknown"),      # may have left: an honest "unknown", never resent
    ("after_delivery", 1, "unknown"),   # arrived once; never twice
    ("refused", 1, "sent"),             # not taken: the next start's loop delivers it
    ("sent", 1, "sent"),                # done: nothing more
])
def test_a_process_killed_at_each_stage_never_delivers_twice(tmp_path, stage, deliveries, state):
    _run_child(tmp_path, stage)
    delivered, counts = _recover_and_drain(tmp_path)
    assert len(delivered) == deliveries, delivered
    assert counts == {state: 1}


def test_without_the_outbox_a_killed_process_loses_the_refused_reply(tmp_path):
    # The negative control for the "refused" stage.
    _run_child(tmp_path, "refused", outbox=False)
    assert not (tmp_path / "delivered.txt").exists()
    assert not (tmp_path / "chat_outbox.db").exists()


async def test_shutdown_during_batch_preserves_unattempted_replies(tmp_path):
    started = asyncio.Event()

    class Slow(_Fake):
        async def listen(self, queue, shutdown_event):
            await shutdown_event.wait()

        async def send(self, outbound):
            self.delivered.append(outbound.text)
            started.set()
            await asyncio.Event().wait()

    slow = Slow()
    manager, box = _manager(tmp_path, slow)
    for text in ("one", "two", "three"):
        row = box.begin(_reply(text))
        assert box.finish(row, "not_sent") == "pending"
    _due(box, 40)
    await manager.start()
    await started.wait()
    await manager.stop()
    adapter = _Fake()
    restarted, recovered = _manager(tmp_path, adapter)
    assert recovered.recover() == 1
    assert recovered.counts() == {"unknown": 1, "pending": 2}
    assert await restarted._drain_outbox_once() == 2
    assert slow.delivered + adapter.delivered == ["one", "two", "three"]


@pytest.mark.parametrize("word", ["paragraph", "المحادثات"])
def test_platform_limits_and_word_boundaries(word):
    from kazma_gateway.adapters import discord_send, slack_send, telegram_send, whatsapp_format

    for split, limit in (
        (telegram_send.chunk_message, 4096),
        (whatsapp_format.split_for_whatsapp, 4096),
        (discord_send.chunk_message, 2000),
        (slack_send.chunk_message, 40_000),
    ):
        text = " ".join([word] * (limit // len(word) + 80))
        parts = split(text)
        assert len(parts) == 2
        assert all(0 < len(part) <= limit for part in parts)
        assert " ".join(parts).split() == text.split()
    for split, limit in ((discord_send.chunk_message, 2000), (slack_send.chunk_message, 40_000)):
        fenced = split("```\n" + "x" * (limit * 2) + "\n```")
        assert all(len(part) <= limit for part in fenced)
        assert sum(part.count("x") for part in fenced) == limit * 2


def test_reserved_reply_is_still_pending_after_a_crash(tmp_path):
    box = ChatOutbox(tmp_path / "reserved.db")
    row = box.begin(_reply("keep this"), now=10)
    assert box.finish(row, "not_sent", now=10) == "pending"
    assert box.claim_due(now=50)[0][0][0] == row
    restarted = ChatOutbox(box.path)
    assert restarted.recover(now=51) == 0
    assert not box.start_attempt(row)
    claimed, _ = restarted.claim_due(now=51)
    assert claimed[0][1].text == "keep this"
    assert restarted.start_attempt(row)
    assert not restarted.start_attempt(row)


async def test_locked_start_releases_the_whole_chat(tmp_path, monkeypatch):
    import sqlite3

    adapter = _Fake()
    manager, box = _manager(tmp_path, adapter)
    for text in ("one", "two", "three"):
        box.begin(_reply(text), pending=True)

    def locked(row):
        raise sqlite3.OperationalError("locked")

    with monkeypatch.context() as patch:
        patch.setattr(box, "start_attempt", locked)
        await manager._drain_outbox_once()
    assert box.counts() == {"pending": 3}
    await manager._drain_outbox_once()
    assert adapter.delivered == ["one", "two", "three"]


def test_expired_lease_releases_only_unstarted_sends(tmp_path):
    import time

    box = ChatOutbox(tmp_path / "lease.db")
    first, second = [box.begin(_reply(text), pending=True) for text in ("one", "two")]
    box.claim_due()
    assert box.start_attempt(first)
    assert not box.claim_due()[0]
    rows, _ = box.claim_due(now=time.time() + chat_outbox.LEASE_S + 1)
    assert [row for row, _, _ in rows] == [second]
    assert not box.start_attempt(first)


async def test_other_chats_pass_a_slow_chat_in_order(tmp_path):
    release = asyncio.Event()

    class Slow(_Fake):
        async def send(self, outbound):
            if outbound.text == "one":
                await asyncio.wait_for(release.wait(), 5)
            if outbound.text == "other":
                release.set()
            return await super().send(outbound)

    adapter = Slow()
    manager, box = _manager(tmp_path, adapter)
    for msg in (_reply("one"), _reply("two"), OutboundMessage("telegram:43", "other")):
        box.begin(msg, pending=True)
    await manager._drain_outbox_once()
    assert adapter.delivered == ["other", "one", "two"]


@pytest.mark.parametrize("lang", ["en", "ar"])
async def test_only_the_open_card_is_retried(tmp_path, lang):
    from kazma_core.safety import hitl_gates as gates
    from kazma_gateway.agent_handler.whole_command import send_card

    adapter = _Fake(["refused", "refused"])
    manager, box = _manager(tmp_path, adapter)
    gates.set_db_path_for_tests(str(tmp_path / "gates.db"))
    try:
        for gate in ("closed", "open"):
            gates.register_gate(gates.GateRow(gate, gate, "file_write"))
            payload = {"tool": "file_write", "args": {"path": gate}, "interrupt_id": gate, "card_lang": lang}
            await send_card(manager, "telegram", "telegram:42", payload, gate, {"chat_id": 42})
        gates.timeout_gate("closed")
        _due(box, 360)
        await manager._drain_outbox_once()
        assert box.counts() == {"sent": 1, "dropped": 1}
        assert len(adapter.delivered) == 1 and "open" in adapter.delivered[0]
        reason, payload = box._tx(lambda c: c.execute(
            "SELECT last_error, payload FROM outbox WHERE state = 'dropped'").fetchone())
        assert reason and payload is None
    finally:
        gates.set_db_path_for_tests(None)


@pytest.mark.parametrize("answer", ["The result is seven.", "النتيجة سبعة."])
async def test_only_the_recovered_answer_loses_its_warning(tmp_path, monkeypatch, answer):
    from uuid import uuid4

    from kazma_gateway.agent_handler.graph import create_graph_handler
    from kazma_gateway.agent_handler.store import _InMemoryStore

    from tests._no_models import keep_models_out
    from tests.test_gateway_terminal_answer import CompletedGraph, IncomingMessage

    keep_models_out(monkeypatch)
    # The first warning triggers a retry of its answer before the second answer is offered.
    adapter = _Fake(["refused", "ok", "read_timeout", "refused"])
    manager, box = _manager(tmp_path, adapter)
    for _ in range(2):
        msg = IncomingMessage("telegram", "telegram:42", answer,
                              context_metadata={"thread_id": uuid4().hex, "chat_id": 42, "user_id": "42"})
        await create_graph_handler(graph=CompletedGraph(answer), manager=manager, store=_InMemoryStore())(msg)
    _due(box, 31)
    await manager._drain_outbox_once()
    assert adapter.delivered[0] == answer
    assert len(adapter.delivered) == 2 and "/sessions" in adapter.delivered[1]
    assert box.counts() == {"unknown": 1, "sent": 2, "dropped": 1}


@pytest.mark.parametrize("first", ["refused", "ok"])
async def test_an_outcome_that_a_lock_kept_out_is_written_on_the_next_pass(tmp_path, monkeypatch, first):
    """A refused reply stayed "sending" and was never tried again."""
    import sqlite3
    from unittest.mock import Mock

    adapter = _Fake([first] if first != "ok" else [])
    manager, box = _manager(tmp_path, adapter)
    box.begin(_reply("one"), pending=True)
    finish = box.finish

    def locked(*args, **kwargs):
        with monkeypatch.context() as patch:
            patch.setattr(box, "_tx", Mock(side_effect=sqlite3.OperationalError("database is locked")))
            return finish(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(box, "finish", locked)
        await manager._drain_outbox_once()
    assert box.counts() == {"sending": 1}
    await manager._drain_outbox_once()
    assert adapter.delivered == ["one"] and box.counts() == {"sent": 1}
