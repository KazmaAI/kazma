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
    # A number nobody gave, whatever it counts (the C9 review).
    ("Tell me a story.", "85."),
    ("Tell me about the green tea.", "It is 500 yen a box."),
    ("Tell me about the green tea.", "Green tea, 85 francs."),
    ("Tell me about the green tea.", "It is on the house."),
    ("حدثني عن الشاي", "الشاي بـ ٨٥ روبية."),
    ("حدثني عن الشاي", "الشاي بخمسمية ين."),
    ("متى يفتح المحل؟", "يفتح الساعة سبعة."),
    ("متى يفتح المحل؟", "يفتح من ٩ إلى ٥."),
    ("متى يفتح المحل؟", "الساعة عشرة صباحا."),
    ("ما ساعات عمل المحل؟", "من التاسعة صباحا حتى الخامسة."),
    ("Is it 50 dollars?", "Yes, 50 dollars."),
    # No number word at all (the C10 review): the question decides.
    ("How much is a kilo?", "نص ريال."), ("How much is a kilo?", "ريال ونص."),
    ("بكم الكيلو؟", "ربع دينار."), ("بكم الكيلو؟", "دينارين."),
    ("How much is a kilo?", "It is half a dinar."), ("How much is a kilo?", "A few dinars."),
    ("How much?", "It costs nothing."), ("How much?", "It is on us."), ("بكم؟", "هدية."),
    ("When do you open?", "At noon."), ("متى تفتحون؟", "بعد الظهر."),
    ("Tell me about the tea.", "It is one dinar."), ("Tell me about the tea.", "No charge."),
    ("حدثني عن الشاي", "الشاي بنص ريال."), ("حدثني عن الشاي", "الشاي بدون فلوس."),
    ("هل سعره خمسون دينارا؟", "نعم، خمسون دينارا."),
)
#: Not that class: a year about something else, a number the asker told us, an
#: ordinary word such as "based" or "cost", and the idiom "feel free".
NOT_A_FIGURE = (
    ("Can you date the event?", "In 1961."),
    ("متى تأسس المتحف؟", "في عام 1961."),
    ("كم سنة عمر الكويت؟", "1961."),
    ("When was the city founded?", "The city was founded in 1961."),
    ("Tea?", "Feel free to ask."),
    ("Which is best?", "Based on taste, the floral one."),
    ("Is life dear there?", "The cost of living varies."),
    ("هل الحياة غالية؟", "تختلف تكلفة المعيشة."),
    ("I read 20 books this year!", "20 books is a lot."),
    ("Tell me a story.", "1961 was a good year."), ("احك لي قصة", "١٩٦١ كان عاما جيدا."),
    ("قرأت ٢٠ كتابا هذا العام!", "عشرون كتابا رقم كبير."),
)
#: Seventeen further sentences. Ten state a figure. Seven do not.
OWN_FIGURES = (
    "It is €40.",
    "Pay 12 GBP.",
    "That will be ninety riyals.",
    "Opens 9:30 to 5.",
    "عشرون يورو.",
    "خصم خمسة بالمئة.",
    "التوصيل ببلاش اليوم.",
    "٨٥ د.ب.",
    "I read twenty pages.",
    "The model number is 85.",
)
OWN_ORDINARY = (
    "The museum opened in 1961.",
    "Feel free to ask a guide.",
    "One of the blends is floral.",
    "Ask @user99 about it.",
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


def test_own_sentences_split_figures_from_ordinary_words():
    assert len(OWN_FIGURES) + len(OWN_ORDINARY) == 17
    assert len(OWN_FIGURES) == 10 and len(OWN_ORDINARY) == 7
    assert [text for text in OWN_FIGURES if not reply._states_a_figure(text)] == []
    assert [text for text in OWN_ORDINARY if reply._states_a_figure(text, "Tea?")] == []


@pytest.mark.parametrize("draft", ["بمائة دينار.", "السعر مائه ريال.", "ليرة واحدة."])
def test_a_number_word_the_fold_changes_is_still_a_figure(draft):
    from kazma_core.x_api.reply import _states_a_figure

    assert _states_a_figure(draft, "كم؟")


@pytest.mark.parametrize("question,notes,quote,said", [
    ("How much is the tea?", "The price is 85 dollars.", "The price is 85 dollars.", "The tea is 85 dollars."),
    ("كم الشاي؟", "السعر 85 دولارا.", "السعر 85 دولارا.", "الشاي بخمسة وثمانين دولارا."),
    ("When do you open?", "Lima. We open at 9 am.", "We open at 9 am.", "We open at nine."),
    ("كم الخصم؟", "الخصم 5%.", "الخصم 5%.", "الخصم خمسة بالمية."),
])
async def test_a_true_price_may_be_said_in_other_words(monkeypatch, question, notes, quote, said):
    import json

    shop = Subject(id="pine", match=("Pine",), target="Pine", account_voice="we")
    _none(monkeypatch, json.dumps({"kind": "supported", "quotes": [quote]}))
    monkeypatch.setattr(reply, "draft_reply", AsyncMock(return_value=said))
    assert await reply._fitting_draft(280, subject=shop, parent_text=question, knowledge_notes=notes) == said


@pytest.mark.parametrize("text,values", [
    ("٨٥", {"85"}), ("eighty-five", {"85"}), ("خمسة وثمانين", {"85"}), ("1,500", {"1500"}), ("١٬٥٠٠", {"1500"}),
    ("one hundred and fifty", {"150"}), ("مية وعشرين", {"120"}), ("ثلاثة آلاف", {"3000"}), ("خمسمية", {"500"}),
    ("$85.50", {"85.5"}), ("9:30", {"9", "30"}), ("الساعة الثانية", {"2"}), ("مرة ثانية", set()),
    ("in 1961", set()), ("for 1961 yen", {"1961"}), ("B12", set()), ("one more", set()), ("واحد وعشرين", {"21"}),
])
def test_numbers_are_compared_by_value(text, values):
    from kazma_core.x_api.figures import numbers

    assert numbers(text) == values
