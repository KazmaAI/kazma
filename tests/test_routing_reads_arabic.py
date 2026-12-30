"""Paired routing decisions with no live model, embedder or attachment store."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from kazma_core.dialect_detector import _rule_based_detect
from kazma_core.models.router import ModelRouter, ModelSpec, TaskProfile, classify_prompt
from kazma_core.routing_engine import NoCapableWorkersError, UnifiedRouter
from kazma_core.swarm.semantic_router import SemanticScores
from kazma_core.swarm.task import SwarmTask, WorkerCapabilities


def _worker(name, *topics, role=""):
    return {"name": name, "capabilities": WorkerCapabilities(expertise=list(topics), role=role)}


def _router(*matches):
    scores = {name: 0.8 - i * 0.01 for i, name in enumerate(matches)}
    result = SemanticScores(scores, scores, list(matches), "fake")
    router = UnifiedRouter(SimpleNamespace(semantic_scores=lambda prompt, profiles: result))
    router._dialect_router.tokenizer.detector._loaded = True
    return router


@pytest.mark.asyncio
async def test_keyword_fallback():
    router = _router()
    for topic, prompt in [
        ("برمجة", "علمني البرمجة"), ("programming", "Describe programming"),
        ("تأمين", "لو سمحت، ساعدني بالتأمين."), ("بستنة", "ممكن تعلمني البَسْتَنة؟"),
        ("شحن", "والشحن، شكثر ياخذ؟"), ("shipping", "Shipping, how long will it take?"),
        ("Café", "Book the CAFÉ"), ("data_analysis", "data-analysis"),
    ]:
        task = SwarmTask(prompt=prompt, workers=["auto"])
        workers = [_worker("expert", topic)]
        assert router._keyword_route(task, workers) == ["expert"], prompt
        assert await router.route(task, workers) == ["expert"]
        assert task.metadata["routing_diagnostics"]["strategy_used"] == "keyword"


@pytest.mark.asyncio
async def test_no_unrelated_workers():
    for topic, prompt in [("علم", "من هو المعلم البديل؟"), ("art", "I need a spare part.")]:
        task = SwarmTask(prompt=prompt, workers=["auto"])
        with pytest.raises(NoCapableWorkersError):
            await _router().route(task, [_worker("other", topic, role="Arabic")])
        diag = task.metadata["routing_diagnostics"]
        assert diag["candidates"] == []
        assert diag["scores"]["other"]["dialect_boost"] == 0


@pytest.mark.asyncio
async def test_dialect_breaks_only_relevant_ties():
    workers = [
        _worker("plain", "travel", "سفر", role="standard English editor"),
        _worker("both", "travel", "سفر", role="Arabic editor"),
        _worker("more", "سفر", "طيران", role="formal bookworm"),
        _worker("irrelevant", "MSA"),
    ]
    task = SwarmTask(prompt="أريد معلومات عن السفر والطيران", workers=["auto"])
    assert await _router().route(task, workers) == ["more", "both", "plain"]
    scores = task.metadata["routing_diagnostics"]["scores"]
    assert scores["both"]["dialect_boost"] > 0
    assert all(scores[name]["dialect_boost"] == 0 for name in ("plain", "more", "irrelevant"))
    task = SwarmTask(prompt="Travel tips, please", workers=["auto"])
    assert await _router().route(task, workers) == ["plain", "both"]
    assert not any(s["dialect_boost"] for s in task.metadata["routing_diagnostics"]["scores"].values())


@pytest.mark.asyncio
async def test_explicit_gulf_capability():
    workers = [
        _worker("coast", "طيران", role="Gulf tourism"),
        _worker("english", "طيران", role="bookworm"),
        _worker("arabic", "طيران", role="مترجم عربي"),
        _worker("gulf", "طيران", "اللهجة الكويتية"),
    ]
    task = SwarmTask(prompt="چم سعر الطيران؟", workers=["auto"])
    assert await _router().route(task, workers) == ["gulf", "arabic", "coast", "english"]
    scores = task.metadata["routing_diagnostics"]["scores"]
    assert scores["coast"]["dialect_boost"] == scores["english"]["dialect_boost"] == 0


@pytest.mark.asyncio
async def test_semantic_order():
    task = SwarmTask(prompt="شنو أحسن طيران؟", workers=["auto"])
    workers = [_worker("first", "flights"), _worker("second", "لهجة كويتية"), _worker("other", "Gulf Arabic")]
    assert await _router("first", "second").route(task, workers) == ["first", "second"]
    diag = task.metadata["routing_diagnostics"]
    assert diag["candidates"] == diag["semantic"]["matches"]
    assert diag["scores"]["first"]["final_score"] > diag["scores"]["second"]["final_score"]


def test_dialect_words():
    for prompt in ("اشرح مفهوم العمل", "كيف أرتب موعدي مع العميل؟", "المطبعَة قرب المنزل.", "Please reserve a room."):
        assert _rule_based_detect(prompt).dialect == "msa", prompt
    for prompt in ("چم سعره؟", "وچم باقي على الرحلة؟", "شِنُو نطلب حق العشا؟", "وشلونك اليوم؟"):
        assert _rule_based_detect(prompt).dialect == "kw", prompt
    assert _rule_based_detect("شو عم تعمل؟").dialect == "lb"


@pytest.mark.parametrize(("profile", "english", "arabic"), [
    ("vision", "Read the text in the picture", "اقرأ النص من الصورة"),
    ("vision", "Look at the screenshot, please.", "انظر إلى لقطة الشاشة، رجاء."),
    ("reasoning", "Compare the markets", "قارن بين السوقين"),
    ("reasoning", "Analyze the weekly expenses.", "حَلِّل المصاريف الأسبوعية."),
    ("fast", "Hello there!", "مرحبا"),
    ("coding", "Fix the test that fails", "صلّح الاختبار اللي يفشل"),
    ("coding", "Fix the failing test", "أصلح الاختبار الفاشل"),
    ("coding", "Write a unit test for this function", "اكتب اختبار وحدة لهذه الدالة"),
    ("coding", "Please fix this SQL query.", "لو سمحت أصلح استعلام SQL هذا."),
    ("general", "Is this a fixed price or not?", "هالسعر ثابت ولا يتغير؟"),
    ("general", "When is the test for my class?", "متى اختبار الصف عندنا؟"),
    ("general", "Write an email to my client", "اكتب رسالة إلى عميلي"),
    ("general", "When was my driving test?", "متى كان اختبار القيادة؟"),
    ("general", "When did we fix the car?", "متى أصلحنا السيارة يا سالم؟"),
    ("general", "What is the postal code for this street?", "ما الرمز البريدي للحي؟"),
    ("general", "I am failing my math test", "أنا أرسب في اختبار الحساب"),
    ("general", "Did I pass the eye test?", "هل نجحت في اختبار النظر؟"),
    # What only code looks like, two software words, or one in an Arabic sentence.
    ("coding", "What does this error mean? KeyError: 'x'", "شنو معنى هذا الخطأ: KeyError: 'x'"),
    ("coding", "Please implement dark mode", "أصلح الخطأ في ملف login.py"),
    ("coding", "There's an error in my code", "ليش الكود ما يشتغل"),
    ("coding", "Look at this code, what is wrong?", "شوف هالكود، شنو الغلط فيه؟"),
    ("coding", "My variable is null inside the callback", "عندي bug بالصفحة"),
    ("general", "The washing machine shows error code E21", "كود الخصم ما اشتغل، شنو أسوي؟"),
    ("general", "In general, are the buses on time?", "بصورة عامة، هل الباصات تلتزم بالوقت؟"),
    ("general", "Is the weather variable today?", "هل الجو متغير هذا اليوم؟"),
    ("vision", "How much is due in the picture of the bill?", "كم المبلغ المكتوب بصورة الفاتورة؟"),
])
def test_task_kind(profile, english, arabic):
    for prompt in (english, arabic):
        assert classify_prompt(prompt) == profile, prompt


def test_model_precedence_and_attachments(monkeypatch):
    from kazma_core import model_registry
    from kazma_core.agent.turn_input import extract_latest_user_text
    from kazma_core.models.selection import find_best_model_for_task, resolve_supervisor_route
    from kazma_core.runtime.live_llm import turn_registry_client
    from kazma_core.runtime.turn_model import pin_turn_model, reset_turn_model
    from kazma_gateway.agent_handler import attachments

    prompt = "اقرأ النص من الصورة"
    router = ModelRouter([ModelSpec("fake", "hint", [TaskProfile.VISION])])
    reg = SimpleNamespace(
        _env_locked=lambda: False, _config_store={"models.defaults.vision": "saved"},
        find_provider_for_model=lambda model: "fake", get_client_by_provider=lambda provider, model: model,
        get_client=lambda model: model,
    )
    monkeypatch.setattr(model_registry, "get_model_registry", lambda: reg)
    assert find_best_model_for_task(reg, prompt=prompt) == ("fake", "saved")
    reg._env_locked = lambda: True
    reg.get_active_profile = lambda: {"provider": "fake", "model": "locked"}
    assert resolve_supervisor_route(prompt, router, registry=reg)[0] == "locked"
    reg._env_locked = lambda: False
    model, client, kind = resolve_supervisor_route(prompt, router, registry=reg)
    assert (model, client, kind) == ("saved", "saved", "vision")
    token = pin_turn_model("chosen")
    try:
        assert turn_registry_client(model=model)[0] == "chosen"
    finally:
        reset_turn_model(token)
    image = SimpleNamespace(kind="image", mime="image/png", data=b"fake", filename="menu.png")
    monkeypatch.setattr(attachments, "_persist_attachment", lambda att: att.filename)
    monkeypatch.setattr(attachments, "_try_parse_attachment", lambda *args, **kwargs: "")
    stub = attachments.build_user_content(prompt, [image], vision_capable=False)
    assert isinstance(stub, str) and "[Attached: menu.png" in stub and "image_url" not in stub
    parts = attachments.build_user_content("قارن بين السوقين", [image], vision_capable=True)
    assert parts[1]["type"] == "image_url"
    caption = extract_latest_user_text([{"role": "user", "content": parts}], image_marker=False)
    assert caption == "قارن بين السوقين"
    assert classify_prompt(caption) == TaskProfile.REASONING
