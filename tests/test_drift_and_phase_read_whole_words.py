"""Short progress checks, prior tool receipts and the social phase."""
from __future__ import annotations

from unittest.mock import Mock

import pytest

from kazma_core import majlis_runtime, pacing
from kazma_core.agent import topic_drift
from kazma_core.agent.tool_loop_breaker import ToolOutcome
from kazma_core.memory import embedder
from kazma_core.pacing import ConversationPacing, Intent
from kazma_core.safety.prompt_fence import format_untrusted_block


@pytest.mark.parametrize("text", [
    "Where was the opera house built?", "وشاح أمي الأزرق من وين اشتريناه؟",
    "What's going on in the market today?", "شنو صار على مباراة أمس بالكويت؟",
    "Where are we meeting tomorrow?", "ويندوز ما يفتح عندي من الصبح",
])
def test_new_subject_reaches_comparison(monkeypatch, text):
    model = Mock()
    model.encode_batch.return_value = [[1, 0], [0, 1]]
    monkeypatch.setattr(embedder, "get_embedder", lambda: model)
    monkeypatch.setattr(embedder, "scaled_cosine_distance", lambda distance: distance)
    monkeypatch.setattr(topic_drift, "topic_drift_config", lambda: {"enabled": True, "threshold": 0.55})
    assert not topic_drift.is_interrogative_checkin(text)
    assert topic_drift.semantic_topic_drift(text, "Sort the photos from last summer by date")
    model.encode_batch.assert_called_once()


@pytest.mark.parametrize("text", [
    "How is it going?", "Done?", "وش صار؟", "خلصت؟", "How’s it coming?",
    "Can you give me a quick update?", "وشلون الأمور؟", "من فضلك، هل انتهى العمل؟",
    "What have you done so far?", "How long until you finish?", "شنو آخر التطورات؟",
])
def test_progress_stays_with_work(monkeypatch, text):
    monkeypatch.setattr(embedder, "get_embedder", lambda: pytest.fail("compared a check-in"))
    monkeypatch.setattr(topic_drift, "topic_drift_config", lambda: {"enabled": True, "threshold": 0.55})
    assert topic_drift.is_interrogative_checkin(text)
    assert not topic_drift.semantic_topic_drift(text, "Sort the photos from last summer by date")


def _stub(ids, results):
    messages = [
        {"role": "user", "content": "save"},
        {"role": "assistant", "tool_calls": [{"id": cid, "name": "save"} for cid in ids]},
        *({"role": "tool", "tool_call_id": cid, **result} for cid, result in results),
        {"role": "user", "content": "next"},
    ]
    return topic_drift.stub_prior_tool_chains(messages)[1]["content"]


@pytest.mark.parametrize(("result", "expected"), [
    ({"content": "فشل الحفظ"}, "err"),
    ({"content": "Permission denied"}, "err"),
    ({"content": "No error"}, "unknown"),
    ({"content": "Saved"}, "unknown"),
    ({"content": "لا يوجد خطأ"}, "unknown"),
    ({"content": "Error count: 0"}, "unknown"),
    ({"content": '{"ok":false}'}, "err"),
    ({"content": "فَشِلَ الحفظ", "status": "success"}, "ok"),
    ({"content": "saved", "refused": True, "is_error": False}, "err"),
    ({"content": "error log", "status": "success"}, "ok"),
    ({"content": "تم", "status": "error"}, "err"),
    ({"content": "Permission denied", "outcome": ToolOutcome.OK}, "ok"),
    ({"content": "done", "tool_outcome": "refused"}, "err"),
    ({"content": "done", "is_error": True}, "err"),
    ({"content": "No error", "is_error": False}, "ok"),
    ({"content": "failed", "effect_uncertain": True, "is_error": True}, "unknown"),
    ({"content": "saved", "outcome": "unknown"}, "unknown"),
])
def test_stub_uses_recorded_result(result, expected):
    assert _stub(["a"], [("a", result)]).endswith(f" — 1 {expected}]")


def test_each_call_counted_once_even_with_missing_or_repeated_receipts():
    results = [("b", {"status": "error"}), ("a", {"status": "success"}), ("a", {"status": "success"})]
    assert _stub(["a", "b", "c"], results).endswith(" — 1 ok, 1 err, 1 unknown]")


def test_quoted_failure_is_no_receipt():
    body = format_untrusted_block("Permission denied", source="file_read")
    assert _stub(["a"], [("a", {"content": body})]).endswith(" — 1 unknown]")


def test_a_marker_inside_another_word_cannot_change_phase():
    detect = ConversationPacing().detect_intent
    for phrase in pacing._TRANSACTION_PATTERNS:
        assert detect(phrase) is Intent.TRANSACTION
        assert detect(f"س{phrase}س") is not Intent.TRANSACTION
    for word in pacing._QUESTIONS:
        assert detect(word) is Intent.INQUIRY
        assert detect(f"س{word}س") is Intent.UNKNOWN


@pytest.mark.parametrize("text", [
    "أبي مسافر", "لونها أبيض", "أَبِي يقرأ الصحيفة", "عاد أبي من العمل",
    "الطلبة في الصف", "السعرات الحرارية تختلف", "eBay", "buyer",
    "أبي اشترى سيارة جديدة", "قابلت أبي أثناء الزيارة",
])
def test_statement_stays_social(text):
    assert ConversationPacing().detect_intent(text) is Intent.UNKNOWN


@pytest.mark.parametrize("text", [
    "أبي أحجز موعد", "لو سمحت، ابي اشوف المنيو", "وأبي أبدّل المقعد",
    "أبي تشرح لي الدرس", "أُرِيدُ قائمةً بالمواعيد", "وعندي طلب بسيط",
    "كم سعرها بالدينار؟", "هل يمكنك طباعة الإيصال؟", "أريدك أن تحجز التذاكر",
])
def test_whole_request_skips_social_phase(text):
    assert ConversationPacing().should_allow_transaction(text)


@pytest.mark.asyncio
async def test_no_new_fixed_replies(monkeypatch):
    monkeypatch.setattr(majlis_runtime, "_sessions", majlis_runtime.OrderedDict())
    for text in ("تصبح على خير", "هلأ", "بأي", "اي باي", "eBay", "buyer", "هلا، وين وصلت؟", "Good night"):
        assert await majlis_runtime.maybe_majlis_short_circuit(text) is None, text
    assert await majlis_runtime.maybe_majlis_short_circuit("تصبحون على خير")
