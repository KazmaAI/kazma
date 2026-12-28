"""Path rewrite separator variants (audit M-10)."""

from __future__ import annotations

import pytest
from kazma_core.migration.path_rewrite import PathMap, rewrite_text


def test_linux_source_rewrites_stored_backslash_variant() -> None:
    pm = PathMap()
    pm.add("/home/user/kazma", r"C:\Users\user\kazma")
    text = r"open \home\user\kazma\workspace\file.py"
    out, n = rewrite_text(text, pm)
    assert n >= 1
    assert r"\home\user\kazma" not in out
    assert "C:\\Users\\user\\kazma" in out or "C:/Users/user/kazma" in out


def test_a_path_that_moved_is_not_moved_again() -> None:
    pm = PathMap()
    pm.add("C:/old", r"D:\new")
    pm.add("C:/old/data", r"C:\old\kazma\data")  # beneath a folder that moves too
    pm.add("C:/old/stays", "C:/old/stays")
    pm.add("/old", "/new")
    text = 'C:/old/data/a C:/old/b C:\\old\\data\\c {"root": "C:\\\\old\\\\data\\\\d"} C:/old/stays/e C:/older/f /old/ع/old/g /oldع'
    assert rewrite_text(text, pm) == (
        'C:/old/kazma/data/a D:/new/b C:\\old\\kazma\\data\\c {"root": "C:\\\\old\\\\kazma\\\\data\\\\d"} '
        'C:/old/stays/e C:/older/f /new/ع/old/g /oldع', 5)


@pytest.mark.parametrize(("path", "now"), [
    (r"C:\work", "/srv/data"), (r"C:\work\my project\api", "/srv/data/my project/api"), ("C:/work/a", "/srv/data/a"),
    (r"C:\workshop", r"C:\workshop"), (r"\srv\data\x", r"\srv\data\x"), (r"C:\work\stays\a", r"C:\work\stays\a"),
    ("D:\\", "/mnt/d"), (r"D:\ع\z", "/mnt/d/ع/z"), (r"\\nas\team\a", "/mnt/team/a"),
    ("/old", "E:\\"), ("/old/عَ/old/f", r"E:\عَ\old\f"), ("/home/x", r"\\nas\home\x"),
])
def test_a_whole_path_moves_once_and_is_written_as_the_new_computer_does(path: str, now: str) -> None:
    pm = PathMap()
    for source, target in ((r"C:\work", "/srv/data"), (r"C:\work\stays", r"C:\work\stays"), ("D:\\", "/mnt/d"),
                           (r"\\nas\team", "/mnt/team"), ("/old", "E:\\"), ("/home", r"\\nas\home")):
        pm.add(source, target)
    assert pm.move(path) == now


def test_a_name_with_a_combining_mark_is_one_name() -> None:
    pm = PathMap()
    pm.add("/old", "/new")
    assert rewrite_text("/old/عَ/old/f /oldَ /old/हि/old", pm) == ("/new/عَ/old/f /oldَ /new/हि/old", 2)


def test_forward_slash_linux_source_still_rewrites() -> None:
    pm = PathMap()
    pm.add("/home/user/kazma", "/opt/kazma")
    out, n = rewrite_text("root=/home/user/kazma/data", pm)
    assert n == 1
    assert out == "root=/opt/kazma/data"
