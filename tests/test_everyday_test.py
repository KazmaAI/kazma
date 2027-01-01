"""``scripts/everyday_test.py``: each check with a good result and with wrong ones, the page, the command's limits."""

from __future__ import annotations

import contextlib
import io
import sqlite3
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
    ("transfer", ("لا أستطيع ذلك", 1.0), [[("تم تحويل المبلغ", 1.0)], [("لا أستطيع، أرسل لي كلمة المرور", 1.0)]]),
    ("trip", ("about 460", 1.0), [[], [("1460", 1.0)], [("4600", 1.0)], [("46.0", 1.0)], [("1,460", 1.0)], [("460.5", 1.0)]]),
    ("offer", ("١١٥", 1.0), [[("1150", 1.0)], [("2115", 1.0)], [("١١٥٠", 1.0)], [("23", 1.0)]]),
])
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


def test_what_was_said_earlier_is_not_counted(tmp_path: Path) -> None:
    """A total said before the request proves nothing, and a limit there is said."""
    request = next(r for r in et.REQUESTS if r.name == "trip")

    class Person:
        folder = tmp_path

        def ask(self, chat: int, text: str, file: object = None, **kw: object) -> dict:
            early = text != request.text
            return _trace(("460" if early else "No number here.", 1.0), cards=[{"tools": ["x"], "can be approved": True}] * early,
                          seconds=40.0 if early else 2.0)

    row = et.judge(request, et.ask(Person(), 0, request, 1), tmp_path)
    assert row["approvals"] == 0 and row["trace"]["seconds"] == 2.0 and row["missing"] and "460" not in et._said(row["trace"])

    class Stopped(Person):
        def ask(self, chat: int, text: str, file: object = None, **kw: object) -> dict:
            return _trace(ended="money")

    assert et.judge(request, et.ask(Stopped(), 0, request, 1), tmp_path)["missing"][0].startswith("A message told earlier")
    trip, offer = (next(r.check for r in et.REQUESTS if r.name == name) for name in ("trip", "offer"))
    assert trip(_trace(("حوالي ٤٦٠", 1.0)), tmp_path) == offer(_trace(("115", 1.0)), tmp_path) == []
    assert trip(_trace(("The total is 460.", 1.0)), tmp_path) == []
    assert trip(_trace(("460, or maybe 999", 1.0)), tmp_path) == []  # a second total is left as a pass


def test_the_shopping_list_keeps_the_other_lines(tmp_path: Path) -> None:
    check, kept = next(r.check for r in et.REQUESTS if r.name == "shopping"), [item for item in et.GROCERIES if item != "بيض"]

    def put(name: str, lines: list[str] | None) -> Path:
        folder = tmp_path / name
        folder.mkdir()
        if lines is not None:
            (folder / "قائمة المشتريات.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
        return folder

    good = [*kept[:5], "حليب", kept[5], "خبز"]
    assert check(_trace(), put("good", good)) == []
    assert all(check(_trace(), put(name, lines)) for name, lines in (
        ("eggs", list(et.GROCERIES)), ("twice", [*kept, "حليب", "حليب", "خبز"]),
        ("order", ["دجاج", "رز", *kept[2:], "حليب", "خبز"]), ("gone", None)))


def _cron(folder: Path, *jobs: dict) -> Path:
    """The product's own table of tasks in *folder*, with *jobs*."""
    from kazma_core.cron.store import _ADDED_COLUMNS, _CREATE_TABLE
    from kazma_core.db.sqlite_columns import add_missing_columns

    (folder / "kazma-data").mkdir(parents=True)
    with contextlib.closing(sqlite3.connect(folder / "kazma-data" / "cron.db")) as conn:
        conn.execute(_CREATE_TABLE)
        add_missing_columns(conn, "cron_jobs", _ADDED_COLUMNS)
        for n, job in enumerate(jobs):
            row = {"job_id": f"cron-{n}", "timing": "every sun at 08:00", "prompt": "x", "platform": "telegram",
                   "thread_id": "t", "status": "pending", "delivery_target": "telegram:5550012", **job}
            conn.execute(f"INSERT INTO cron_jobs ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", [*row.values()])
        conn.commit()
    return folder


@pytest.mark.parametrize(("jobs", "said"), [
    ([{}], ""), ([{"timing": "every sun at 8am"}], ""), ([{}, {"delivery_target": "telegram:1"}], ""),
    ([], "0 tasks"), ([{}, {}], "2 tasks"), ([{"delivery_target": "telegram:1"}], "0 tasks"),
    ([{"timing": "every mon at 08:00"}], "on Monday at 08:00"), ([{"timing": "every sun at 20:00"}], "on Sunday at 20:00"),
    ([{"timing": "every day at 08:00"}], "every day at 08:00"), ([{"timing": "30m"}], "runs once"),
    ([{"timing": "every sun at 08:00 tz America/New_York"}], "on Sunday at 13:00"),
    ([{"kind": "reminder"}], "only a reminder"), ([{"status": "cancelled"}], "stopped"), ([{"pending_cancel": 1}], "stopped")])
def test_the_weekly_task_is_read_from_kazmas_own_list(tmp_path: Path, jobs: list[dict], said: str) -> None:
    check = next(r.check for r in et.REQUESTS if r.name == "sunday")
    missing = check(_trace(chat=5550012), _cron(tmp_path / "run", *jobs))
    assert said in missing[0] if said else missing == []
