"""The requested output and the source of a conversion are separate decisions."""
from __future__ import annotations

import pytest

from kazma_core.agent.intent import ActKind, RouteKind, classify_turn_sync, config
from kazma_core.agent.intent.entities import named_files
from kazma_core.agent.intent.heuristics import detect_acts
from kazma_core.agent.intent.types import ResolvedFile

_CASES = [
    ("docx", "Convert my PDF to Word", "حول البي دي اف إلى وورد"),
    ("xlsx", "Convert the PDF into a spreadsheet", "حول PDF إلى إكسل"),
    ("pptx", "Export this Excel sheet as PowerPoint", "صدر الإكسل بصيغة باوربوينت"),
    ("pdf", "Save the Word document as a PDF", "احفظ الوورد بصيغة بي دي اف"),
    ("docx", "Give me the spreadsheet in Word", "حول الجدول من اكسل لوورد"),
    ("xlsx", "Convert the PowerPoint to Excel", "حول البوربوينت للإكسل"),
    ("pdf", "Turn my docx into PDF", "ابي الاكسل بي دي اف"),
    ("pptx", "Convert this DOCX to PPTX", "حول وورد لـ بوربوينت"),
    ("docx", "Make a Word version of this PDF", "سوي لي نسخة وورد من البي دي اف"),
    ("xlsx", "Create an Excel copy of my PDF", "جهز نسخة إكسل من ملف PDF"),
    ("pdf", "Export the slides in PPTX as PDF", "حول الباوربوينت على شكل PDF"),
    ("docx", "Export the PDF as an MS Word file", "صدر بي دي اف كوورد"),
    ("pdf", "Convert my spreadsheet to a PDF file", "حول اكسل لبي دي اف"),
    ("xlsx", "Convert PDF to XLSX for accounting", "حول الوورد كإكسل"),
    ("docx", "Convert this PDF to a Word document", "حول PDF إلى مستند"),
    ("pptx", "Convert the spreadsheet into a PowerPoint deck", "حول الاكسل للباوربوينت"),
    ("pdf", "Prepare a PDF of the minutes", "جهز ملف PDF للاجتماع"),
    ("docx", "Create notes.docx", "أنشئ وثيقة عن البحر"),
    # Traps include names, refusals, context, several outputs and non-requests.
    ("pdf", "Convert report.docx into PDF", "حول ميزانية.xlsx إلى PDF"),
    ("xlsx", 'Export "payroll.pdf" to Excel', "حول «تقرير.pdf» الى اكسل"),
    ("pdf", "Make a PDF from prices.xlsx", "سوي لي بي دي اف من حسابات.xlsx"),
    ("docx", "Export it, not as PDF, as Word", "مو بي دي اف، ابيه وورد"),
    ("pdf", "Make a PDF, not a Word file", "جهز PDF مو وورد"),
    ("xlsx", "I have a PDF. Make an Excel sheet.", "عندي ملف وورد. جهز لي اكسل"),
    ("pdf", "Make a PDF. Is Excel available?", "جهز لي PDF. شنو هو وورد؟"),
    ("pdf", "Create a PDF, a Word file and an Excel sheet", "جهز PDF ووورد واكسل"),
    ("docx", "Make a Word file about Excel", "سوي لي ملف وورد عن اكسل"),
    ("", "Read budget.xlsx", "اقرأ جدول.xlsx"),
    ("", "Delete backup.pdf", "احذف النسخة.pdf"),
    ("", "Compare a.pdf with b.docx", "قارن بين وورد واكسل"),
    ("", "How do I convert a PDF to Word?", "شلون أحول PDF لوورد؟"),
    ("", "Don't convert the spreadsheet to PDF", "لا تحول الإكسل إلى PDF"),
]


def _check_format(target, text):
    docs = [(a.slots["format"], a.confidence) for a in detect_acts(text) if a.kind == ActKind.DOCUMENT_GENERATE]
    assert docs == ([(target, 0.86)] if target else []), text


@pytest.mark.parametrize(("target", "text"), [
    pytest.param(fmt, text, id=f"{lang}{i}") for i, (fmt, en, ar) in enumerate(_CASES, 1)
    for lang, text in (("en", en), ("ar", ar))
])
def test_target(target, text):
    _check_format(target, text)


@pytest.mark.parametrize(("target", "text"), [
    ("pdf", "Write a PDF about how to use Excel"), ("docx", "Export the PDF, not as Excel, as Word"),
    ("docx", "Make a Word copy of budget.xlsx"), ("pdf", "حول الوورد لـPDF"),
    ("xlsx", "حول PDF إلى مستند إكسل"), ("xlsx", "Convert Word-draft.pdf to Excel"),
    ("pdf", "Convert PDF to CSV"), ("xlsx", "حول جدول.xlsx إلى CSV"), ("", "Create a CSV"),
    ("", "Write it word for word"), ("", "ابي مساعدة في وورد واكسل"),
    ("docx", "Convert a PDF to Word, not as Excel"), ("pdf", "Export the PDF as PDF and as Word"),
    ("docx", "Give me a Word version of the PDF"), ("docx", "أبي نسخة وورد من الإكسل"),
    ("docx", "Save the PDF as a Word file"), ("pdf", "احفظ الوورد كالبي دي اف"),
    # A subject with formats of its own, and two outputs in one breath.
    ("pdf", "Write a PDF about how to convert Word files to Excel"), ("pdf", "سو pdf عن تحويل وورد الى اكسل"),
    ("docx", "Convert the PDF about cats to Word"), ("pdf", "Create a PDF and a Word version of the report"),
    ("xlsx", "Read the PDF and make an Excel copy of it"),
    # What is made stands behind the verb. "In", "to", "as" and "version of" may belong to the source.
    ("pdf", "Make a PDF of the data in the spreadsheet"), ("docx", "Write a Word document as a reply to the PDF"),
    ("pdf", "Write a PDF guide to Excel"), ("pdf", "Create a PDF from the Word version of the report"),
    ("pdf", "سو PDF من نسخة الوورد"), ("pdf", "اكتب لي ملف pdf فيه مقدمة إلى إكسل"), ("docx", "أريد ملف PDF هذا بصيغة وورد"),
    ("pdf", "Prepare the PDF from the Word version of the plan"), ("pdf", "Prepare the PDF according to the Word template"),
    ("pdf", "Export as PDF the numbers in the spreadsheet"), ("docx", "Convert the PDF to the Word format"),
    ("pdf", "Export a PDF as well as a Word file"), ("pdf", "Export a PDF and a Word version of the report"),
    ("pdf", "Convert the Word file with no images to PDF"), ("pdf", "صدر الوورد بدون تغيير بصيغة PDF"),
    ("docx", "Convert the PDF to a nice clean Word document"), ("pptx", "حول PDF إلى عرض بوربوينت"),
    # A file's name is the output behind "to" and in front of the source.
    ("docx", "Create summary.docx from the PDF"), ("docx", "Convert report.pdf to report.docx"),
    ("docx", "حول الـPDF إلى ملخص.docx"), ("pdf", "حول ميزانية.xlsx الحين PDF"),
    ("pdf", 'Make "my budget.xlsx" a PDF'), ("pdf", "Export the PDF word for word"), ("docx", "Export it, not PDF, just Word"),
    ("pdf", "صدر بصيغة PDF من نسخة الوورد"), ("pdf", "حوله إلى PDF مثل نسخة الوورد"), ("pdf", "حوله إلى PDF نفس نسخة الوورد"),
    # The Word copy exists already; two programs are no conversion.
    ("", "ارسل نسخة الوورد مع الـPDF لسارة"), ("", "احتاج نسخة وورد وإكسل أصلية لجهازي"),
])
def test_context(target, text):
    _check_format(target, text)


def test_format_pairs():
    for target, names in {
        "pdf": ("PDF", "بي دي اف", "بيدياف", "البي دي إف", "ملف PDF"),
        "docx": ("docx", "Word", "MS Word", "Word doc", "Word document", "Word file", "Word format",
                 "وورد", "الوورد", "مستند", "مستندا", "المستند", "وثيقة", "الوثيقة"),
        "xlsx": ("xlsx", "Excel", "spreadsheet", "إكسل", "الإكسل"),
        "pptx": ("pptx", "PowerPoint", "بوربوينت", "الباوربوينت"),
    }.items():
        other, source = ("xlsx", "Excel") if target == "pdf" else ("pdf", "PDF")
        for name in names:
            _check_format(target, f"Convert {source} to {name}")
            _check_format(other, f"حول {name} إلى {source}")


@pytest.mark.parametrize(("text", "source"), [
    ("Create a PDF", ""), ("Convert this document to PDF", ""), ("حول الملف إلى PDF", ""),
    ("Convert alphabet to PDF", ""), ("Convert ab to PDF", ""), ("حول الملفات إلى PDF", "all"),
    ("Convert these files to PDF", "all"), ("Export both as PDF", "all"), ("Convert all of them to PDF", "all"),
    ("حول هذه الملفات إلى PDF", "all"), ("حول الملفين إلى PDF", "all"), ("حولها كلها إلى PDF", "all"),
    ("Convert A.DOCX to PDF", "a.docx"), ("Convert ab.docx to PDF", "ab.docx"), ("حول ملف.docx إلى PDF", "ملف.docx"),
    ("Convert ALPHA to PDF", "alpha.docx"), ("حول ميزانية إلى PDF", "ميزانية.xlsx"),
    ("Convert beta.xlsx to PDF", "beta.xlsx"), ("Convert both to PDF then remind me tomorrow", "all"),
    ("Convert one of these files to PDF", ""), ("حول واحد من الملفات إلى PDF", ""),
    ("Convert this to both PDF and Excel", ""), ("Convert this to PDF then remind me tomorrow", ""),
    ("حول الميزانية إلى PDF", "ميزانية.xlsx"), ("حول ميزانيه إلى PDF", "ميزانية.xlsx"),
    ("Convert beta.docx, not beta.xlsx, to PDF", "beta.docx"), ("Convert this to PDF and send it to them", ""),
    ("حول الاثنين إلى PDF", "all"), ("حول الملف إلى PDF يوم الاثنين", ""), ("حول الخطة كلها إلى PDF", ""),
    ("Convert the first of these files to PDF", ""), ("Convert old-alpha to PDF", ""),
])
def test_source(text, source, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "intent_engine_enabled", lambda: True)
    monkeypatch.setattr("kazma_core.workspace.binding.resolve_active_root", lambda: tmp_path)
    files = ["alpha.docx", "beta.docx", "a.docx", "ab.docx", "ملف.docx", "ميزانية.xlsx", "beta.xlsx"]
    for name in files:
        (tmp_path / name).touch()
    result = classify_turn_sync(text, focus="normal", attachments=[{"filename": name} for name in files])
    assert result.route == RouteKind.CONSTRAIN and result.handler is None
    note = result.plan_note.lower()
    if source in files:
        assert [f.filename for f in result.entities.files] == [source]
        assert f"file_read` on {source}" in note and "generate_pdf" in note
    else:
        assert len(result.entities.files) == len(files) and not any(name in note for name in files)
        if source:
            assert "all" in note and "separate" in note and "generate_pdf" in note
        else:
            assert "which file" in note and "ask" in note and "chat" in note and "file_read" not in note


@pytest.mark.parametrize(("text", "sent", "used", "words"), [
    ("Convert a.docx and b.docx to PDF", "a.docx b.docx c.docx", 2, "separate document"),
    ("Convert my_a.docx, a copy, to PDF", "my_a.docx a.docx", 1, "file_read` on my_a.docx"),
    ("Please create one PDF from notes.txt and plan.txt and keep all of the headings", "notes.txt plan.txt", 2, "single one"),
    ("Convert both of these to PDF and keep the headings exactly as they are now", "notes.txt plan.txt", 2, "all the source"),
    ("Research solar panels, then create a PDF of the results", "notes.txt", 1, "from the report"),
])
def test_notes(text, sent, used, words, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "intent_engine_enabled", lambda: True)
    monkeypatch.setattr("kazma_core.workspace.binding.resolve_active_root", lambda: tmp_path)
    for name in sent.split():
        (tmp_path / name).touch()
    result = classify_turn_sync(text, focus="normal", attachments=[{"filename": name} for name in sent.split()])
    assert [f.filename for f in result.entities.files] == sent.split()[:used] and words in result.plan_note


def test_name_inside_a_longer_name():
    files = [ResolvedFile(path=name, filename=name) for name in ("report.docx", "my report.docx")]
    assert named_files(files, "Convert my report.docx to PDF") == files[1:]
