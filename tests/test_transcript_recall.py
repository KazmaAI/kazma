"""Transcript recall fallback — search past chat sessions when memory is empty.

Born from the 2026-08-27 "green names" incident: facts living only in old
chat transcripts are invisible to V2 recall, so the supervisor hand-wrote SQL
against chat_sessions.db for 21 iterations. These tests pin the searcher, the
kill-switch, the prompt-fenced block, and the supervisor wiring.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from kazma_core.memory.transcript_recall import (
    format_transcript_block,
    search_transcripts,
    transcript_fallback_enabled,
)

_DDL = """
CREATE TABLE IF NOT EXISTS sessions (
    tenant_id TEXT,
    session_id TEXT,
    messages TEXT,
    created_at TEXT,
    total_cost REAL,
    total_tokens INTEGER,
    thread_id TEXT,
    updated_at TEXT DEFAULT '',
    title TEXT DEFAULT '',
    archived INTEGER DEFAULT 0,
    pinned INTEGER DEFAULT 0,
    PRIMARY KEY (tenant_id, session_id)
);
"""


@pytest.fixture()
def sessions_db(tmp_path: Path) -> Path:
    db = tmp_path / "chat_sessions.db"
    conn = sqlite3.connect(db)
    conn.executescript(_DDL)
    rows = [
        # The "green names" session the incident was about.
        ("default", "s-green", "thread-green", "HypertFit green names",
         '[{"role":"user","content":"list the green names for HypertFit"},{"role":"assistant","content":"Green (4/4): aiform.ai, aiphysique.ai, aistrength.ai, workoutai.ai — 3/4: burnai, aivital"}]',
         "2026-08-20T10:00:00"),
        # Decoy: matches a term but not the intent.
        ("default", "s-decoy", "thread-decoy", "workout notes",
         '[{"role":"user","content":"general workoutai routine tips"}]',
         "2026-08-25T09:00:00"),
        # Arabic transcript.
        ("default", "s-ar", "thread-ar", "أسماء التطبيق",
         '[{"role":"user","content":"ما هي الأسماء الخضراء المتاحة لكاظمه"},{"role":"assistant","content":"الأسماء الخضراء: كوثرفت، سخرقت"}]',
         "2026-08-26T12:00:00"),
        # Different tenant — must never leak.
        ("other", "s-other", "thread-other", "HypertFit green names",
         '[{"role":"user","content":"green names here"}]',
         "2026-08-27T08:00:00"),
    ]
    for tenant, sid, tid, title, messages, created in rows:
        conn.execute(
            "INSERT INTO sessions (tenant_id, session_id, thread_id, title, messages, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (tenant, sid, tid, title, messages, created),
        )
    conn.commit()
    conn.close()
    return db


def test_finds_green_names_session_and_ranks_title_match_first(sessions_db: Path) -> None:
    hits = search_transcripts(
        "list me every available green name for my HypertFit app",
        db_path=sessions_db,
    )
    assert hits, "expected at least one hit"
    top = hits[0]
    assert top["session_id"] == "s-green"
    assert "HypertFit" in top["matched"] or "green" in top["matched"]
    assert "aiform.ai" in top["snippet"]
    # decoy ranks below the title-matching session
    ids = [h["session_id"] for h in hits]
    if "s-decoy" in ids:
        assert ids.index("s-decoy") > ids.index("s-green")


def test_arabic_terms_match(sessions_db: Path) -> None:
    hits = search_transcripts("الأسماء الخضراء المتاحة", db_path=sessions_db)
    assert hits and hits[0]["session_id"] == "s-ar"


def test_excludes_current_session_and_missing_db(tmp_path: Path, sessions_db: Path) -> None:
    hits = search_transcripts(
        "HypertFit green names", db_path=sessions_db, exclude_session_id="s-green"
    )
    assert all(h["session_id"] != "s-green" for h in hits)
    # Missing store → quiet no-op
    assert search_transcripts("anything", db_path=tmp_path / "nope.db") == []


def test_another_tenants_sessions_never_leak(sessions_db: Path) -> None:
    """The fixture's other-tenant row said "must never leak" and nothing
    checked it: until 2026-09-26 the search had no tenant filter at all."""
    hits = search_transcripts("HypertFit green names", db_path=sessions_db)
    assert hits and "s-other" not in {h["session_id"] for h in hits}
    theirs = search_transcripts("HypertFit green names", db_path=sessions_db, tenant_id="other")
    assert [h["session_id"] for h in theirs] == ["s-other"]


def test_no_hits_for_unrelated_query(sessions_db: Path) -> None:
    assert search_transcripts("zebra quantum umbrella", db_path=sessions_db) == []


def _add_session(db: Path, sid: str, title: str, text: str) -> None:
    conn = sqlite3.connect(db)
    conn.execute(
        "INSERT INTO sessions (tenant_id, session_id, thread_id, title, messages, created_at) "
        "VALUES ('default', ?, ?, ?, ?, '2026-09-01T00:00:00')",
        (sid, f"thread-{sid}", title, f'[{{"role":"user","content":"{text}"}}]'),
    )
    conn.commit()
    conn.close()


def test_a_hit_holds_most_of_the_question_as_whole_words(sessions_db: Path) -> None:
    """Since the relevance floor this runs for every question memory cannot
    answer, so one shared word is not enough: "shoe size" is not answered by
    a coffee filter's size, and "out" is not in "about"."""
    _add_session(sessions_db, "s-filter", "coffee kit", "the filter size is 4")
    _add_session(sessions_db, "s-about", "notes", "I told you about the passport renewal")
    assert search_transcripts("What's my shoe size?", db_path=sessions_db) == []
    assert search_transcripts("does my passport run out", db_path=sessions_db) == []
    # Controls: the same sessions ARE found once the question is about them.
    assert [h["session_id"] for h in search_transcripts("filter size", db_path=sessions_db)] == [
        "s-filter"]
    assert "s-about" in {
        h["session_id"] for h in search_transcripts("passport renewal", db_path=sessions_db)}


def test_the_excerpt_starts_near_the_whole_word(sessions_db: Path) -> None:
    _add_session(sessions_db, "both", "", "Alice " * 500 + "Ali called")
    [hit] = search_transcripts("Ali", db_path=sessions_db)
    assert "Ali called" in hit["snippet"]


# Each row is question word / chat text. A leading ! means no hit.
_REPORTED = """
book/I booked the flight|travel/we travelled to Oman|travel/I am travelling tomorrow
paint/the painter came|paint/painting the wall|renew/I renewed the passport
invest/my investment grew|manage/the manager called
سافر/سافرت دبي امس|سافر/سافرنا مع الأهل|اشترى/اشتريت سيارة|حجز/حجزت الطيارة
متحف/زرنا متحفين|موعد/موعدنا باجر|دكتور/الدكتورة قالت|مدرس/المدرسين
مهندس/المهندسين وصلوا|كتاب/كتابين|بيت/بيتنا قديم|بيت/بيتهم بعيد|جواز/جوازات السفر
مطعم/مطعمهم حلو|مشروع/مشروعك وين وصل|صديق/صديقتي سارة|طبخ/طبخت مجبوس|درس/درست في لندن
!Ali/Alice called|!car/the carpet is red|!size/sizeable number|!علي/علياء جارتنا
!علي/هذي مسؤولية عليه|!نور/نورا وصلت|حساسية/حساسيتي من المكسرات|شركة/شركتهم كبيرة
"""

# Forms and other words that a rule once took wrongly.
_STRICT = """
!Ali/Alice is here|Ali/Ali called|!Ali/Alis|Ali/ALI!|علي/علي وصل|علي/وعلي بعد|!علي/هذي مسؤولية عليها
علي/كتبت لعلي|!علي/على الطاولة|علي/مريت بعلي|!علي/عليي|علي/فعلي هنا|!علي/بعلياء|علي/كعلي|!من هو عمر/عمري
من هو عمر/وعمر|!عمر/عمراني|عمر/عمري عشرين|!سارة/سارتي|سارة/لسارة|size/the size is right|!size/siz
size/sizing a ring|!cities/cit|cities/the city centre|!boxes/boxer|boxes/a box of dates|!agree/agreeable
agree/we agreed|!dye/dyedness|dye/she dyed the shirt|!argue/arguable|argue/two arguments|!James/Jame
James/James called|!كتب/مكتبة|كتب/كتبا رسالة|!كتب/كتبتنيها|كتب/كتبتها|!car/carpet|car/two cars|!cars/cart
cars/the car's door|!car's/carbon|car's/a car|!سيارتي/سياراتهممم|سيارتي/اشتريت سيارة أمس|!سيارتي/سياراتيوم
سيارتي/سيارات|!سيارة/سيارتهممم|سيارة/هذي سيارتي الزرقاء|!سيارة/سيارت|سيارة/سيارته|!سيارته/سيار|سيارته/وبالسّيارة
!سيارتنا/السياراتية|سيارتنا/سيارة|سيارتنا/السيارات|!سيارة/سيارتيان|سيارة/سيارتنا|!متحف/متحفز|متحف/لمتحف
متحف/متحفان|!متحفان/متحفز|متحفان/المتحف|!سيارتين/سيار|سيارتين/السيارات|!المهندسون/مهندسةة|المهندسون/مهندس
!انتبه/انتبهتلكمتر|انتبه/انتبهت للباب|!Where is Mark?/the marks|Where is Mark?/Mark called
!من هو سعيد/سعيدة بالعمل|من هو سعيد/لسعيد|!من هي نور/نورنا|من هي نور/ونور|!Who is Mark?/marks
Who is Mark?/Mark arrived|!mark/market|mark/marks on the wall|!من هي سارة/سارتنا|من هي سارة/سارة
!سيارة/السياراتية|سيارة/السيارات|!شركة/شركتانها|شركة/شركتج|!دفع/دفعاتيوم|دفع/دفعتوها|!كرة/بكرة|كرة/بالكرة
!office rent/oﬃcer rent|office rent/oﬃce rent|!Ali red car/Alice red carpet|Ali red car/red cars
!سيارة زرقاء/سيارتي وسيارته|سيارة زرقاء/سيارته زرقاء
"""

# Words built from the one that is asked, places, and words that only look like it.
_BUILT = """
account/my accountant called|act/the actor was good|connect/the connection dropped|direct/ask for directions
direct/the director called|electric/the electricity bill|electric/an electrician came
friend/a friendship of ten years|friend/she is friendly|health/I eat healthy|install/the installation failed
kuwait/a Kuwaiti dish|music/a musician played|photograph/photography course|present/my presentation is on Monday
rain/a rainy day|recommend/your recommendation|sleep/sleepy all day|visit/visitors arrived|كويت/بنت كويتية
كويت/الكويتيين فازوا|موظف/موظفينا وصلوا|give/I was given a gift|India/an Indian film|deliver/two deliveries
باكستان/مطعم باكستاني|شهر/دفعة شهرية|جاب/جابتلي هدية|الهند/مطعم هندي|count/counted twice|fare/bus fares
studies/two studies|batteries/a flat battery|officers/the officers left|!corn/the corner shop
!count/two counties|!office/the officers left|!import/an important call|!Emil/Emily called|!بحر/البحرين حلوة
!امين/امينة وصلت|!جميل/جميلة وصلت|!هند/خادمة هندية|!صباح/الصباحية بعيدة|!عمل/العملية نجحت|!عام/عاملة يديدة
!رياض/رحلة رياضية|!Hana/Hanan called|!port/a portion of rice
!tax/the taxi is late|بدرية/بدريات وصلوا|تلفزيون/تلفزيونات قديمة
"""

# Thirty verbs then thirty other words per language, including 6 + 9 misses.
_ENGLISH = """
stop/the train stopped|plan/we are planning a trip|run/two runners finished
shop/she shops here|swim/he is swimming|walk/we walked home
try/she tried again|study/he studies maths|carry/I carried the bags
move/we moved yesterday|write/she is writing|drive/the drivers arrived
pay/two payments due|agree/the agreement expired|develop/new developments today
teach/the teacher called|wash/he washes dishes|fix/they fixed it
mark/I marked the page|save/saving for college|cook/he cooks dinner
cycle/we cycled home|play/three players left|train/training ends today
!read/the bread is fresh|!park/the parkway is closed|!run/the runway is wet
!plan/the planet is blue|!post/a postcard arrived|!work/the workshop opens
box/two boxes left|city/three cities nearby|class/our classes ended
child/the child's hat|dog/the dog’s collar|week/four weeks ago
ticket/no tickets left|party/birthday parties|baby/both babies slept
glass/the glasses broke|bus/two buses came|key/the keys are here
large/the larger room|cold/the coldest day|big/our biggest sale
happy/the happiest day|desk/my desk broke|rent/the rent is due
phone/phone's battery|school/three schools closed|friend/my friends came
!Sam/Samuel arrived|!Ann/Anna phoned|!cat/a catalog arrived
!bed/the bedroom light|!rain/the rainbow faded|!tea/the team won
!sun/a sunny day|!pen/the pencil broke|!art/the article is long
"""
_ARABIC = """
كتب/كتبت تقريرا|دفع/دفعنا الفاتورة|لعب/لعبوا بالحديقة
فتح/فتحتها أمس|طلب/طلبتو العشا|شرب/شربت القهوة
وصل/وصلنا البيت|ساعد/ساعدني بالواجب|قابل/قابلتهم أمس
ركض/ركضت بالحديقة|حفظ/حفظتها كلها|نقل/نقلنا العفش
يعمل/يعملون هنا|تدرس/تدرسين اليوم|يسافر/يسافران معا
اشترى/اشترينا هدية|حضر/حضرتما الحفل|غسل/غسلوا السيارة
اتصل/اتصلتم أمس|سكن/سكنوا هنا|يكتب/يكتبون الدرس
سمع/سمعتك عدل|تسوق/تسوقين بروحج|زار/زارونا البارحة
!كتب/المكتبة قريبة|!دخل/الدخلاء هربوا|!حجز/الحاجز مفتوح
!لعب/الملعب كبير|!سافر/المسافر وصل|!درس/المدرسة بعيدة
قلم/هذا قلمي|دفتر/دفترك وين|مكتب/مكتبكم يديد
غرفة/غرفتنا كبيرة|جامعة/جامعات الكويت|طائرة/طائرتان وصلتا
باحث/الباحثون هنا|معلم/معلمتان في الصف|طالب/الطالبات حضروا
تذكرة/تذكرتين للسينما|محطة/محطتنا التالية|حديقة/بالحديقة
سعيد/أنا سعيدة اليوم|نور/نورهم خافت|صورة/صورتها حلوة
مدرسة/مدرستهم بعيدة|هاتف/هاتفهما مغلق|عنوان/عنوانكن هنا
سيارات/هذي سيارة جديدة|جهاز/جهازين للبيت|راتب/راتبها نزل
!سامي/سامية وصلت|!حمد/حمدان اتصل|!ريم/ريما زارتنا
!بحر/البحرية وصلت|!قلم/المقلمة ضاعت|!مطار/مطاردة طويلة
!باب/البابا وصل|!كرة/بكرة نطلع|!سوق/التسويق مهم
"""


def test_everyday_chat_words(sessions_db: Path) -> None:
    failures = []
    for group, size in ((_REPORTED, 34), (_STRICT, 97), (_BUILT, 52), (_ENGLISH, 60), (_ARABIC, 60)):
        pairs = group.strip().replace("\n", "|").split("|")
        assert len(pairs) == size
        for pair in pairs:
            word, text = pair.removeprefix("!").split("/")
            _add_session(sessions_db, pair, "", text)
            hits = search_transcripts(word, db_path=sessions_db, limit=400)
            if any(hit["session_id"] == pair for hit in hits) == pair.startswith("!"):
                failures.append(pair)
    assert not failures, failures


def test_a_question_of_stopwords_searches_nothing(sessions_db: Path) -> None:
    assert search_transcripts("what is it that I have", db_path=sessions_db) == []


def test_arabic_words_match_through_the_article(sessions_db: Path) -> None:
    """The transcript says "الأسماء الخضراء"; the question drops the article."""
    hits = search_transcripts("اسماء خضراء", db_path=sessions_db)
    assert hits and hits[0]["session_id"] == "s-ar"


def test_kill_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KAZMA_TRANSCRIPT_RECALL", "0")
    assert transcript_fallback_enabled() is False
    monkeypatch.setenv("KAZMA_TRANSCRIPT_RECALL", "1")
    assert transcript_fallback_enabled() is True
    monkeypatch.delenv("KAZMA_TRANSCRIPT_RECALL")
    assert transcript_fallback_enabled() is True  # default on


def test_block_is_prompt_fenced() -> None:
    block = format_transcript_block(
        [{"title": "HypertFit green names", "created_at": "2026-08-20",
          "matched": ["HypertFit"], "snippet": "Green (4/4): aiform.ai"}]
    )
    assert "kazma:data" in block and "untrusted" in block
    assert "chat_history" in block
    assert "aiform.ai" in block
    assert format_transcript_block([]) == ""


def test_supervisor_wires_the_fallback() -> None:
    src = (
        Path(__file__).resolve().parents[1]
        / "kazma-core" / "kazma_core" / "agent" / "graph_supervisor.py"
    ).read_text(encoding="utf-8")
    assert "from kazma_core.memory.transcript_recall import" in src
    # The switch is a settings read, asked off the loop (AUD-111).
    assert "asyncio.to_thread(transcript_fallback_enabled)" in src
    assert "format_transcript_block(_tx_hits)" in src
    # Only in the recall-empty branch, and suppressed turns skip it too.
    assert "elif not _suppress_recall:" in src
