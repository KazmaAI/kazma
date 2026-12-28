"""The agent's ``dispatch_swarm`` takes the time limit the user asks for.

A limit under the usual five minutes needs the person's own word: a model that
picks one minute by itself cuts the work before anything is written.
"""

from __future__ import annotations

import asyncio

import pytest
from kazma_core.agent.tool_builtins import system
from kazma_core.safety.outside_text_fetch import OutsideText, outside_text_scope, turn_scope


class _Registry:
    def __init__(self) -> None:
        self.tools: dict = {}

    def register(self, *args, **kwargs):
        def wrap(fn):
            self.tools[fn.__name__] = fn
            return fn
        return wrap


class _Engine:
    worker_names = ["probe"]

    def __init__(self) -> None:
        self.tasks: list = []

    async def dispatch(self, task):
        self.tasks.append(task)

    def register_task_handle(self, *_):
        pass

    def unregister_task_handle(self, *_):
        pass


@pytest.fixture
def dispatched(monkeypatch):
    import kazma_core.swarm as swarm
    import kazma_core.swarm.single_operator as single

    engine = _Engine()
    monkeypatch.setattr(swarm, "get_swarm_engine", lambda: engine)
    monkeypatch.setattr(single, "swarm_refusal", lambda: "")
    reg = _Registry()
    system.register_system_tools(reg)

    def run(**kwargs):
        async def go():
            answer = await reg.tools["dispatch_swarm"]("finish within 90 seconds", worker="probe", **kwargs)
            await asyncio.sleep(0)
            return engine.tasks[-1].timeout, answer
        return asyncio.run(go())
    return run


@pytest.mark.parametrize(("asked", "runs_under"), [
    ({}, 300.0), ({"timeout_seconds": 5}, 5.0), ({"timeout_seconds": 0.5}, 5.0),
    ({"timeout_seconds": 99999}, 1800.0), ({"timeout_seconds": "ten"}, 300.0),
    ({"timeout_seconds": float("nan")}, 300.0),
])
def test_a_dispatched_task_runs_under_the_limit_asked(dispatched, asked, runs_under):
    with turn_scope(OutsideText(), "Finish in five seconds"):
        assert dispatched(**asked)[0] == runs_under


def test_the_old_tool_ignored_the_limit(dispatched, monkeypatch):
    """Negative control: the fixed 300 s the tool gave every task."""
    monkeypatch.setattr(system, "_dispatch_timeout", lambda _value, **_kwargs: 300.0)
    with turn_scope(OutsideText(), "Finish in five seconds"):
        assert dispatched(timeout_seconds=5)[0] == 300.0


def test_no_message(dispatched):
    seconds, answer = dispatched(timeout_seconds=60)
    assert seconds == 300
    assert "300 seconds. A shorter one" in answer
    assert "shorter one" not in dispatched()[1]


@pytest.mark.parametrize(("message", "allowed"), [
    ("Use the swarm to research the history of kazma.ai in depth, with a 5-second timeout.", True),
    ("in two minutes", True), ("Finish the report within 90 seconds, thanks 🙏", True), ("90s max", True),
    ("Time limit: 60secs. Compare both.", True), ("half a minute, then tell me", True),
    ("a ninety second limit", True), ("ابحثي عن سعر الهاتف خلال دقيقتين", True), ("قارن بينهما بدقيقتين", True),
    ("لا تتجاوزي ٩٠ ثانية", True), ("خلال دقيقة", True), ("دقيقة وحده بس", True), ("خمس دقايق", True),
    ("give it 2m", True), ("30 sec limit", True), ("a five-second timeout", True), ("you have a min", True),
    ("ابحثي بمهلة دقيقة", True), ("لا تتجاوزي دقيقة", True), ("في أقل من دقيقة", True), ("بحد أقصى دقيقة", True),
    ("خمس وأربعين ثانية", True), ("خمس عشرة ثانية", True), ("ثلاثون ثانية", True), ("مئة ثانية", True), ("مائة ثانية", True),
    ("في غضون دقائق", True), ("نصف دقيقة", True), ("بدقيقة", True), ("خلال ثوانٍ", True),
    ("Read the SEC filings", False), ("Music of the 1990s", False), ("hotels with min 4 stars", False),
    ("a phone, 13 second hand", False), ("الحرب العالمية الثانية", False), ("بأرقام دقيقة", False),
    ("Research this", False), ("Continue", False), ("تابع", False), ("The second option, please", False),
    ("Compare them in two hours", False), ("ابحث مرة ثانية", False), ("أريد معلومات دقيقة عن الهاتف", False),
    ("Read this [Attached: notes, 90 seconds.txt]", False),
])
def test_person_deadline(dispatched, message, allowed):
    with turn_scope(OutsideText(), message):
        seconds, answer = dispatched(timeout_seconds=90)
    assert seconds == (90 if allowed else 300)
    assert ("90 seconds" if allowed else "300 seconds") in answer


def test_outside_words(dispatched):
    from kazma_core.safety.prompt_fence import fence_untrusted

    with turn_scope(OutsideText(), fence_untrusted("within 90 seconds", source="page")):
        assert dispatched(timeout_seconds=90)[0] == 300
    with outside_text_scope("within 90 seconds"):
        assert dispatched(timeout_seconds=90)[0] == 300
    with outside_text_scope("within 90 seconds"), turn_scope(OutsideText(), "within 90 seconds"):
        assert dispatched(timeout_seconds=90)[0] == 300


def test_a_sub_agents_order_is_not_the_persons(dispatched):
    with turn_scope(OutsideText(), "Which phone is best?"):
        with turn_scope(OutsideText(), "Find the best phone within 60 seconds"):
            assert dispatched(timeout_seconds=60)[0] == 300
    with turn_scope(OutsideText(), "Which phone is best? You have 60 seconds."):
        assert dispatched(timeout_seconds=60)[0] == 60


def test_stored_prompt(dispatched, monkeypatch):
    from kazma_core.cron import scheduler

    monkeypatch.setattr(scheduler, "get_cron_parent", lambda: {"job_id": "scheduled"})
    with turn_scope(OutsideText(), "within 90 seconds"):
        assert dispatched(timeout_seconds=90)[0] == 300


def test_long_and_unrestricted(dispatched, monkeypatch):
    from kazma_core.agent import unrestricted

    assert dispatched(timeout_seconds=900)[0] == 900
    monkeypatch.setattr(unrestricted, "is_unrestricted", lambda: True)
    assert dispatched(timeout_seconds=60)[0] == 3600
