"""What shape a question has (framework audit F9, part F;
``memory/question_shape.py``): a follow-up is read with the message before
it, a request for every memory gets a list, and the chat's own turns the
model already reads are named so recall leaves them out.
"""

from __future__ import annotations

import pytest
from kazma_core.memory.limits import FOLLOW_UP_EARLIER_CHARS, turn_key
from kazma_core.memory.question_shape import (
    asks_for_all,
    asks_what_was_said,
    earlier_user_texts,
    is_follow_up,
    standalone_query,
    turns_in_context,
)


@pytest.mark.parametrize("text", [
    "And what does she teach?",
    "Where is her practice?",
    "Yes, book it for Saturday at 10.",
    "What about the second one?",
    "ووين يشتغل؟",
    "طيب وكم سعرها؟",
    "خلاص، اطلبها من محل الحجي، الذهبية.",
])
def test_a_follow_up_is_read_as_one(text):
    assert is_follow_up(text), text


@pytest.mark.parametrize("text", [
    "ok", "thanks", "شكرا",                       # small talk is about nothing
    "Where do I live?",
    "What is my dog's name?",
    "And tell me everything my dentist said about the crown on my upper left molar last spring",
    "",
])
def test_a_question_that_says_what_it_is_about_is_not_a_follow_up(text):
    assert not is_follow_up(text), text


def test_a_follow_up_is_searched_with_the_message_before_it():
    earlier = ["What is the weather?", "Tell me about Maya, my neighbour."]
    assert standalone_query("And her sister?", earlier) == "Tell me about Maya, my neighbour. And her sister?"


@pytest.mark.parametrize(("question", "follows"), [
    ("شنو اسمه؟", True),
    ("كم عمره؟", True),
    ("وين بيتها؟", True),
    ("متى زواجهم؟", True),
    ("ما رقم هاتفه؟", True),
    ("هل سافرت أختها؟", True),
    ("وين اشتريتها؟", True),
    ("شنو رأيك فيه؟", True),
    ("ما اسم أخيه؟", True),
    ("متى يفتح؟", True),
    ("والسعر؟", True),
    ("ليش لا؟", True),
    ("لا، الأزرق", True),
    ("نعم بدون سكر", True),
    ("هل فيه مسبح؟", False),
    ("والدي مريض", False),
    ("وين تركيا؟", False),
    ("ما معنى كلمة ثابته؟", False),
    ("كم سعر سيارة؟", False),
    ("أبي سياره", False),
    ("وين أقرب مدرسه؟", False),
    ("وش يعني فقه؟", False),
    ("طيب شنو أطبخ اليوم؟", False),
    ("زين وين أقرب صيدلية؟", False),
    ("What's his name?", True),
    ("How old is he?", True),
    ("Ok, and the second one?", True),
    ("Does it have a pool?", True),
    ("Is it safe for kids?", True),
    ("Is it close to the beach?", True),
    ("Is there parking there?", True),
    ("Is that true?", True),
    ("Yes, with extra cheese", True),
    ("Why not?", True),
    ("Is it raining in Kuwait?", False),
    ("Is it legal to park on the pavement?", False),
    ("Yes, book a table at Nobu for eight", False),
    ("What time is it?", False),
    ("Is there a pharmacy in Salmiya?", False),
    ("There is a storm coming", False),
    ("I think that Rome is nice", False),
    ("Ok, what should I cook for the guests tonight?", False),
    ("So when does school begin?", False),
])
def test_only_a_reference_carries_the_previous_message(question, follows):
    assert is_follow_up(question) is follows  # also decides which stored turns to join
    for subject in ("حدثني عن علي", "Tell me about Maya."):
        expected = f"{subject} {question}" if follows else question
        assert standalone_query(question, ["An older topic", subject]) == expected


@pytest.mark.parametrize(("complete", "goes_on"), [
    # The message names whose or what it is, or leaves it to the one before.
    ("وين الكتاب اللي اشتريته؟", "منو اللي اشتريته منه؟"),
    ("ما المدينة التي زرتها؟", "كم مرة زرتها؟"),
    ("نورة كم عمرها؟", "الحين كم عمرها؟"),
    ("علي شنو اسمه الكامل؟", "طيب شنو اسمه الكامل؟"),
    ("قولي البنك وين موقعه؟", "وين موقعه؟"),
    ("سيارتي كم سعرها؟", "ابي اعرف كم سعرها؟"),
    ("شنو قال علي عن رحلته؟", "شنو قال عن رحلته؟"),
    ("شنو قالت نورة عن سفرتها؟", "كم عمر ولدها؟"),
    ("هل اتصل خالد بأخته؟", "هل كلم خالد أخته؟"),
    ("خالد عنده رخصة؟", "شنو قالت امي عنه؟"),
    ("أي رواية نصحتني فيها؟", "أي يوم موعدها؟"),
    ("أي بلد ناوي زيارته؟", "أي واحد فيها أحسن؟"),
    ("ابي بسكوته مع القهوه", "متى وفاته؟"),
    ("وين احصل الشنته؟", "متى التقيته؟"),
    # It stops where its thing or its place belongs, or goes on to name it.
    ("Is it hot in Doha this week?", "Is it hot?"),
    ("How cold is it today?", "How cold is it?"),
    ("Is it safe to eat raw eggs?", "Is it safe to eat?"),
    ("Is it hard to live in Oslo?", "Is it hard to live in?"),
    ("Is it allowed to park on the pavement?", "Is it linked to my account?"),
    ("Is there a pharmacy in Salmiya?", "Is there a dress code?"),
    ("Is there any milk left?", "Is there parking?"),
    ("How many days are there in February?", "Are there any discounts?"),
    ("What year was it when we moved?", "What year was it?"),
    ("What day is it in Tokyo?", "What day is it on?"),
    # After "yes" or "no": a message of its own, or a piece of an answer.
    ("Ok, on Friday remind me to call Omar", "Yes, on Friday"),
    ("So, for dinner what should I cook?", "Yes, for two people"),
    ("زين بعد المغرب ذكرني بالدوا", "لا بعد المغرب"),
    ("لا في موعد ثاني باچر", "لا، الأحمر الكبير"),
])
def test_a_message_that_names_its_own_subject_is_searched_alone(complete, goes_on):
    assert not is_follow_up(complete)
    assert is_follow_up(goes_on)


@pytest.mark.parametrize(("question", "follows"), [
    ("والله تعبت", False),
    ("وفي الصيف؟", True),
    ("وبالليل؟", True),
    ("فطيب شنو أطبخ اليوم؟", False),
    ("وين يوسف؟", False),
    ("ما هي عاصمة عمان؟", False),
    ("وش هو أفضل وقت للنوم؟", False),
    ("هل هناك مقهى قريب؟", False),
    ("كلمة فهم بالانجليزي", False),
    ("كم تكلفة عمرة؟", False),
    ("ابي احجز عمره", False),
    ("عندي خاله في دبي", False),
    ("وين أهله؟", True),
    ("شنو صار بموعده؟", True),
    ("وصفة كفته", False),
    ("حطيت الجوال بالشنته", False),
    ("هل مدير الفرع اخوه؟", True),
    ("الحجز باسمه", True),
    ("اي يوم كلمتهم؟", True),
    ("أي فن مهتم فيه؟", False),
    ("طيب خالد عنده رخصة؟", False),
    ("خالد يعرف هذا؟", True),
    ("متى رجعت منها؟", True),
    ("كم موظف عندهم؟", True),
    ("My neighbour Maya said her cat likes fish", False),
    ("Ok, remind me to take it on Sunday", True),
    ("How is it that planes fly?", False),
    ("Is it warm enough?", True),
    ("Is it ok if I pay late?", False),
    ("It's my birthday next week", False),
    ("How many are there now?", True),
    ("The film that we saw was long", False),
])
def test_each_rule_of_a_follow_up_has_its_case(question, follows):
    assert is_follow_up(question) is follows


def test_a_chain_of_follow_ups_reaches_the_message_that_names_the_subject():
    earlier = ["Tell me about Maya, my neighbour.", "And her sister?"]
    q = standalone_query("Where does she live?", earlier)
    assert q.startswith("Tell me about Maya") and q.endswith("Where does she live?")


def test_a_question_that_is_not_a_follow_up_is_searched_as_typed():
    earlier = ["Tell me about Maya, my neighbour."]
    assert standalone_query("What is my dog's name?", earlier) == "What is my dog's name?"
    assert standalone_query("And her sister?", []) == "And her sister?"
    assert standalone_query("And her sister?", ["thanks"]) == "And her sister?"


def test_the_message_before_is_bounded():
    q = standalone_query("And her sister?", ["x" * 5000])
    assert len(q) <= FOLLOW_UP_EARLIER_CHARS + len(" And her sister?")


@pytest.mark.parametrize("question", [
    "How many long runs did I do?",
    "List every note I asked you to keep",
    "What are all my subscriptions?",
    "Tell me everything about the wedding",
    "كم مرة رحت النادي؟",
    "عطني كل الاشتراكات",
    "اذكر لي الكتب اللي قريتها",
])
def test_a_request_for_every_memory_of_a_kind(question):
    assert asks_for_all(question), question


@pytest.mark.parametrize("question", [
    "How often do I exercise?",       # a frequency is one fact
    "What is my dog's name?",
    "Where did I live in June?",
    "وين ساكن؟",
])
def test_a_question_for_one_answer_is_not_a_listing(question):
    assert not asks_for_all(question), question


@pytest.mark.parametrize(("question", "listing"), [
    # Every word of it is also an everyday word.
    ("هذه ليست خطتي", False), ("ليست المشكلة في البطارية", False), ("هل القهوة ليست ساخنة؟", False),
    ("ليست المشتريات", True), ("عطني ليست الأغراض", True), ("شنو في ليست المشتريات؟", True),
    ("الشركة قائمة من عشر سنين", False), ("هل المشكلة لا زالت قائمة؟", False), ("علاقة قائمة على الثقة", False),
    ("شنو في قائمة التسوق؟", True), ("أضف الحليب للقائمة", True), ("عندي قائمة طويلة", True),
    ("أبي طاولة لستة", False), ("لستة أشخاص", False), ("أبي لستة بكل اشتراكاتي", True), ("وين لستة المشتريات؟", True),
    ("Which pills do I take every two days?", False), ("Who do I call all the time?", False),
    ("Which days do I train every week?", False), ("What's on my shopping list?", True),
])
def test_a_word_that_only_looks_like_a_list_widens_nothing(question, listing):
    assert asks_for_all(question) is listing


@pytest.mark.parametrize(("english", "arabic", "listing"), [
    # "The list" is never "for six", whatever stands before it.
    ("Is the milk on the list?", "الحليب باللستة؟", True), ("Is the list complete?", "اللستة كاملة؟", True),
    # "علي" is a name as often as "on".
    ("What's on Ali's list?", "شنو في قائمة علي؟", True), ("And Ali's list?", "وقائمة علي؟", True),
    ("The partnership stands on trust", "الشراكة قائمة على الثقة", False),
    # A list after a definite word that is not what stands.
    ("There's a long list on the phone", "في التلفون قائمة طويلة", True),
    ("I gave the school a list of names", "عطيت المدرسة قائمة أسماء", True),
    ("Reception must see today's list", "يجب أن يرى الاستقبال قائمة اليوم", True),
    ("Is the dispute between us still on?", "الخلافات قائمة بيننا؟", False),
    # Asked for, or asked about.
    ("Do you have the guest list?", "عندك ليست المعازيم؟", True), ("I want a list of films", "أبي ليست أفلام", True),
    ("The shopping list, what's on it?", "ليست المشتريات شنو فيها؟", True),
    ("The things are not at home, where are they?", "ليست الأغراض في البيت، أين هي؟", False),
    ("They told me it is not a problem", "قالوا لي ليست مشكلة", False), ("Gone for six days", "طلع لستة أيام", False),
])
def test_a_list_in_everyday_words_is_one_in_both_languages(english, arabic, listing):
    assert (asks_for_all(english), asks_for_all(arabic)) == (listing, listing)


@pytest.mark.parametrize(("question", "talk"), [
    ("Summarise our conversation", True), ("لخص لي حديثنا", True), ("Give me a recap of our chat", True),
    ("عطني ملخص محادثتنا", True), ("Summarise our conversation about the kitchen", False),
    ("لخص لي حديثنا عن المطبخ", False), ("Summarise this article", False), ("لخص هذا المقال", False),
])
def test_a_question_about_the_talk_itself(question, talk):
    assert asks_what_was_said(question) is talk


def _chat() -> list[dict]:
    return [
        {"role": "system", "content": "You are Kazma."},
        {"role": "user", "content": "My favourite tea is jasmine."},
        {"role": "assistant", "content": "Jasmine it is."},
        {"role": "user", "content": "And my sister likes mint."},
        {"role": "assistant", "content": "Noted."},
        {"role": "user", "content": "What tea do I like?"},
    ]


def test_the_users_earlier_messages_oldest_first_without_the_latest():
    assert earlier_user_texts(_chat()) == ["My favourite tea is jasmine.", "And my sister likes mint."]
    assert earlier_user_texts(_chat(), limit=1) == ["And my sister likes mint."]


def test_the_turns_the_model_reads_are_named_without_the_latest():
    keys = turns_in_context(_chat(), max_tokens=10_000)
    assert keys == {turn_key("My favourite tea is jasmine."), turn_key("And my sister likes mint.")}


def test_a_turn_past_the_context_budget_is_not_in_context():
    # The newest messages fit in 12 tokens (48 characters); the first does not.
    keys = turns_in_context(_chat(), max_tokens=12)
    assert turn_key("My favourite tea is jasmine.") not in keys
