"""Knowledge preserves significant whitespace and exact matches across a vector gap."""
from __future__ import annotations

import asyncio
import hashlib
from types import SimpleNamespace

import pytest
from kazma_core.stores import knowledge_index as index
from kazma_core.stores import knowledge_ingest as ingest
from kazma_core.web_acquire.document import extract_knowledge_document
from kazma_core.web_acquire.result import FetchResult

from tests import test_crawl_refresh_keeps_the_library_true as crawl

journal = crawl.journal
site = crawl.site
A, B, C = crawl.A, crawl.B, crawl.C
CODE = 'if ready:\n    print("راجع ملف الرواتب")\n    ship()'
PAGE = "# Deployment\n\n" + "Read this example before shipping the release. " * 6 + "\n\n```py\n" + CODE + "\n```"
MOVED = PAGE.replace("    ship", "ship")


def _reading(html):
    return extract_knowledge_document(html).text


@pytest.mark.parametrize("left,right", [
    (_reading(f"<pre>{CODE}</pre>"), _reading(f"<pre>{CODE.replace('    ship', 'ship')}</pre>")),
    ("~~~\n  deploy()\n~~~", "~~~\ndeploy()\n~~~"),
    (_reading("<pre># ```\n  deploy()</pre>"), _reading("<pre># ```\ndeploy()</pre>")),
    (_reading("<table><tr><td>AB</td><td>C D</td></tr></table>"),
     _reading("<table><tr><td>AB C</td><td>D</td></tr></table>")),
    (_reading("<table><tr><td>A</td><td></td><td>B</td></tr></table>"),
     _reading("<table><tr><td>A</td><td>B</td></tr></table>")),
    ("```\nx\n```\nafter", "```\nx\n``` after"),
    ('Use "Reem  Ali" here', 'Use "Reem Ali" here'),
    ("القيمة 'ريم  علي'", "القيمة 'ريم علي'"),
    ("القيمة “ريم  علي”", "القيمة “ريم علي”"),
    ("Run `kazma  ask` now", "Run `kazma ask` now"),
])
def test_structured_whitespace(left, right):
    assert ingest._text_digest(left) != ingest._text_digest(right)


@pytest.mark.parametrize("prose", ["if ready: ship now", "راجع ملف الرواتب", PAGE])
def test_prose_reflow(prose):
    changed = prose.replace(" ", "  \n ", 1)
    assert ingest._text_digest(prose) == ingest._text_digest(changed)


@pytest.mark.parametrize("left,right", [
    (_reading("<table><tr><th>Name</th><th>المنفذ</th></tr><tr><td>Reem</td><td>4601</td></tr></table>"),
     _reading("<table>\n <tr>\n  <th>Name</th>\n  <th> المنفذ\n</th> </tr>\n<tr><td>Reem </td>\n<td>4601</td></tr></table>")),
    ("| A | B |\n| 1 |  2 |", "| A | B |\n| 1 | 2 |"),
    ("Home  |  Docs  |  About", "Home | Docs |\nAbout"),
])
def test_the_spaces_around_a_cell_are_no_change(left, right):
    """The print view of a page writes the same table with other line breaks
    in its source: one page, never a second copy in the library."""
    assert left != right and ingest._text_digest(left) == ingest._text_digest(right)


def _answer(text):
    return lambda url: FetchResult(ok=True, url=url, final_url=url, http_status=200, text=text)


@pytest.mark.parametrize("resume", [False, True])
async def test_old_pages_keep_their_sources_and_versions(journal, site, monkeypatch, resume):
    def legacy(text):
        return hashlib.sha256(" ".join(text.split()).encode()).hexdigest()[:16]

    site.answers[A] = _answer(PAGE)
    site.answers[C] = _answer(PAGE.replace("Read this", "Read   this"))
    with monkeypatch.context() as old:
        old.setattr(ingest, "_text_digest", legacy)
        await crawl._crawl(site, "site", "original")
        before = await asyncio.to_thread(site.store.active_chunk_ids, "docs")
        if resume:
            await crawl._stop_before("refresh", B, kind="refresh")
    site.answers[B] = _answer(MOVED)
    result = await crawl._resume("refresh") if resume else await crawl._crawl(site, "refresh", "refresh")
    outcomes = crawl._outcomes(result)
    assert outcomes[A][0] == "unchanged"
    assert outcomes[B][0] == "ingested"
    assert outcomes[C] == ("excluded", "duplicate")
    assert set(await asyncio.to_thread(site.store.list_source_urls, "docs")) == {A, B}
    rows = await asyncio.to_thread(site.store.list_chunks, "docs")
    code = {row["source_url"]: row for row in rows if row["has_code"]}
    assert code[A]["id"] in before and CODE in code[A]["content"]
    assert code[B]["id"] not in before and "\nship()" in code[B]["content"]
    again = await crawl._crawl(site, "refresh", "again")
    assert [crawl._outcomes(again)[url][0] for url in (A, B)] == ["unchanged"] * 2
    assert await asyncio.to_thread(site.store.active_chunk_ids, "docs") == {row["id"] for row in rows}


def _hit(key, text):
    return index.KnowledgeHit(key, text, 0, "docs", A, "", "", 0, False)


@pytest.mark.parametrize("query,answer", [
    ("منفذ خادم مشروع ريم", "منفذ خادم مشروع ريم 4601"),
    ("Reem project port", "The Reem project port is 4601"),
    ("What is the Reem project port?", "The Reem project port is 4601"),
    ("ما منفذ خادم مشروع ريم؟", "منفذ خادم مشروع ريم 4601"),
    ("4601", "Port: 4601"),
    ("ما الخدمة التي تستخدم ٤٦٠١؟", "Reem: 4601"),
    ("Which application logs E_CONN_RESET?", "E_CONN_RESET"),
    ("خطأ RX-74", "RX-74"),
])
@pytest.mark.parametrize("similarity", [None, 0.45])
def test_exact_survives_the_gap(query, answer, similarity):
    hits = [_hit("other", "Gateway settings"), _hit("new", answer)]
    sims = {"other": 0.76}
    if similarity is not None:
        sims["new"] = similarity
    found = index._judge(query, hits, sims, [0.76] + [0.45] * 14)
    assert {h.chunk_id for h in found} == {"new", "other"}


@pytest.mark.parametrize("query,text", [
    ("the", "the"), ("server", "server"), ("project", "project"), ("the project server", "project server"),
    ("خادم", "خادم"), ("مشروع", "مشروع"), ("خادم المشروع", "خادم المشروع"),
    ("4601", "14601"), ("RX-74", "RX-740"), ("E_CONN_RESET", "E_CONN_RESET_NOW"),
    ("Reem project port", "The port for this project belongs to Reem"),
])
def test_no_rescue_for_generic_or_partial_matches(query, text):
    hits = [_hit("good", "Gateway settings"), _hit("noise", text)]
    assert index._judge(query, hits, {"good": 0.76}, [0.76]) == hits[:1]


def test_an_identifier_in_a_neighbour_does_not_hide_the_full_phrase():
    hits = [_hit("other", "Closed port 4601"), _hit("new", "Reem port 4601")]
    assert index._judge("Reem port 4601", hits, {"other": 0.76}, [0.76]) == hits


@pytest.mark.parametrize("query,text", [
    ("What are the top 10 restaurants in Kuwait?", "Answer within 10 seconds"),
    ("ذكرني الساعة 5 أتصل بأمي", "Relay tries 5 times"),
    ("Is flight KU-101 on time?", "Gate KU-101"),
])
def test_a_shared_number_never_answers_a_question_nothing_answers(query, text):
    assert index._judge(query, [_hit("a", text)], {"a": 0.45}, [0.45] * 15) == []


@pytest.mark.parametrize("query", ["Explain the gateway in 3 steps", "اشرح gateway في 3 خطوات"])
def test_a_number_of_several_passages_names_none(query):
    hits = [_hit("good", "Gateway settings"), _hit("a", "Wait 3 days"), _hit("b", "At most 3 keys")]
    assert index._judge(query, hits, {"good": 0.76, "a": 0.45, "b": 0.45}, [0.76] + [0.45] * 14) == hits[:1]


def test_the_one_page_with_every_asked_word_still_leads():
    hits = [_hit("near", "The project plan"), _hit("exact", "The project server")]
    sims = {"near": 0.60, "exact": 0.50}
    assert index._judge("project server", hits, sims, [0.6, 0.5] + [0.45] * 13)[0] is hits[1]


def test_a_number_opens_no_answer_on_the_benchmark():
    """The benchmark's questions with their recorded vectors, each asked "in 3
    steps": those nothing answers get nothing as often as before."""
    pytest.importorskip("numpy")
    from pathlib import Path

    from kazma_core.memory.benchmark import ReplayEmbedder
    from kazma_core.stores import knowledge_benchmark as bench

    replay = ReplayEmbedder(Path(__file__).parent / "fixtures" / "knowledge_bench" / "vectors.npz")
    data = bench.load_dataset()
    asked = {}
    for question in data["questions"]:
        plain = question["text"]
        question["text"] += " في 3 خطوات" if question["category"] == "abstain_ar" else " in 3 steps"
        asked[question["text"]] = plain
    embedder = SimpleNamespace(model=replay.model, dim=replay.dim,
                               encode=lambda text: replay.encode(asked.get(text, text)))
    report = bench.run_benchmark(data, embedder=embedder)
    for path in ("explicit", "inject"):
        assert report[path]["overall"]["abstention"] >= 0.5
        assert report[path]["overall"]["precision"] >= 0.65


# Each question has two useful near neighbours and a newly added literal mention.
QUESTIONS = [
    ("Reem project port", "منفذ خادم مشروع ريم"),
    ("Atlas billing schedule", "جدول فواتير أطلس"),
    ("Oasis backup location", "موقع نسخ الواحة"),
    ("Falcon retry interval", "مهلة إعادة محاولة صقر"),
    ("Delta archive path", "مسار أرشيف دلتا"),
    ("Harbor cache lifetime", "مدة تخزين المرفأ"),
    ("Palm audit log", "سجل تدقيق النخيل"),
    ("Coral export format", "صيغة تصدير مرجان"),
    ("Cedar quota reset", "تجديد حصة الأرز"),
    ("Dune queue depth", "عمق طابور الكثبان"),
    ("Pearl region limits", "حدود منطقة اللؤلؤة"),
    ("Moon agent timeout", "مهلة وكيل القمر"),
]


@pytest.mark.parametrize("query", [q for pair in QUESTIONS for q in pair])
def test_good_neighbours_stay_ahead(query):
    words = query.split()
    hits = [_hit("guide", " ".join(words[:-1])), _hit("example", " ".join(words[1:])),
            _hit("new", query), _hit("weak", "misc")]
    sims = {"guide": 0.76, "example": 0.72, "weak": 0.54}
    ranked = index._judge(query, hits, sims, [*sims.values(), *([0.45] * 12)])
    assert [hit.chunk_id for hit in ranked[:2]] == ["guide", "example"]
    assert ranked[2:] == [hits[2]]


def test_new_page_through_keyword_search_and_model_budget(site, monkeypatch):
    store = site.store
    store.update_library("docs", auto_inject=True)
    engine = index.knowledge_index_for(store)
    monkeypatch.setattr(index, "kb_auto_inject_enabled", lambda: True)
    monkeypatch.setattr(index, "kb_smart_search_enabled", lambda: False)
    monkeypatch.setattr(index, "_auto_inject_top_k", lambda: 3)
    query = "منفذ خادم مشروع ريم"
    try:
        for url, text in [(A, "Gateway settings"), (B, "Application settings"), (C, query + " 4601")]:
            ingest._store_page(site.index, "docs", url, text + " . " * 800, document_title="Guide")
        ids = [store.list_chunk_ids_for_source("docs", url)[0] for url in (A, B, C)]
        vectors = SimpleNamespace(
            available=True, pin=lambda: SimpleNamespace(identity="fake", outdated=lambda: False),
            only_model=lambda _: True, encode_query=lambda *a, **kw: [1.0],
            query=lambda *a, **kw: [(ids[0], 0.76), (ids[1], 0.72)], similarities=lambda *a, **kw: {},
        )
        monkeypatch.setattr(engine, "_vector_store_for", lambda _: vectors)
        assert [h.chunk_id for h in engine.search_sync(query, "docs", top_k=2)] == ids[:2]
        injected = index.build_knowledge_inject(query, store=store)
        assert "4601" in injected.block
        assert [h["id"] for h in injected.hits] == ids
        assert all(1990 < len(h["content"]) <= 2000 for h in injected.hits)  # up to the last whole word
    finally:
        index.drop_knowledge_index(store)
