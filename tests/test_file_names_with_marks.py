"""Read the spelling before folding it, and delivery only from a request."""
from __future__ import annotations

import pytest

from kazma_core.agent import answer_receipts, task_check
from kazma_core.agent.intent import ActKind, classify_turn_sync, config, entities, heuristics
from kazma_core.agent.intent.types import ResolvedFile
from kazma_core.documents import chat_reach
from kazma_core.models.router import ModelRouter, TaskProfile
from kazma_core.tools import research_eval


@pytest.mark.parametrize("reader", [chat_reach._file_names_in, task_check._file_names])
def test_read_the_whole_name(reader):
    for name in ("تقرير.docx", "تقرِير.docx", "تـقْرِير.docx", "Q4-تقرِير.docx"):
        assert reader("اقرأ " + name) == [name]


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "intent_engine_enabled", lambda: True)
    monkeypatch.setattr("kazma_core.workspace.binding.resolve_active_root", lambda: tmp_path)
    return tmp_path


def test_explicit_path(workspace):
    for name in ("تقرير.docx", "تقرِير.docx", "تـقْرِير.docx"):
        (workspace / name).touch()
        for before in (" ", ":\n-", " ./", " /", " ../", " ...", ":", " Q:"):  # no part of the name
            text = "اقرأ" + before + name
            found = entities.resolve_entities(text=text, attachments=None, acts=())
            assert [f.filename for f in found.files] == [name]


def test_receipts():
    from tests.test_answer_receipts import _turn

    for name in ("تقرِير.docx", "تـقْرِير.docx"):
        assert answer_receipts._FILE.findall(f"حفظت {name}، شكرا") == [name]
        assert answer_receipts._PATHISH.findall(f"في مجلَّد/{name}، شكرا") == ["مجلَّد/" + name]
        turn, state = _turn("Done", [("file_write", {"path": name}, "Wrote a file", False)])
        assert name in answer_receipts.completed_work(state, turn, "اكتب")[0]
        assert answer_receipts._FILE.findall(f"الأول،{name}") == [name]


def test_report_reference():
    assert research_eval._FILE_REF.findall("اقرأ research/تقرِير.md") == ["research/تقرِير.md"]


def test_code_filename():
    for name in ("report.py", "ملف.py", "ملفّ.py"):
        assert ModelRouter.classify("اقرأ " + name) == TaskProfile.CODING


def test_format_names():
    assert heuristics._QUOTED_FILE.fullmatch("«تقرِير.docx»")
    assert heuristics._names_marked("اقرأ تقرِير.docx") == ("اقرأ _", 1)
    assert heuristics._OUTPUT_NAME.match("حول pdf الي تقرِير.docx")


@pytest.mark.parametrize("names,third", [
    (("ميزانية.docx", "ميزانيه.docx"), "ميزانِية.docx"),
    (("تقرِير.docx", "تقرير.docx"), "تقرَير.docx"),
])
@pytest.mark.parametrize("reverse", [False, True])
def test_attachment_spelling(workspace, names, third, reverse):
    files = [ResolvedFile(path=name, filename=name) for name in names]
    if reverse:
        files.reverse()
    for f in files:
        (workspace / f.filename).touch()
    for name in ((third, *names) if reverse else (*names, third)):
        text = f"حول {name} إلى PDF"
        wanted = [f for f in files if f.filename == name]
        assert entities.named_files(files, text) == wanted
        result = classify_turn_sync(text, focus="normal", attachments=[{"filename": f.filename} for f in files])
        if wanted:
            assert [f.filename for f in result.entities.files] == [name]
        else:
            assert result.entities.ambiguous and "which file" in result.plan_note
            assert entities.named_files(files[:1], text) == files[:1]


def test_one_folder(workspace, monkeypatch):
    folder = workspace / "docs"
    folder.mkdir()
    (folder / "تقرِير.docx").touch()
    text = "حول docs/تقرير.docx إلى PDF"

    def resolve():
        return entities.resolve_entities(text=text, attachments=None, acts=heuristics.detect_acts(text))

    assert [f.filename for f in resolve().files] == ["تقرِير.docx"]
    monkeypatch.setattr(entities, "_access_check", lambda path: path.name != "تقرِير.docx")
    assert not resolve().files
    monkeypatch.setattr(entities, "_access_check", lambda path: True)
    (folder / "تقرَير.docx").touch()
    assert resolve().ambiguous
    monkeypatch.setattr(entities, "_access_check", lambda path: path != folder)
    assert not resolve().files


def test_ambiguous_read(workspace):
    for name in ("تقرِير.docx", "تقرَير.docx"):
        (workspace / name).touch()
    found = entities.resolve_entities(text="اقرأ تقرير.docx", attachments=None, acts=())
    assert found.ambiguous == ("source_file",)


def test_article_before_marks():
    files = [ResolvedFile(path=name, filename=name) for name in ("تَقرير.docx", "تقرير.docx")]
    for text, file in (("حول التَقرير", files[0]), ("حول التقرير", files[1])):
        assert entities.named_files(files, text) == [file]


@pytest.mark.parametrize("target,standard,gulf", [
    ("telegram", "وأرسله إلى تيليجرام", "ودزه على Telegram"),
    ("telegram", "وأرسله بالتليجرام", "ودزه ع تلغرام"),
    ("discord", "فارسلها عبر ديسكورد", "دزها في Discord"),
    ("slack", "أرسله على سلاك", "وطرشه لـSlack"),
    ("whatsapp", "فأرسله لي في واتساب", "ودزها لنا عبر WhatsApp"),
    ("email", "وابعته عبر البريد الإلكتروني", "فطرشه على الإيميل"),
])
def test_delivery(target, standard, gulf):
    def check(text, expected):
        doc = next(a for a in heuristics.detect_acts(text) if a.kind == ActKind.DOCUMENT_GENERATE)
        assert (doc.slots["format"], doc.slots.get("deliver_to")) == ("pdf", expected), text

    send = f"send it to {target.title()}"
    check(f"Create a PDF and {send}", target)
    check(f"Create a PDF and don't {send}", None)
    check(f'Create a PDF saying "{send}"', None)
    check("أنشئ ملف PDF ولا ترسله إلى تيليجرام", None)
    check("أنشئ ملف PDF. لا ترسله إلى تيليجرام", None)
    check(f"سوي ملف PDF واكتب «{gulf}»", None)
    check("أنشئ ملف PDF " + standard, target)
    check("سوي ملف PDF " + gulf, target)
    for spelling in {
        "telegram": ("تلغرام", "التليجرام", "تيليغرام"), "discord": ("دسكورد",),
        "slack": ("السلاك",), "whatsapp": ("الواتس أب", "واتسآب"), "email": ("الإيميل", "email"),
    }[target]:
        check("أنشئ ملف PDF وأَرْسِلْهُ " + ("إلى " if spelling.startswith("ال") else "لـ") + spelling, target)
        check("سوي ملف PDF، لا تدزها على " + spelling, None)
