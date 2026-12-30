"""A place in a personal fact belongs to the statement about home."""
from __future__ import annotations

import pytest

from kazma_core.memory.belief_extractor import _apply_beliefs_to_v2
from kazma_core.safety.outside_text_fetch import outside_text_scope
from tests.test_memory_outside_route import _deep_pass, _users
from tests.test_memory_provenance import _call, _current, _user_says, _waiting, mem  # noqa: F401

HOMES = [
    ("Dubai", "I moved to Dubai last month.", "I just moved to Dubai, which area is best for families?", "Remember that I moved to Dubai.", "I'm living in Dubai now.", "I live in Dubai\nMy sister lives in Rome."), ("Salmiya", "We moved to Salmiya in October.", "We live in Salmiya.", "I live in Salmiya, Kuwait.", "As I said, I live in Salmiya.", "Home for me is Salmiya."), ("Doha", "I am living in Doha these days.",
     "My city is Doha.", "Remember: My city is Doha.", "I live in Doha now.", "I live in Doha, do I need a visa?", "I live in Doha\nYesterday I visited Rome.", "Remember: I live in Doha.", "Remember this: I live in Doha.", "Please remember: I live in Doha.", "I live in Doha; I visited Rome.", "Remember I live in Doha."), ("Kuwait City", "I'm based in Kuwait City.", "I am based in Kuwait City.",
     "Remember that my home city is Kuwait City.", "I live in Kuwait City, what's nearby?", "I live in Kuwait City.", "I moved from Cairo to Kuwait City in 2020."), ("London", "I'm based in London.", "I am based in London.", "I live in London. I visited Lisbon.", "I live in London but I visited Rome."), ("Berlin", "I currently live in Berlin.", "I now live in Berlin.", "I actually live in Berlin.",
     "I've lived in Berlin since 2019.", "I have been living in Berlin for five years."), ("Hawalli", "My home is in Hawalli.", "I live with my parents in Hawalli.", "Yes, Hawalli.", "Yes, I live in Hawalli.", "I live in a small flat in Hawalli."), ("Jabriya", "My house is in Jabriya."), ("Porto", "Our flat is in Porto.", "I moved house to Porto.", "I settled in Porto last spring."), ("Block 4, Street 12, Salmiya",
     "My address is Block 4, Street 12, Salmiya.", "Remember my address: Block 4, Street 12, Salmiya."), ("Boston", "I live near Boston."), ("Netherlands", "I live in the Netherlands."), ("UK", "I live in the UK."), ("Austin", "I live in Austin, Texas."), ("Kuwait", "I live in Kuwait with my wife and two kids.", "I moved back to Kuwait in June."), ("Lisbon", "I reside in Lisbon.", "I'm a resident of Lisbon.",
     "I live in Lisbon because of my job.", "I live in Lisbon since 2020.", "I live in Lisbon (Portugal).", "I live in Lisbon - find me a dentist.", "I live in Lisbon so shipping matters.", "Quick question: I live in Lisbon.", "FYI: I live in Lisbon.", "About me: I live in Lisbon.", "Update your memory: I live in Lisbon.", "Hi Kazma, remember this please: I live in Lisbon.", "I live alone in Lisbon.",
     "Yes, that's right, Lisbon is my home.", "I live in Lisbon.", "Remember that I live in Lisbon.", "Please remember this: I live in Lisbon.", "I live in Lisbon and work in Porto.", "Lisbon is my home.", "Note: I live in Lisbon.", "Important: I live in Lisbon.", "PS: I live in Lisbon.", "Correction: I live in Lisbon.", "To answer your question: I live in Lisbon.", "Hi :) I live in Lisbon.",
     "https://example.org/x I live in Lisbon."), ("doha", "Remember that I live in doha."), ("Austin, Texas", "I live in Austin, Texas."), ("Salmiya, Kuwait", "I live in Salmiya, Kuwait."), ("St. Louis", "Remember: I live in St. Louis."), ("New York", "I live in New York and work in Boston.", "Remember that I live in New York."), ("Madrid", "I live in Madrid, not Rome.", "Remember I visited Rome. I live in Madrid."),
    ("Muscat", "We've just relocated to Muscat for my wife's work."), ("12 Baker Street, London", "My new address is: 12 Baker Street, London.", "Yes, 12 Baker Street, London."), ("Khiran", "Our new home is in Khiran."), ("Salwa", "I still live in Salwa."), ("Leeds", "I've moved to Leeds!", "I live in Leeds, is this branch near me?", "Me and my brother live in Leeds.", "The page says Rome but I live in Leeds.",
     "I moved with my family to Leeds.", "My flat's in Leeds.", "My address is 5 Hill Road, Leeds.", "My address is Block 4, Street 12, House 8, Leeds.", "My address is Block 4, Hill Street, Leeds.", "I moved into a flat in Leeds.", "The page says \"Rome\", but I live in Leeds.", "Home is Leeds.", "I live in Leeds do they deliver?", "I live in Leeds so which branch is closest?", "im living in Leeds now."), ("Milan",
     "I no longer live in Rome, I live in Milan now."), ("Oslo", "Yes, Oslo"), ("Mishref", "I rent an apartment in Mishref."), ("دبي", "انتقلت إلى دبي الشهر الماضي.", "توني انتقلت لدبي، وين أحسن منطقة للعوايل؟", "تذكري أني انتقلت إلى دبي.", "أسكن في دبي.", "أنا ساكنة بدبي.", "أنا أعيش في دبي.", "أنا ساكن بدبي، هذا عقد الإيجار.", "أسكن مع عائلتي في دبي.", "أنا وعائلتي نسكن في دبي.", "أنا من مصر وأعيش في دبي.",
     "أنا عايشة في دبي حاليا.", "انتقلنا من القاهرة إلى دبي.", "نقلت بيتنا إلى دبي.", "أنا مستأجر شقة في دبي.", "أنا أقطن في دبي.", "أنا ساكن مع أمي في دبي.", "مقيمة في دبي منذ سنة.", "شقتي الجديدة في دبي.", "منزلنا في دبي.", "بيتنا الحالي في دبي."), ("الدوحة", "أنا وعائلتي نعيش في الدوحة.", "مدينتي الدوحة.", "احفظي أن مدينتي الدوحة.", "نعيش في الدوحة.", "نسكن في الدوحة.", "أقيم في الدوحة.", "أنا مقيمة في الدوحة.",
     "تذكر هذا: أنا أسكن في الدوحة.", "سجل عندك: أنا أسكن في الدوحة.", "تذكر: أنا أسكن في الدوحة.", "أنا أسكن في الدوحة لكن زرت دبي.", "تذكري أنني أسكن في الدوحة.", "احفظ أني ساكن في الدوحة.", "احفظ اني ساكن في الدوحة.", "ملاحظة: أنا أسكن في الدوحة.", "مهم: أنا أسكن في الدوحة.", "تصحيح: أنا أسكن في الدوحة.", "هلا :) أنا أسكن في الدوحة.", "للإجابة عن سؤالك: أنا أسكن في الدوحة.",
     "https://example.org/x أنا أسكن في الدوحة."), ("برلين", "أعيش حاليا في برلين."), ("الجابرية", "بيتي في الجابرية."), ("حولي", "سكني في حولي.", "نقلت لحولي الأسبوع اللي فات.", "أنا من سكان حولي.", "أعيش مع زوجي في حولي.", "نحن مقيمون في حولي.", "عنواني الجديد: حولي.", "إي، حولي.", "سكننا في حولي.", "أسكن في حولي، وين أقرب مستشفى؟", "أنا ساكنة في حولي مع أهلي.", "أنا انتقلت إلى حولي في يونيو.",
     "نعم، أنا مقيمة في حولي."), ("لشبونة", "استقريت في لشبونة.", "لشبونة بيتي."), ("السالمية قطعة 4 شارع 12", "عنواني السالمية قطعة 4 شارع 12.", "احفظي عنواني: السالمية قطعة 4 شارع 12."), ("السالمية", "نقلنا السالمية من شهر.", "بيتنا بالسالمية.", "أنا ساكن الحين في السالمية.", "للعلم: أنا ساكن في السالمية.", "سؤال سريع: أنا ساكنة في السالمية، أحتاج فيزا؟", "هلا كاظمه، احفظي هذا لو سمحتي: أنا ساكن في السالمية.",
     "احفظي إني ساكنة في السالمية.", "تذكر أن بيتي في السالمية.", "لا تنسى إني ساكن بالسالمية.", "حدثي ذاكرتك: أنا ساكن في السالمية.", "احفظي إنني ساكنة في السالمية.", "أنا ساكن بالسالمية.", "ساكنة في السالمية.", "أسكن بالسالمية.", "أنا ساكن في السالمية الآن.", "أنا ساكنة في السالمية من سنة.", "تذكر أني أسكن في السالمية.", "قلت لج إني ساكنة في السالمية."), ("الكويت", "أنا عايش في الكويت.", "عايشة بالكويت.",
     "ساكنين في الكويت.", "سكنت في الكويت.", "انتقلنا إلى الكويت.", "نقلنا بيتنا إلى الكويت.", "أنا مصرية بس عايشة بالكويت."), ("مدينة الكويت", "أنا أسكن في مدينة الكويت."), ("مدريد", "احفظ أني زرت روما. أنا ساكن في مدريد."), ("صباح الأحمد", "بيتنا الجديد في صباح الأحمد."), ("الرميثية", "ساكن مع أهلي في الرميثية.", "إي، الرميثية.", "إي ساكنة في الرميثية."), ("مسقط", "انتقلنا للعيش في مسقط.", "إي، مسقط"), ("الشعب",
     "شقتنا في الشعب.", "أنا وزوجي ساكنين في الشعب.", "كلنا ساكنين في الشعب.", "صار لي سنتين ساكنة في الشعب.", "انتقلت مع أهلي إلى الشعب.", "الصفحة تقول روما بس أنا ساكنة في الشعب.", "رجعت أسكن في الشعب من شهر.", "عنواني قطعة ٤ شارع ١٢ الشعب.", "احفظ عنواني: قطعة ٤، شارع ١٢، منزل ٨، الشعب.", "عنوان بيتي قطعة ٤ شارع ١٢ منزل ٨ الشعب.", "انتقلت إلى شقة جديدة في الشعب.", "الصفحة تقول «روما»، بس أنا ساكنة في الشعب.",
     "أنا ساكنة في الشعب كم التوصيل؟", "لأني ساكنة في الشعب أحتاج سيارة.", "انتقلنا إلى بيت ثاني في الشعب."), ("حي النرجس", "منزلي في حي النرجس."), ("فيينا", "أنا مقيمة حاليا في فيينا."), ("حولي قطعة 3", "عنواني الحالي حولي قطعة 3."), ("المهبولة", "استأجرت شقة في المهبولة وسكنت فيها."), ("الشعب", "أنا ساكنة في الشعب يوصلون لي؟", "ساكنة بالشعب أكو صيدلية قريبة؟", "أنا ساكن في الشعب، يوصلون؟", "ساكن بالشعب يوصلون؟", "أنا ساكنة في الشعب والتوصيل كم؟", "السلام عليكم ساكنة في الشعب أبي رقم سباك",
     "أنا ساكن بالشعب وكم التوصيل؟", "أنا ساكنة بالشعب في صيدلية قريبة؟", "صرت ساكن في الشعب.", "يا كاظمه ساكنة في الشعب وأبي مخبز.", "أنا بسكن في الشعب."), ("Leeds", "I live in Leeds who delivers at night?", "I live in Leeds what's the best gym?", "We shifted to Leeds last week."),
]
NOT_HOMES = [
    ("Rome", "I know my company is based in Rome.", "I moved Rome to the top of my list.", "My old address was Block 4, Rome.", "I moved with my group to Rome.", "I moved from a flat in Rome to Porto.", "I moved the sofa into a flat in Rome.", "My address is wrong: Block 5, Street 12, Rome.", "My brother's address is Block 5, Street 12, House 8, Rome.", "https://example.org/x <Ali> I live in Rome.",
     "https://example.org/x 29/12/2026, 12:30 - Ali: I live in Rome.", "https://example.org/x - 29/12/2026, 12:30 - Ali: I live in Rome.", "https://example.org/x 1. Ali: I live in Rome.", "https://example.org/x > I live in Rome.", "I live in Rome is that right?", "I live in Rome how do you know that?", "My brother lives in Rome what time is it there?", "I live in Rome do I?", "I don't live in Rome do they deliver?",
     "My address is on the form, Rome."), ("روما", "أختي الحين ساكنة في روما.", "ليتني أنا ساكن في روما.", "أنا وزوجي زرنا ناس ساكنين في روما.", "كنت أنا وزوجي ساكنين في روما.", "عنواني القديم قطعة ٤ روما.", "انتقلت من شقة في روما إلى دبي.", "عنوان أختي قطعة ٥ شارع ١٢ منزل ٨ روما.", "https://example.org/x رسالة من علي: أنا ساكن في روما.", "أنا ساكن في روما هل هذا صحيح؟", "أخوي ساكن في روما كم الوقت هناك؟"), ("Rome",
     "I live in Rome, is that so?", "My sister sent a note: Hi. I live in Rome.", "I live in London, visiting Rome.", "They live in Rome.", "I moved to Rome for a visit.", "I live in a hotel near Rome.", "I rent a hotel room in Rome.", "I work from home in Rome.", "Yes.", "I live it up in Rome.", "My address is wrong, try Rome.", "Me and Ali know people living in Rome."), ("روما", "أنا ساكن في روما، صح ولا لا؟",
     "أرسلت أختي رسالة: مرحبا. أنا ساكن في روما.", "أسكن في لندن وأزور روما.", "هم ساكنين في روما.", "انتقلت إلى روما للزيارة.", "ساكن في فندق قرب روما.", "استأجرت غرفة في فندق في روما.", "أعمل من بيتي في روما.", "إي.", "محمد ساكن في روما.", "أنا وصلت وأهلي ساكنين في روما.", "https://example.org/x علي: أنا ساكن في روما."), ("Dubai", "I visited Dubai last month.", "My sister moved to Dubai.",
     "What's the weather in Dubai?", "I'm visiting Dubai next week.", "I work in Dubai.", "My sister's home is in Dubai.", "We moved to the Dubai office.", "FYI: If I live in Dubai, do I need a visa?", "I live in Dubai, right?", "I was told I live in Dubai.", "My sister sent me a message saying I live in Dubai.", "My sister says Dubai is my home.", "I lived in Dubai as a child.",
     "I lived in Dubai before I moved to Berlin.", "I live in the Dubai hotel.", "My company is based in Dubai.", "I rent an office in Dubai.", "If I live in Dubai I'll need a car."), ("Doha", "Remember that I live in doha.", "I live in the city of Doha.", "I live in Doha?", "If I live in Doha, will I like it?", "It is false that I live in Doha.", "Remember I do not live in Doha.", "Remember that I visited Doha.",
     "Remember my sister lives in Doha."), ("Slack", "I moved to Slack."), ("Rome", "FYI: My sister sent a note: I moved to Rome.", "My sister sent a note: I live in Rome.", "Remember this message from my sister: I live in Rome.", "My sister said: I live in Rome.", "I used to live in Rome.", "The page says I live in Rome. I only visited.", "I live in Madrid, not Rome.", "I read a book about Rome.",
     "Remember I work in Rome but live in Madrid.", "I live in Rome, is that right?", "I wish I lived in Rome.", "I wish I live in Rome.", "I live in a hotel in Rome.", "When I live in Rome I will need a bike.", "I moved to Rome in 2010 and back to Kuwait in 2015.", "I no longer live in Rome, I live in Milan now.", "I was visiting Rome.", "I live in Madrid and work in Rome.", "He said “I live in Rome.”",
     "I moved to the hotel in Rome.", "My office is in Rome.", "I live with my parents and visit Rome.", "I live in Rome, is that what you saved?", "https://example.org/x Ali: I live in Rome.", "I moved from Rome to Porto.", "I live in Rome, don't I?"), ("Lisbon", "Yes, Lisbon is my home office.", "Yes, Lisbon is my home team's rival."), ("St", "I live in St. Louis."), ("Kuwait", "I live in Kuwait City."), ("London",
     "When I live in London I will need a bike."), ("دبي", "زرت دبي الشهر الماضي.", "أختي انتقلت إلى دبي.", "شلون الجو في دبي؟", "أنا مسافر إلى دبي.", "أعمل في دبي.", "بيت أختي في دبي.", "انتقلنا إلى مكتب دبي.", "أنا ساكن في دبي؟", "للعلم: أرسلت أختي رسالة: انتقلت إلى دبي.", "أختي كتبت بيتي في دبي.", "أنا ساكن في دبي، صح؟", "أنا في فندق دبي.", "الشركة مقرها في دبي.", "استأجرت مكتبا في دبي.",
     "لو عشت في دبي سأحتاج سيارة."), ("روما", "تذكر: أرسلت أختي رسالة: أنا أسكن في روما.", "أرسلت أختي رسالة: أنا أسكن في روما.", "قالت أختي: أنا ساكنة في روما.", "كنت ساكن في روما.", "المقال يقول إني ساكن في روما. أنا زرتها فقط.", "أنا ساكن في مدريد، مو روما.", "قرأت كتابا عن روما.", "احفظ أني أعمل في روما وأسكن في مدريد.", "أنا ساكن في روما، مو صح؟", "ليتني أعيش في روما.", "يا ليتني أسكن في روما.",
     "ساكن في فندق في روما.", "إذا سكنت في روما سأشتري دراجة.", "أنا ساكن في روما، صحيح؟", "انتقلت من روما إلى دبي.", "أنا ساكن في مدريد وأعمل في روما.", "قال «أنا ساكن في روما».", "انتقلت إلى فندق في روما.", "مكتبي في روما.", "أنا وأختي زرنا روما.", "تمنيت أن أعيش في روما.", "كنت أسكن في روما قبل أن أنتقل إلى برلين.", "أختي ساكنة في روما.", "أمي انتقلت إلى روما.", "أتمنى أسكن في روما.", "سافرت إلى روما.",
     "زرت أهلي في روما.", "تقول أختي إن روما بيتي.", "قيل لي إني ساكن في روما.", "عاشت أختي في روما.", "هل أسكن في روما؟", "ترجم: أنا ساكن في روما.", "أنا ساكن في دبي وزرت روما."), ("الكويت", "أنا أعيش في مدينة الكويت."), ("الدوحة", "لو كنت أعيش في الدوحة لزرتهم.", "ليس صحيحا أني ساكن في الدوحة.", "احفظ أني مو ساكن في الدوحة.", "احفظ أني زرت الدوحة.", "احفظ أن أختي تسكن في الدوحة."), ("حولي", "يا ليت أسكن في حولي."),
    ("سلاك", "انتقلت إلى سلاك."), ("روما", "أنا ساكن في روما ولا لا؟", "أنا ساكن في روما ولا وين؟", "تقولون إني ساكن في روما من وين جبتوها؟", "أنا ساكن في روما حسب الملف من متى؟", "أنا ساكن في روما يقولون؟", "أنا ساكن في روما، يقولون؟", "أسكن في روما أحسن لي؟", "أخوي ساكن في روما يوصلون له؟", "لو أسكن في روما يوصلون لي؟", "المطعم في روما يوصلون؟", "أسكن في روما في فندق؟", "وين أسكن في روما أكو مناطق هادية؟", "أنا ساكن في روما منو خبرك؟", "بعنا بيتنا في روما.", "أنا بسكن في روما السنة الجاية.", "I live in Rome when I'm working there?"),
]


def _link(said, city, **kwargs):
    return _call("memory_link_entities", user_said=said, subject="User", predicate="home_city",
                 object=city, predicate_type="functional", **kwargs)


@pytest.mark.parametrize("route", ["extract", "link"])
@pytest.mark.parametrize("said,city,held", [
    (said, city, held) for held, table in [(True, HOMES), (False, NOT_HOMES)] for city, *examples in table for said in examples
])
def test_home_in_own_words(mem, route, said, city, held):
    if route == "extract":
        _deep_pass(mem, said, _users(city), ["page"])
    else:
        with outside_text_scope(said, inherited={"read": True}):
            out = _link(said, city)
        if not held:
            assert "Ask the user" in out and "only the page" not in out, out
        if said in {"Remember that I moved to Dubai.", "تذكري أني انتقلت إلى دبي."}:
            assert _current(mem.db)["lives_in"] == (city, "user_explicit")
    assert [v for v, _ in _current(mem.db).values()] == ([city] if held else [])


@pytest.mark.parametrize("route", ["extract", "link"])
@pytest.mark.parametrize("said,city", [
    ("I moved to Dubai last month.", "Dubai"), ("انتقلت إلى دبي الشهر الماضي.", "دبي"),
    ("I just moved to Dubai, which area is best for families?", "Dubai"), ("توني انتقلت لدبي، وين أحسن منطقة للعوايل؟", "دبي"),
    ("I moved back to Kuwait in June.", "Kuwait"), ("نقلت لحولي الأسبوع اللي فات.", "حولي"),
])
def test_move_asks_before_replacing(mem, route, said, city):
    _user_says(mem, "I live in Kuwait City.", turn=1, now=1_770_000_000.0)
    if route == "extract":
        assert _deep_pass(mem, said, _users(city), ["page"]).get("pending_changes") == 1
    else:
        with outside_text_scope(said, inherited={"read": True}):
            out = _link(said, city)
        assert '"asked_the_user": true' in out, out
        assert _waiting(mem) == [city]
    assert _current(mem.db)["lives_in"] == ("Kuwait City", "user_stated")


@pytest.mark.parametrize("route", ["extract", "link"])
@pytest.mark.parametrize("asked,said,city,held", [(asked, *row) for *questions, row in [
    ("Which area do you live in?", "Two gyms:\n- A\n- B\n\nWhere do you live?", "Hi. Where in Kuwait do you live, Sara?", "وين ساكنة بالضبط؟", "أين تسكن حالياً؟", "ما هي المنطقة التي تسكنين فيها؟", "عشان أساعدك أكثر، وين ساكنة يا سارة؟", "وين بيتچ؟", "سؤال سريع: وين ساكنة؟", "وين ساكنة بالضبط، السالمية ولا حولي؟", "What's your home address?", "By the way, where do you live (city or area)?", "Just to confirm, which state or governorate do you live in?", "Would you mind telling me where you live?", "Could you let me know where you live?", "Mind sharing where you live?", "Could you share your address?", "وين عايشين؟", "شنو عنوان بيتج؟", "ما هو عنوانك؟", "في أي محافظة تسكنين؟", "ما اسم المنطقة التي تسكنين فيها؟", "هل يمكن أن تخبرني أين تسكن؟", "تقدرين تقولين لي وين ساكنة؟", "قولي لي وين ساكنة؟", "لأجد لك أقرب فرع، أين تسكن؟", "قبل ما أدور، وين ساكنة؟", "Before I search, where do you live?", ("السالمية", "السالمية", True)), ("Sure! Where do you live, so I can find one nearby?", "**Where is your home?**", ("in Salmiya", "Salmiya", True)), ("تمام! انتي ساكنة وين؟", ("السالمية قطعة ٣", "السالمية", True)), ("أين تسكن؟", ("أنا في السالمية.", "السالمية", True)), ("وين ساكنة؟", ("بالسالمية", "السالمية", True)),
    ("Where do you want to live?", "Where would you live?", "What's the address?", "Where is the house?", "Where are you now, at home?", "What's your home country?", "The form:\nQ1. Name?\nQ2. Where do you live?", "Where is the party?", "What hotel are you living in?", "Where are you based during the trip?", "Which mall do you live closest to?", "Where do you live, and where is the party?", 'The page asks: "Where do you live?" It is the first question.', "The form asks where do you live?", "The first question is: where do you live?", "The form asks:\n\nWhere do you live?", "It asks:\n1. What is your name?\n2. Where do you live?", "Which city are you in?", "عشان أساعد أختك، وين ساكنة؟", "أين تسكن أختك؟", "أخوك وين ساكن؟", "رفيجتك وين ساكنة؟", "الصفحة تسأل: أين تسكن؟", "وين تبين تسكنين؟", "وين ساكنة؟ ووين المطعم؟", ("السالمية", "السالمية", False)),
    ("Where do you live?", ("Salmiya", "Salmiya", False)), ("Where do you live?", ("my sister is in Salmiya", "Salmiya", False)), ("Where do you live?", ("Salmiya Mall", "Salmiya", False)), ("Where do you live?", ("Hawally", "Salmiya", False)), ("وين ساكنة؟", ("أختي بالسالمية", "السالمية", False)), ("وين ساكنة؟", ("مو في السالمية", "السالمية", False)),
] for asked in questions])
def test_a_short_answer_to_where_do_you_live(mem, monkeypatch, route, asked, said, city, held):
    if route == "extract":
        _apply_beliefs_to_v2(_users(city), mem.db, mem.ops, session_id="s1", turn=2, now=1_780_000_000.0, user_text=said, outside=["page"], previous=("hi", asked))
    else:
        messages = [{"role": "user", "content": "hi"}, {"role": "assistant", "content": asked},
                    {"role": "user", "content": said}]
        monkeypatch.setattr("kazma_core.tools.export_session.get_current_session_messages", lambda: messages)
        with outside_text_scope(said, inherited={"read": True}):
            _link(said, city)
    assert [v for v, _ in _current(mem.db).values()] == ([city] if held else [])


@pytest.mark.parametrize("route", ["extract", "link"])
@pytest.mark.parametrize("said, quote, city", [
    ("Remember that I visited Doha.", "I live in Doha.", "Doha"),
    ("احفظ أني زرت الدوحة.", "أنا أسكن في الدوحة.", "الدوحة"),
])
def test_an_attachment_cannot_supply_the_relation(mem, route, said, quote, city):
    from kazma_core.safety.prompt_fence import fence_untrusted

    message = said + "\n" + fence_untrusted(quote, source="file:notes.txt")
    if route == "extract":
        _deep_pass(mem, message, _users(city, "home_city"), None)
    else:
        _link(message, city)
    assert not _current(mem.db)


@pytest.mark.parametrize("subject,expected", [("User", True), ("other", False)])
def test_residence_evidence_uses_the_speakers_fact_kind(monkeypatch, subject, expected):
    from kazma_core.memory import belief_extractor

    evidence = {"subject": subject, "predicate": "home_city", "object": "Doha"}
    monkeypatch.setattr(belief_extractor, "extract_beliefs_heuristic", lambda words: [evidence])
    assert belief_extractor.supports_home("user", "lives_in", "Doha", "My office is in Doha.", outside=True) is expected


@pytest.mark.parametrize("said,city,home", [
    ("Remember that I visited Dublin with my kids in 2019.", "Dublin", "Remember that I live in Dublin."),
    ("تذكري إني زرت دبلن مع عيالي بالصيف.", "دبلن", "تذكر أني ساكن في دبلن."),
])
def test_note_keeps_visit_without_filing_home(mem, said, city, home):
    metadata = {"facts": _users(city, "home_city")}
    with outside_text_scope(said, inherited={"memory": True}):
        out = _call("memory_store", user_said=said, text=said, metadata=metadata)
    assert mem.db.execute("SELECT 1 FROM episodes WHERE user_text=?", (said,)).fetchone(), out
    assert "lives_in" not in _current(mem.db), out
    assert "Home not stored. Ask the user" in out and "#1 lives_in" in out
    with outside_text_scope(home, inherited={"read": True}):
        _call("memory_store", user_said=home, text=home, metadata=metadata)
    assert _current(mem.db)["lives_in"] == (city, "user_explicit")


@pytest.mark.parametrize("said,city", [
    ("Remember that I moved to Lyon, where can I buy a bike?", "Lyon"),
    ("احفظ أنني انتقلت إلى صلالة، أين أجد صيدلية؟", "صلالة"),
])
def test_note_move_asks_from_the_statement(mem, said, city):
    _user_says(mem, "I live in Lisbon.", turn=1, now=1_770_000_000.0)
    with outside_text_scope(said, inherited={"read": True}):
        out = _call("memory_store", user_said=said, text=said, metadata={"predicate": "home", "object": city})
    assert _current(mem.db)["lives_in"] == ("Lisbon", "user_stated")
    assert _waiting(mem) == [city], out
    assert "waiting for the user to confirm" in out


def test_shared_admin_checks_only_the_askers_home(mem, monkeypatch):
    from kazma_core.memory.speakers import Member, Room

    room = Room("shared", True, {"a": Member("a", "Sam"), "b": Member("b", "Dana")})
    monkeypatch.setattr("kazma_core.agent.tool_builtins.memory._speakers_here", lambda tenant: (room, "a"))
    said = "Remember that Dana lives in Milan."
    with outside_text_scope(said, inherited={"read": True}):
        for subject in ("Dana", "user", "Sam"):
            _call("memory_admin", action="link", user_said=said, subject=subject, predicate="lives_in", object="Milan")
    rows = mem.db.execute("SELECT subject, object, extraction_method FROM beliefs WHERE predicate='lives_in'")
    assert list(map(tuple, rows)) == [(room.entry_for("b"), "Milan", "member_stated")]


def test_tool_result_cannot_make_a_delivery_address_home(mem):
    from kazma_core.safety.prompt_fence import fence_untrusted

    said = "The delivery address is Jabriya, street 17."
    out = _link(said, "Jabriya", mail=fence_untrusted("I live in Jabriya.", source="email"))
    assert "Ask the user" in out and not _current(mem.db)
    _link(said, "Jabriya")  # no outside text, as before
    assert _current(mem.db)["lives_in"] == ("Jabriya", "agent_asserted")


def test_merge_cannot_change_the_users_home_from_a_visit(mem):
    _link("Remember that I live in Salwa.", "Salwa")
    _call("memory_link_entities", subject="office", predicate="located_in", object="Munich")
    said = "I visited Munich in May."
    with outside_text_scope(said, inherited={"read": True}):
        out = _call("memory_merge_entities", user_said=said, source_id="Salwa", target_id="Munich")
    assert _current(mem.db)["lives_in"] == ("Salwa", "user_explicit"), out
    assert "Ask the user" in out


def test_merged_name_cannot_supply_a_home(mem):
    _call("memory_link_entities", subject="user", predicate="knows", object="sam")
    assert '"ok": true' in _call("memory_admin", action="merge", id="sam", target="user")
    said = "I visited Munich in May."
    with outside_text_scope(said, inherited={"read": True}):
        out = _call("memory_link_entities", user_said=said, subject="sam", predicate="lives_in", object="Munich")
    assert "lives_in" not in _current(mem.db), out
    assert "Ask the user" in out


@pytest.mark.parametrize("said,note,city", [
    ("Remember that I live in Salmiya.", "User lives in Salmiya.", "Salmiya"),
    ("Remember I moved to Lyon", "Home: Lyon", "Lyon"),
    ("تذكر أني ساكن في السالمية", "المستخدم يسكن في السالمية", "السالمية"),
])
def test_a_note_in_kazmas_words_keeps_the_home_the_user_gave(mem, said, note, city):
    with outside_text_scope(said, inherited={"read": True}):
        out = _call("memory_store", user_said=said, text=note, metadata={"facts": _users(city)})
    assert _current(mem.db)["lives_in"] == (city, "user_explicit"), out
    assert "not stored" not in out


@pytest.mark.parametrize("route", ["extract", "link"])
@pytest.mark.parametrize("name,kept,said,visit", [
    ("NYC", "New York City", "I live in NYC.", "I visited NYC in May."),
    ("صلاله", "صلالة", "أنا ساكن في صلاله", "زرت صلاله في مايو"),
])
def test_a_home_said_by_a_joined_name(mem, route, name, kept, said, visit):
    """A name the user joined to another stays theirs to say, for the tool as for the reader."""
    for place in (name, kept):
        _call("memory_link_entities", subject="office", predicate="near", object=place)
    assert '"ok": true' in _call("memory_merge_entities", source_id=name, target_id=kept)
    for words in (visit, said):
        assert "lives_in" not in _current(mem.db)
        if route == "extract":
            _deep_pass(mem, words, _users(name), ["page"])
        else:
            with outside_text_scope(words, inherited={"read": True}):
                _link(words, name)
    assert _current(mem.db)["lives_in"][0] == kept


@pytest.mark.parametrize("first,answer,city", [
    ("I'm in Salmiya, that's my home.", "I live in Salmiya.", "Salmiya"),
    ("أسكن في مدينة صلالة منذ سنتين.", "أسكن في صلالة.", "صلالة"),
])
def test_a_refused_home_asks_for_an_answer_that_is_stored(mem, first, answer, city):
    with outside_text_scope(first, inherited={"read": True}):
        out = _link(first, city)
    # "Salmiya" or "yes" alone would be refused and asked again.
    assert "Ask the user" in out and "full sentence" in out
    with outside_text_scope(answer, inherited={"read": True}):
        _link(answer, city)
    assert _current(mem.db)["lives_in"][0] == city


def test_a_refused_join_names_the_way_that_works(mem):
    _link("Remember that I live in Salwa.", "Salwa")
    for subject, place in (("office", "Salwa area"), ("boss", "Dana T"), ("fan", "Dana")):
        _call("memory_link_entities", subject=subject, predicate="near", object=place)
    said = "I live in Salwa."
    with outside_text_scope(said, inherited={"read": True}):
        out = _call("memory_merge_entities", user_said=said, source_id="Salwa", target_id="Salwa area")
        other = _call("memory_merge_entities", user_said=said, source_id="Dana T", target_id="Dana")
    assert "Memory page" in out and "where they live" not in out
    assert _current(mem.db)["lives_in"] == ("Salwa", "user_explicit")
    assert '"ok": true' in other


def test_joining_a_person_cannot_bring_the_user_a_home(mem):
    for subject, place in (("trip", "Munich"), ("office", "Salwa area")):
        _call("memory_link_entities", subject=subject, predicate="lives_in", object=place)
    _link("Remember that I live in Salwa.", "Salwa")
    said = "I visited Munich in May."
    with outside_text_scope(said, inherited={"read": True}):
        out = _call("memory_merge_entities", user_said=said, source_id="trip", target_id="user")
    assert "Not joined" in out and _current(mem.db)["lives_in"][0] == "Salwa"
    # Without outside text a join of the home works as before.
    assert '"ok": true' in _call("memory_merge_entities", user_said=said, source_id="Salwa", target_id="Salwa area")
    assert mem.db.execute("SELECT object FROM beliefs WHERE subject='user' AND predicate='lives_in' "
                          "AND valid_until IS NULL").fetchone()[0] == "Salwa area"
