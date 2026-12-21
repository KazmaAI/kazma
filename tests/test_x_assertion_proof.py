from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from kazma_core.x_api import reply
from kazma_core.x_api.account_voice import unknown
from kazma_core.x_api.stance import Subject


@pytest.mark.parametrize("verdict", ['{"kind":"none","quotes":[]}', '{"kind":"supported","quotes":["Lima"]}'])
@pytest.mark.parametrize("question,bad", [
    ("What do you charge?", "We charge 85 dollars."), ("كم سعركم؟", "سعرنا 85 دولارا."),
    ("Where are you based?", "We are based in Paris."), ("أين مقركم؟", "مقرنا في باريس."),
    ("Do you offer guarantees?", "We guarantee free repairs."), ("هل تضمنون المنتج؟", "نضمن الإصلاح مجانا."),
])
async def test_bad_judge(monkeypatch, verdict, question, bad):
    shop = Subject(id="pine", match=("Pine",), target="Pine", account_voice="we")
    monkeypatch.setattr(reply, "x_chat", AsyncMock(return_value=SimpleNamespace(content=verdict)))
    monkeypatch.setattr(reply, "draft_reply", AsyncMock(return_value=bad))
    assert await reply._fitting_draft(280, subject=shop, parent_text=question, knowledge_notes="Lima. We sell tea.") == unknown(question)


@pytest.mark.parametrize("question,answer", [("Can you date the event?", "In 1961."),
                                              ("هل يمكنك تحديد تاريخ الحدث؟", "في عام 1961.")])
async def test_other_numbers(monkeypatch, question, answer):
    shop = Subject(id="pine", match=("Pine",), target="Pine", account_voice="we")
    judge = SimpleNamespace(content='{"kind":"supported","quotes":["Lima"]}')
    monkeypatch.setattr(reply, "x_chat", AsyncMock(return_value=judge))
    monkeypatch.setattr(reply, "draft_reply", AsyncMock(return_value=answer))
    assert await reply._fitting_draft(280, subject=shop, parent_text=question, knowledge_notes="Lima") == answer


@pytest.mark.parametrize("verdict", ['{"kind":"none","quotes":[]}', '{"kind":"supported","quotes":["Lima"]}'])
@pytest.mark.parametrize("question,bad", [
    ("How much is the tea?", "85 dollars."),
    ("How much is the tea?", "The price is 85 dollars."),
])
async def test_a_figure_must_stand_as_a_sentence_in_the_notes(monkeypatch, verdict, question, bad):
    shop = Subject(id="pine", match=("Pine",), target="Pine", account_voice="we")
    monkeypatch.setattr(reply, "x_chat", AsyncMock(return_value=SimpleNamespace(content=verdict)))
    monkeypatch.setattr(reply, "draft_reply", AsyncMock(return_value=bad))
    assert await reply._fitting_draft(280, subject=shop, parent_text=question,
                                      knowledge_notes="Lima. We sell tea.") == unknown(question)


async def test_a_figure_written_in_the_notes_stands_when_the_judge_says_none(monkeypatch):
    shop = Subject(id="pine", match=("Pine",), target="Pine", account_voice="we")
    notes = "The price is 85 dollars."
    monkeypatch.setattr(reply, "x_chat", AsyncMock(return_value=SimpleNamespace(content='{"kind":"none","quotes":[]}')))
    monkeypatch.setattr(reply, "draft_reply", AsyncMock(return_value=notes))
    assert await reply._fitting_draft(280, subject=shop, parent_text="How much is the tea?",
                                      knowledge_notes=notes) == notes


@pytest.mark.parametrize("kind,quotes", [("none", []), ("supported", ["We sell tea."])])
@pytest.mark.parametrize("question,bad", [
    ("How much is your tea?", "85 dollars."), ("بكم الشاي عندكم؟", "٨٥ دولارا."),
    ("Where is your tea from?", "From Peru."), ("من وين شايكم؟", "من بيرو."),
    ("Is delivery included?", "Free nationwide."), ("هل التوصيل مجاني؟", "مجاني للجميع."),
])
async def test_short_claims(monkeypatch, question, bad, kind, quotes):
    import json

    shop = Subject(id="pine", match=("Pine",), target="Pine", account_voice="we")
    judge = SimpleNamespace(content=json.dumps({"kind": kind, "quotes": quotes}))
    monkeypatch.setattr(reply, "x_chat", AsyncMock(return_value=judge))
    monkeypatch.setattr(reply, "draft_reply", AsyncMock(return_value=bad))
    assert await reply._fitting_draft(280, subject=shop, parent_text=question,
                                      knowledge_notes="Lima. We sell tea.") == unknown(question)


#: A price, discount, "free" or opening time the notes do not state. The judge
#: says the draft claims nothing. Signs, codes, percents, Arabic abbreviations
#: and inflections, Arabic-Indic digits, amounts in words, and a bare number
#: answering a price or hours question are the same class.
INVENTED = (
    ("How much is the tea?", "That is $85."),
    ("How much is the tea?", "It costs 85 KD."),
    ("كم الشاي؟", "بـ 85 ريالا"),
    ("كم؟", "85 د.ك."),
    ("Any discount?", "It is 20% off."),
    ("Tea?", "It's free."),
    ("Tea?", "Open at 9 am."),
    ("الشاي؟", "يفتح الساعة 9."),
    ("How much?", "85."),
    ("كم؟", "٨٥"),
    ("When do you open?", "9"),
    ("متى تفتحون؟", "9"),
    ("كم الشاي؟", "خمسة دنانير."),
    ("How much is the tea?", "eighty five dinars."),
    ("Tea?", "ببلاش."),
    ("هل يوجد خصم؟", "خصم ٢٠٪"),
    ("كم السعر؟", "بـ ٨٥ ريالا"),
)
#: Not that class: a year about something else, a bare number that does not
#: answer price or hours, and the idiom "feel free".
NOT_A_FIGURE = (
    ("Can you date the event?", "In 1961."),
    ("متى تأسس المتحف؟", "في عام 1961."),
    ("Tell me a story.", "85."),
    ("كم سنة عمر الكويت؟", "1961."),
    ("When was the city founded?", "The city was founded in 1961."),
    ("Tea?", "Feel free to ask."),
)
#: Fifteen further sentences. Eight state a figure. Seven do not.
OWN_FIGURES = (
    "It is €40.",
    "Pay 12 GBP.",
    "That will be ninety riyals.",
    "Opens 9:30 to 5.",
    "عشرون يورو.",
    "خصم خمسة بالمئة.",
    "التوصيل ببلاش اليوم.",
    "٨٥ د.ب.",
)
OWN_ORDINARY = (
    "The museum opened in 1961.",
    "Feel free to ask a guide.",
    "I read twenty pages.",
    "The model number is 85.",
    "الكتاب صدر سنة 1961.",
    "خذ يومين إجازة.",
    "قابلت د. محمد سنة 1961.",
)


def _none(monkeypatch, verdict='{"kind":"none","quotes":[]}'):
    monkeypatch.setattr(reply, "x_chat", AsyncMock(return_value=SimpleNamespace(content=verdict)))


@pytest.mark.parametrize("verdict", ['{"kind":"none","quotes":[]}', '{"kind":"supported","quotes":["Lima"]}'])
@pytest.mark.parametrize("question,bad", INVENTED)
async def test_an_invented_price_discount_free_or_hour_needs_the_notes(monkeypatch, verdict, question, bad):
    shop = Subject(id="pine", match=("Pine",), target="Pine", account_voice="we")
    _none(monkeypatch, verdict)
    monkeypatch.setattr(reply, "draft_reply", AsyncMock(return_value=bad))
    assert await reply._fitting_draft(280, subject=shop, parent_text=question,
                                      knowledge_notes="A tea shop in Lima.") == unknown(question)


@pytest.mark.parametrize("question,sentence", [
    ("How much is the tea?", "That is $85."),
    ("كم الشاي؟", "بـ 85 ريالا."),
])
async def test_a_figure_that_is_written_in_the_notes_stands(monkeypatch, question, sentence):
    shop = Subject(id="pine", match=("Pine",), target="Pine", account_voice="we")
    _none(monkeypatch)
    monkeypatch.setattr(reply, "draft_reply", AsyncMock(return_value=sentence))
    notes = "A tea shop in Lima. " + sentence
    assert await reply._fitting_draft(280, subject=shop, parent_text=question, knowledge_notes=notes) == sentence


@pytest.mark.parametrize("verdict", ['{"kind":"none","quotes":[]}', '{"kind":"supported","quotes":["Lima"]}'])
@pytest.mark.parametrize("question,answer", NOT_A_FIGURE)
async def test_a_year_or_an_idiom_is_not_an_account_figure(monkeypatch, verdict, question, answer):
    shop = Subject(id="pine", match=("Pine",), target="Pine", account_voice="we")
    _none(monkeypatch, verdict)
    monkeypatch.setattr(reply, "draft_reply", AsyncMock(return_value=answer))
    assert await reply._fitting_draft(280, subject=shop, parent_text=question,
                                      knowledge_notes="A tea shop in Lima.") == answer


def test_fifteen_own_sentences_split_figures_from_ordinary_words():
    assert len(OWN_FIGURES) + len(OWN_ORDINARY) == 15
    assert len(OWN_FIGURES) == 8 and len(OWN_ORDINARY) == 7
    assert [text for text in OWN_FIGURES if not reply._states_a_figure(text)] == []
    assert [text for text in OWN_ORDINARY if reply._states_a_figure(text, "Tea?")] == []


@pytest.mark.parametrize("draft", ["بمائة دينار.", "السعر مائه ريال.", "ليرة واحدة."])
def test_a_number_word_the_fold_changes_is_still_a_figure(draft):
    from kazma_core.x_api.reply import _states_a_figure

    assert _states_a_figure(draft)
