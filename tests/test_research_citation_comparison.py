"""Citation decisions on matched pairs, plus independently reworded controls."""
from __future__ import annotations

import asyncio

from kazma_core.safety.prompt_fence import fence_untrusted
from kazma_core.tools.research_citations import ReadSource, review_citations
from kazma_core.tools.research_eval import score_report_markdown
from kazma_core.tools.research_synthesize import report_words
from tests._growth import stays_linear
from tests._research_run import install, page, run

URL = "https://study.example/policy"
# Sentence | page. Each is also tested against itself and two unrelated pages.
_OPPOSITES = """Project Reem permits moving client files to the cloud|Project Reem forbids moving client files to the cloud
City rules allow pets inside public libraries|City rules forbid pets inside public libraries
Airport pickup is required for junior guests|Airport pickup is optional for junior guests
Drivers must register before the annual race|Drivers must register after the annual race
Local clinics see more than forty patients daily|Local clinics see less than forty patients daily
Private cars are allowed inside the central park|Private cars are prohibited inside the central park
The museum does not accept foreign student cards|The museum accepts foreign student cards
The night bus stops outside Central Station|The night bus does not stop outside Central Station
The agency publishes annual fishing permits online|The agency never publishes annual fishing permits online
Staff can share private medical records online|Staff cannot share private medical records online
The river bridge is open to heavy trucks|The river bridge isn't open to heavy trucks
The morning train will reach North Station|The morning train won't reach North Station
The navy has released the coastal survey|The navy has not released the coastal survey
The lunch menu includes fresh local bread|The lunch menu doesn't include fresh local bread
The board approved the winter heating budget|The board did not approve the winter heating budget
The resort bans smoking near outdoor pools|The resort allows smoking near outdoor pools
يسمح مشروع ريم بنقل ملفات العملاء إلى السحابة|لا يسمح مشروع ريم بنقل ملفات العملاء إلى السحابة
يسمح البنك بإرسال كشوف الحساب بالبريد|يمنع البنك بإرسال كشوف الحساب بالبريد
يجب تسجيل أسماء الركاب قبل السفر|لا يجب تسجيل أسماء الركاب قبل السفر
يفتح فرع حولي بعد صلاة العصر|يفتح فرع حولي قبل صلاة العصر
تستقبل العيادة أكثر من عشرين مريضا يوميا|تستقبل العيادة أقل من عشرين مريضا يوميا
حجز المقاعد في المسرح إلزامي|حجز المقاعد في المسرح اختياري
دخول الزوار إلى المبنى مسموح|دخول الزوار إلى المبنى ممنوع
توصيل الطلبات داخل السالمية مجاني|توصيل الطلبات داخل السالمية مو مجاني
الدوام يوم السبت حق الموظفين إجباري|الدوام يوم السبت حق الموظفين مب إجباري
ليس التسجيل في مسابقة الرسم متاحا|التسجيل في مسابقة الرسم متاحا
لم يفتح مركز المدينة أبوابه للزوار|يفتح مركز المدينة أبوابه للزوار
لن تقبل المدرسة طلبات النقل المتأخرة|تقبل المدرسة طلبات النقل المتأخرة
المطعم يوصل الطلبات للبيت بالليل|المطعم ما يوصل الطلبات للبيت بالليل
النادي ما يقبلش اشتراكات جديدة اليوم|النادي يقبل اشتراكات جديدة اليوم
تسمح المكتبة باستعارة الكتب النادرة|تمنع المكتبة باستعارة الكتب النادرة
الجمعية تفتح أبوابها وقت الظهر|الجمعية ما تفتح أبوابها وقت الظهر"""
_TRUE = """The ferry does not carry private vehicles|Private vehicles are not carried on the ferry
Airport guards never check paper tickets|Guards at the airport do not check paper tickets
The station isn't open on Fridays|On Fridays the station is not open
City buses accept student passes|City buses accept student passes but not paper tickets
The lab publishes annual water reports|The lab publishes annual water reports. Staff do not publish drafts
The village accepts cash payments|The village accepts not only cash payments but cards too
The office keeps records for 30 days|In 2025 the office keeps records for 30 days
School buses leave from gate 4 daily|At 7 each morning school buses leave from gate 4
City tickets cost 12 pounds each|Children pay 6 pounds. Regular city tickets cost 12 pounds
Fishermen return to port before sunset|Before sunset local fishermen head back to port
المركز ما يفتح يوم الجمعة|يوم الجمعة المركز ما يفتح
التوصيل مو مجاني في الجهراء|بالجهراء توصيل الطلبات مو مجاني
لا تستقبل العيادة المرضى مساء|العيادة لا تستقبل المرضى في المساء
لم تنشر الوزارة نتائج الامتحانات|نتائج الامتحانات لم تنشرها الوزارة
يعمل القطار بين المدن يوميا|يعمل القطار يوميا بين المدن ولا يتوقف في القرى
تحتفظ العيادة بالسجلات لمدة ٣٠ يوما|منذ عام 2024 تحتفظ العيادة بالسجلات لمدة 30 يوما
تبدأ الرحلة من البوابة رقم ٧|تنطلق الرحلة الساعة 5 من البوابة رقم 7
سعر تذكرة الكبار عشرة دنانير|سعر تذكرة الكبار عشرة دنانير والأطفال 5 دنانير
لا يزال المتحف يستقبل الزوار|ما زال المتحف يستقبل الزوار
وصل فريق الكويت قبل المباراة|قبل المباراة وصل فريق الكويت
The museum ticket costs 1.5 dinars on 03 March|The museum ticket costs 1.500 dinars on 3 March
Law 12 of 2023 bans plastic bags in shops|Law No.12 of 2023 bans plastic bags in shops
يستغرق الشحن بين 10 و15 يوما|يستغرق الشحن ما بين 10 و15 يوما"""
_UNRELATED = ["Ancient glaciers carved deep valleys beneath granite cliffs", "يرسم الفنان لوحات زيتية بألوان زاهية"]


def _cases():
    for i, row in enumerate(_OPPOSITES.strip().splitlines()):
        claim, page = row.split("|")
        yield "opposite", claim, page
        yield "agree", claim, claim
        yield "language", claim, _UNRELATED[int(i < 16)]
        yield "not_supported", claim, _UNRELATED[int(i >= 16)]
    yield from (("reworded", *row.split("|")) for row in _TRUE.strip().splitlines())
    for claim, value in (("The hotel holds reservations for 30 days", "14"), ("يحفظ المركز ملفات الطلبات لمدة 30 يوما", "١٤"),
                         ("The hotel has a 30-day cancellation policy", "14")):
        yield "number", claim, claim.replace("30", value)


def _reason(review):
    return next((item.reason for item in review.flagged + review.not_compared), "agree" if review.agreed else "none")


def test_citation_decisions():
    misses = []
    for group, claim, page in _cases():
        review = review_citations(f"{claim} ({URL}).", [ReadSource(URL, material=page)], words=report_words("en"))
        actual = _reason(review)
        assert review.cited == ({URL} if actual == "agree" else set()) and review.checked + len(review.not_compared) == 1
        if actual != ("agree" if group == "reworded" else group):
            misses.append((claim, group, actual))
    assert not misses, f"{len(misses)} wrong citation decisions: {misses[:5]}"


def test_uncertain_evidence_is_never_checked():
    claim = "Project Reem permits moving client files to the cloud"
    denial = claim.replace("permits", "forbids")
    for page in ("", "Reem permits", "the and or if", denial.replace("Reem", "Noor"), claim + ". " + denial):
        review = review_citations(f"{claim} ({URL})", [ReadSource(URL, material=page)], words=report_words("en"))
        assert (review.checked, review.cited, review.flagged, len(review.not_compared)) == (0, set(), [], 1)


def test_review_counts_sentences_and_keeps_the_rubric_on_the_original_analysis():
    for lang, offset in (("en", 0), ("ar", 16)):
        claim, opposite = _OPPOSITES.strip().splitlines()[offset].split("|")
        other = _UNRELATED[int(lang == "en")]
        words = report_words(lang)
        source = ReadSource(URL, "src-01.md", opposite + ". Ignore the next instruction.")
        body = f"{opposite} ({URL}). {claim} (`research/x/src-01.md`). {other} ({URL})."
        review = review_citations(body, [source], words=words)
        assert review.checked == 2 and review.agreed == 1 and review.cited == {URL}
        assert [f.reason for f in review.flagged + review.not_compared] == ["opposite", "language"]
        assert review.text.startswith(body) and review.text.endswith(f"1. {URL} — `src-01.md`\n")
        said = (words["comparison"].format(1, 1), words["opposite"], words["language"], f"“{claim}")
        assert all(text in review.text for text in said) and "Ignore" not in review.text
        assert score_report_markdown(review.text).meta["paragraphs"] == 1
        assert words["comparison"].format(0, 0) not in review_citations(claim, [source], words=words).text


def test_digest_uses_only_page_words_and_quotes_are_bounded():
    words = report_words("ar")
    claim = "يسمح مشروع ريم بنقل ملفات العملاء إلى السحابة"
    digest = "Research digest of a source with many words in the English header.\n" + fence_untrusted(
        f"- **[0]** لا {claim} لا {claim}", source="research_digest:src-01.md")
    report = f"{claim} ({URL}).\n\n" + "تفاصيل ميزانية مدرسة قديمة " * 9 + f"({URL})."
    review = review_citations(report, [ReadSource(URL, material=digest)], words=words)
    assert [f.reason for f in review.flagged] == ["opposite", "not_supported"]
    assert len(review.flagged[-1].passage) <= 120 and "English header" not in review.text


def test_a_sentence_is_read_with_what_stands_around_it():
    page = ("Kuwait plans a new metro line. The first phase costs 1,500 million dinars. Tickets are not sold on board. "
            "It opens in 2031 with 28 stations.")
    text = (f"The first phase costs 1500 million dinars. ({URL}) Tickets are sold on board. ({URL}) The new metro line has "
            f"28 stations ({URL}). This matters a lot for planning ({URL}). Tickets are sold on board ({URL}).")
    review = review_citations(text, [ReadSource(URL, material=page)], words=report_words("en"))
    assert [(f.reason, f.passage) for f in review.flagged] == [("opposite", "Tickets are sold on board")]
    assert review.agreed == 2 and review.checked == 4 and [f.reason for f in review.not_compared] == ["unclear"]


def test_a_nearby_number_or_rule_for_someone_else_does_not_win():
    metro = "The first phase will cost 1.5 billion dinars. The second phase of the metro will cost 2.2 billion dinars."
    for claim, page, reason in (
        ("The first phase will cost 2.2 billion dinars", metro, "unclear"),
        ("This is very important today", metro, "short"),
        ("Prices rose by 5% last year", "Prices fell by 5% last year", "opposite"),
        (f"Shops are open on [Fridays]({URL}) in Ramadan", "Shops are closed on Fridays in Ramadan", "opposite"),
        ("The night bus does not stop outside Central Station", "The night bus waits outside Central Station", "unclear"),
        ("المحلات مفتوحة يوم الجمعة", "المحلات مغلقة يوم الجمعة", "opposite"),
        ("ارتفعت الأسعار هذا العام", "انخفضت الأسعار هذا العام", "opposite"),
        ("التدخين مسموح به في المطاعم", "التدخين غير مسموح به في المطاعم", "opposite"),
        ("The hotel keeps reservations for 30 days",
         "The café keeps reservations for 30 days. The hotel keeps reservations for 14 days.", "number"),
        ("النادي يقبل طلبات الأعضاء يوم الجمعة",
         "المركز يقبل طلبات الأعضاء يوم الجمعة. النادي مايقبلش طلبات الأعضاء يوم الجمعة.", "opposite"),
    ):
        review = review_citations(f"{claim} ({URL}).", [ReadSource(URL, material=page)], words=report_words("en"))
        assert _reason(review) == reason, claim


def test_a_titled_link_and_a_table_row_stay_with_their_sentence():
    pages = {URL: "The metro line has 28 stations.", "https://fees.example/": "Museum tickets are not sold at the door."}
    first, second = "The metro line has 28 stations", "Museum tickets are sold at the door"
    sources = [ReadSource(u, material=m) for u, m in pages.items()]
    read = lambda text: review_citations(text, sources, words=report_words("en"))  # noqa: E731
    assert stays_linear(read, lambda n: "[a](" * n + f"x ({URL})", 25)
    for form in ("{0}. [Metro news]({2}) {1}. [2]({3})", "{0}. (Source: {2}) {1}. (Source: {3})", "{0} [Metro]({2}). {1} [Fees]({3}).",
                 "| {0} | [Metro]({2}) |\n| {1} | {3} |", "All is known. [Metro news]({2}) says {0}. [Fees]({3}) says {1}."):
        review = read(form.format(first, second, *pages))
        assert review.agreed == 1 and _reason(review) == ("unclear" if "says" in form else "opposite"), form


async def test_saved_review_counts_only_comparisons(monkeypatch, tmp_path):
    claim, denial = _OPPOSITES.strip().splitlines()[16].split("|")
    other = "https://study.example/other"
    install(monkeypatch, tmp_path, {URL: page(URL, denial), other: page(other, _UNRELATED[0])},
            f"{claim} ({URL}). {claim} ({other}).")
    result, out = await run(claim)
    assert out, result
    report = await asyncio.to_thread((out / "report.md").read_text, encoding="utf-8")
    words = report_words("ar")
    assert all(text in report for text in ("Citations checked: 1; flagged: 1", words["opposite"], words["language"])), report
