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
    ("/here/a\\b\\", "/there/a\\b\\"), ("/top", "/"), ("/top/a", "/a"), ("/", "/all"), ("/else/a/", "/all/else/a"),
    ("/x\\y", "/xy"), ("/x\\y/a", "/xy/a"), ("/x/y/a", "/all/x/y/a"),
])
def test_a_whole_path_moves_once_and_is_written_as_the_new_computer_does(path: str, now: str) -> None:
    pm = PathMap()
    for source, target in ((r"C:\work", "/srv/data"), (r"C:\work\stays", r"C:\work\stays"), ("D:\\", "/mnt/d"),
                           (r"\\nas\team", "/mnt/team"), ("/old", "E:\\"), ("/home", r"\\nas\home"),
                           ("/here", "/there/"), ("/top", "/"), ("/", "/all"), ("/x\\y", "/xy")):
        pm.add(source, target)
    assert pm.move(path) == now


@pytest.mark.parametrize(("pairs", "text", "now"), [
    ([("/old", "/new"), ("/old/part", "/else")], "/old/عَ/old/f /oldَ /old/हि/old /old/part\u0301/a /old/part/a",
     ("/new/عَ/old/f /oldَ /new/हि/old /new/part\u0301/a /else/a", 4)),
    ([("/old", "/"), ("/", "/mnt")], "/old/a or /old, 1 / 2", ("/a or /, 1 / 2", 2)),  # a slash alone is no path
    ([("D:\\", "/mnt"), ("/old", "E:\\")], r'["D:\\a\\b", "D:/c", "D:\\", "D: yes", "/old", "\\old", "/old/d"]',
     (r'["/mnt/a/b", "/mnt/c", "/mnt/", "D: yes", "E:/", "E:\\", "E:/d"]', 6)),
    ([("/a\\b", "/c"), ("/old", "/c\\n")], '"/a\\\\b/e /a/b/e /old/f"', ('"/a\\\\b/e /a/b/e /old/f"', 0)),
    ([("/src:", "/new"), ("D:\\", "/")], "/src: /src:/a D:/b", ("/new /new/a /b", 3)),
], ids=["a combining mark is part of a name", "a root is a folder", "a whole drive", "a backslash on Linux", "a colon on Linux"])
def test_a_text_keeps_its_names(pairs, text, now) -> None:
    pm = PathMap()
    for pair in pairs:
        pm.add(*pair)
    assert rewrite_text(text, pm) == now


def test_forward_slash_linux_source_still_rewrites() -> None:
    pm = PathMap()
    pm.add("/home/user/kazma", "/opt/kazma")
    out, n = rewrite_text("root=/home/user/kazma/data", pm)
    assert n == 1
    assert out == "root=/opt/kazma/data"
