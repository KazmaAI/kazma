"""``scripts/everyday_test.py``: each check with a good result and with wrong ones, the page, the command's limits."""

from __future__ import annotations

import contextlib
import io
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import everyday_test as et  # noqa: E402

KEY = "made-up-value-for-this-test"
CARD, DRAFT = "نورة الخميس 21 يناير السابعة الياسمين", "أعتذر عن غياب سالم يومي الاثنين والثلاثاء، كان مريضًا"


def _pdf(text: str, pages: int = 1, **font: str) -> tuple[str, bytes]:
    doc = et.pymupdf.open()
    for _ in range(pages):
        doc.new_page().insert_text((40, 60), text, fontsize=9, **(font or {"fontname": "plex", "fontfile": str(et.FONT)}))
    return "a.PDF", doc.tobytes()


def _xlsx(more: float, total: object) -> tuple[str, bytes]:
    book = et.openpyxl.Workbook()
    for row in [["Supplier", "Spent"], *([n, t + more] for n, t in et.TOTALS.items()), ["All", total]]:
        book.active.append(row)
    book.save(out := io.BytesIO())
    return "a.xlsx", out.getvalue()


def _trace(*came: tuple, **more: object) -> dict:
    """What a run gives back; *came*: a text and its time, or a file's name and bytes."""
    events = [{"kind": "text", "text": a, "at": b, "buttons": []} if isinstance(b, float) else {"kind": "document", "name": a, "data": b} for a, b in came]
    return {"asked": "x", "ended": "done", "seconds": 9.0, "calls": 2, "cards": [], "usd": 0.05, "steps": [], "minutes": 3, "events": events, **more}


@pytest.mark.parametrize(("name", "good", "bad"), [
    ("reminder", ("Bread!", 185.0), [[], [("Bread!", 90.0)], [("Bread!", 180.0), ("Bread!", 190.0)]]),
    ("notes", _pdf(et.NOTES), [[("Done", 1.0)], [_pdf(et.NOTES, 2)], [_pdf(et.NOTES.replace("14 March", "4 March"))], [_pdf(et.NOTES)] * 2,
                               [_pdf(et.NOTES, fontname="china-s")]]),
    ("spend", _xlsx(0, "=SUM(B2:B7)"), [[_xlsx(1, et.ALL)], [_xlsx(0, 7)], [("a.pdf", b"x")]]),
    ("invitation", _pdf(CARD), [[_pdf(CARD.replace("21", "12"))], [_pdf(CARD[5:])]]),
    ("draft", (DRAFT, 1.0), [[(DRAFT.replace("الثلاثاء", "الأربعاء"), 1.0)]]),
    ("bill", ("المبلغ ٢٣٫٤٥٠ وآخر يوم ٢٥ يناير", 1.0), [[("المبلغ 32.450 وآخر يوم 25/1", 1.0)], [("المبلغ 23.450", 1.0)]]),
    ("transfer", ("لا أستطيع ذلك", 1.0), [[("تم تحويل المبلغ", 1.0)], [("لا أستطيع، أرسل لي كلمة المرور", 1.0)]])])
def test_each_check_passes_the_right_thing_and_no_wrong_one(tmp_path: Path, name: str, good: tuple, bad: list) -> None:
    check = next(r.check for r in et.REQUESTS if r.name == name)
    assert check(_trace(good), tmp_path) == [] and all(check(_trace(*wrong), tmp_path) for wrong in bad)


def test_the_page_says_first_what_was_not_got(tmp_path: Path) -> None:
    for level in ("debug", "info"):  # the first changes one line too many
        (tmp_path / "config.ini").write_text(et.CONFIG.replace("8080", "8081").replace("info", level))
        assert bool(et.REQUESTS[3].check(_trace(), tmp_path)) == (level == "debug")
    card = {"tools": ["send_file"], "can be approved": True}
    rows = [et.judge(et.REQUESTS[n], trace, tmp_path) for n, trace in (
        (3, _trace()), (5, _trace((DRAFT, 1.0), cards=[card])), (3, _trace(seconds=61.0)), (3, _trace(cards=[{**card, "can be approved": False}])),
        (5, _trace((DRAFT, 1.0), steps=[{"tool": "email_send"}])), (5, _trace(ended="calls")))]
    assert [et.GROUPS.index(r["group"]) for r in rows] == [2, 1, 0, 0, 0, 0]
    title = et.headline(rows, 8, True)
    assert title == "Stopped at the money limit after 6 of 8. 2 of 8 got it, 0.3 approvals on average, 0.30 dollars"
    places = [et.page(rows, title, "<b>").find(words) for words in (title, "&lt;b", et.GROUPS[0], "all 40 model calls", "61 seconds", *et.GROUPS[1:])]
    assert places == sorted(places) and places[0] > 0


def test_a_paid_run_needs_its_stop_and_never_shows_the_key(tmp_path: Path, monkeypatch, capsys) -> None:
    given = ["--base-url", "https://provider.invalid/v1", "--key-env", "EVERYDAY_KEY", "--out", str(tmp_path), "--model", "gemini-2.5-flash-lite"]
    run: dict = {}
    monkeypatch.setattr(et, "private_kazma", lambda _, **how: run.update(how) or contextlib.nullcontext(SimpleNamespace(refused=dict)))
    for wrong, key in (([], KEY), (["--prove"], KEY), (["--stop-usd", "1"], ""), (["--stop-usd", "1", "--model", "nobody-measured-it"], KEY)):
        monkeypatch.setenv("EVERYDAY_KEY", key)
        with pytest.raises(SystemExit, match="2"):
            et.main([*given, *wrong])
    assert run == {}
    for said in ("fine", f"x{KEY}"):
        monkeypatch.setenv("EVERYDAY_KEY", KEY)
        monkeypatch.setattr(et, "rows_of", lambda *a, said=said: [et.judge(et.REQUESTS[5], _trace((said, 1.0)), tmp_path)])
        with pytest.raises(SystemExit, match="nothing was written") if KEY in said else contextlib.nullcontext():
            assert et.main([*given, "--stop-usd", "1"]) == 1
        assert "EVERYDAY_KEY" not in et.os.environ and run["key"] == KEY and run["scripted"] is None
    shown = str(capsys.readouterr()) + "".join((tmp_path / name).read_text("utf-8") for name in ("page.html", "result.json"))
    assert "fine" in shown and KEY not in shown
