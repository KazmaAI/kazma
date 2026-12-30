"""Shared facts follow the person named, in either order of the same room."""

from __future__ import annotations

import pytest

from kazma_core.memory import belief_extractor, recall
from kazma_core.memory.speakers import Member, Room, entry_id


def _rooms(*names: str):
    members = [Member(str(i), parts[0], tuple(parts[1:])) for i, name in enumerate(names)
               for parts in [name.split("/")]]
    for order in (members, members[::-1]):
        yield Room("team", True, {m.account: m for m in order})


@pytest.mark.parametrize(("one", "two", "other"), [
    ("Leo7", "Leo9", "Leo8"), ("إيمان", "ايمان", "أيمان"),
    ("نورة", "نوره", "نُورَة"), ("مصطفى", "مصطفي", "مُصطَفى"),
])
def test_exact_before_fold_in_either_order(one, two, other):
    for room in _rooms("Mira", one, two):
        for account, name in (("1", one), ("2", two)):
            assert room.filed(name.lower(), "0") == entry_id(account)
            assert room.member_named(name) == room.members[account]
            assert room.named_in(name + "?") == {account}
            assert room.without_names(f"{one} / {two}?", {account}) == (
                f"/ {two}?" if account == "1" else f"{one} /?")
        if other in ("Leo8", "أيمان"):
            assert room.filed(other, "0") == other
            assert not room.named_in(other)
        else:
            assert room.filed(other, "0") == "member_1"


def test_only_a_unique_fallback_can_be_filed():
    for room in _rooms("Mira", "Alex/AJ/عمر", "Jo/AJ/عمر", "عائشة"):
        assert room.filed("عايشه", "0") == "member_3"
        for alias in ("AJ", "عمر"):
            assert room.member_named(alias) is None
            assert room.filed(alias, "0") == alias
            assert not room.named_in(alias)
        # An ambiguous member name cannot be redirected to a held nonmember either.
        assert not belief_extractor._who_is_meant(
            [{"subject": "عمر", "replaces": "f1"}], [{"subject": "omar", "ref": "f1"}], None, "team", room)


@pytest.mark.parametrize(("names", "question", "wanted"), [
    ("Leo7 Leo9", "When does Leo9 start his shift?", "2"), ("Leo7", "Where does Leo8 live?", "*"),
    ("إيمان ايمان", "متى تخرجت ايمان؟", "2"),
    ("إيمان ايمان", "شنو رقم أيمان؟", "*"),
    ("Leo7 Leo9", "Which classes do Leo9 and I share?", "02"),
    ("فاطمة هدى", "أنا وفاطمة متى نروح؟", "01"),
    ("Max Noor", "Compare Max's leave with mine.", "01"),
    ("هدى وفاء", "قارن بين جدولي وجدول هدى", "01"), ("هدى وفاء", "شنو نجيب لهدى؟", "1"),
    ("Ben Kim", "Which keys are mine, not Ben's?", "0"),
    ("عبود ناصر", "متى عيد ميلادي أنا وليس ناصر؟", "0"),
    ("Kim Ben", "List everyone's chores except for Kim.", "*"),
    ("نورة نوره", "شنو مواعيد الكل إلا نورة؟", "*"),
    ("Will May", "Will the store be open in the morning?", "*"),
    ("Will May", "Are the kids free in May?", "*"), ("علي بدر", "متى علي يرجع؟", "1"),
    ("Bill Grace", "who sent the bill for parking?", "*"),
    ("Bill Grace", "when is the bill's last day?", "*"),
    ("Bill Grace", "did bill pay for parking?", "1"), ("علي بدر", "دوام علي يوم الأحد؟", "1"),
    ("Hugo Bella", "bella's phone number", "2"), ("Mark Rose", "Who booked the Rose Hotel?", "*"),
    ("Hugo Bella", "Everybody but Hugo, who swims?", "*"),
    ("راشد دلال", "شنو رايك في دلال؟", "2"), ("كريم أمل", "وين كريم البشرة؟", "*"),
    ("راشد دلال", "شنو قال راشد عن سيارتي؟", "01"),
    ("Bill Grace", "Did Bill pay for parking?", "1"), ("Mark Rose", "Mark the date: who comes?", "*"),
    ("علي بدر", "شنو اللي على الطاولة؟", "*"), ("أمل سعيد", "منو سعيد بالخدمة؟", "*"),
    ("علي بدر", "كم صرفنا علي الأكل؟", "*"), ("أمل سعيد", "في أمل نسافر اليوم؟", "*"),
    ("علي بدر", "شنو رقم علي؟", "1"), ("أمل سعيد", "اكو أمل نسافر اليوم؟", "*"),
    ("علي بدر", "هل رجع علي من السفر؟", "1"), ("علي بدر", "هل علي أطول من بدر؟", "12"),
    ("Hugo Bella", "do hugo and bella row?", "12"), ("Hugo Bella", "what should i cook for bella?", "02"),
    ("Will May", "Will and May, who drives?", "12"), ("Will May", "Will, May and I, who drives?", "012"),
    ("Will May", "Will we see May tomorrow?", "2"), ("Will May", "how may i open the gate?", "0"),
    ("Kim Ben", "Can Kim drive without Ben?", "12"), ("Kim Ben", "Is Kim not Ben's cousin?", "12"),
    ("راشد دلال", "ليش مو راضية دلال؟", "2"), ("راشد دلال", "رقم دلال مو رقم راشد", "2"),
    ("راشد دلال", "كل المواعيد غير مواعيد راشد", "*"), ("راشد دلال", "منو أكبر راشد ولا أنا؟", "01"),
    ("راشد دلال", "هل زار راشداً أحد؟", "1"), ("راشد دلال", "هل تعرف دلال رقمي؟", "02"),
    ("راشد دلال", "متى شفت دلال؟", "02"), ("راشد دلال", "شنو عطيت راشد؟", "01"),
    ("راشد دلال", "هل تحبني دلال؟", "02"), ("راشد دلال", "شنو تسوي دلال في البيت؟", "2"),
    ("راشد دلال", "هل لدى راشد أسعار التذاكر؟", "1"), ("راشد دلال", "عطني رقم راشد", "1"),
    ("Hugo Bella", "What did Hugo tell me?", "01"), ("Hugo Bella", "Which coat is Hugo's, not mine?", "1"),
])
def test_people_kept_before_ranking(names, question, wanted):
    for room in _rooms("Mira", *names.split()):
        keep = recall._whose_facts(room, "0", question)
        assert keep is None or keep("trip")
        got = {a for a in room.members if keep is None or keep(entry_id(a))}
        assert got == (set(room.members) if wanted == "*" else set(wanted))


def test_only_the_name_that_was_meant_is_removed():
    for room in _rooms("Mira", "Nina Patel/Nini/نوال", "Nina"):
        assert room.filed("NINA__Patel", "0") == "member_1"
        for query, left in (("What did Nina Patel say?", "What did say?"),
                            ("Where is Nini’s car?", "Where is car?"),
                            ("هل وصل الطرد لنوال؟", "هل وصل الطرد؟")):
            assert room.named_in(query) == {"1"}
            assert room.without_names(query, {"1"}) == left


def test_relative_days_and_prepositions():
    for room in _rooms("بدر", "علي", "نور"):
        for question in ("موعد علي باجر؟", "هل يرجع علي غداً؟", "وين يشتغل علي؟"):
            assert room.named_in(question) == {"1"}, question
        for question in ("الاتفاق علي السعر", "مَن يمرّ علي واحد من الجيران؟", "عَلَى من الدور؟"):
            assert not room.named_in(question), question


def test_exceptions_apply_to_a_list_but_end_at_a_contrast():
    for room in _rooms("Mira", "Tom/راشد", "Lian/دلال"):
        for query in ("All shifts except Tom and Lian", "مواعيد الكل عدا راشد ودلال"):
            assert not room.named_in(query)
        for query in ("Not Tom, but Lian", "مو راشد، دلال"):
            assert room.named_in(query) == {"2"}


def test_request_recipient_and_possession_are_different():
    for room in _rooms("Mira", "Lian/دلال", "Tom/راشد"):
        for query in ("Could you tell me what Lian said?", "قل لي شنو قالت دلال؟"):
            keep = recall._whose_facts(room, "0", query)
            assert {a for a in room.members if keep is None or keep(entry_id(a))} == {"1"}
        for query in ("My hours, not Tom's", "دوامي مو راشد"):
            keep = recall._whose_facts(room, "0", query)
            assert {a for a in room.members if keep is None or keep(entry_id(a))} == {"0"}


def test_written_marks_and_shared_name_words():
    members = [Member("a", "سعيد", gender="m"), Member("b", "سَعيد", gender="f")]
    for order in (members, members[::-1]):
        room = Room("team", True, {m.account: m for m in order})
        for member in members:
            assert room.filed(member.name, "a") == entry_id(member.account)
            assert room.named_in(f"وين يداوم {member.name}؟") == {member.account}
        assert room.name_genders(room.members) == {"سعيد": ""}


def test_mixed_uses_keep_the_ordinary_word():
    for room in _rooms("Mira", "May", "علي"):
        for query, who, left in (("Did May travel last May?", "1", "Did travel last May?"),
                                 ("شنو كتب علي على الدفتر؟", "2", "شنو كتب على الدفتر؟")):
            assert room.named_in(query) == {who}
            assert room.without_names(query, {who}) == left
