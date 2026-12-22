"""The numbers and free offers a reply states, and whether it was given them.

One rule instead of lists of currencies and hours: a number in a reply was in
what the reply was given, or the reply invented it. "500 yen", "٨٥ روبية" and
"الساعة سبعة" need no entry of their own.
"""
from __future__ import annotations

import re
import unicodedata

_EN = {word: value for value, word in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
    "seventeen eighteen nineteen".split())}
_EN |= {word: value * 10 for value, word in enumerate(
    "twenty thirty forty fifty sixty seventy eighty ninety".split(), 2)}
_EN |= {"dozen": 12, "hundred": 100, "thousand": 1000, "million": 1_000_000}
#: Written as ``consent._words`` folds them: ة is ه, أ is ا, ئ is ي, ى is ي.
#: "ست" is also a lady and is left out; "ثانيه" is also "another" and needs the hour.
_AR = {
    "واحد": 1, "واحده": 1, "اثنين": 2, "اثنان": 2, "اثنتين": 2, "اثنتان": 2, "اتنين": 2, "ثنتين": 2,
    "ثلاثه": 3, "ثلاث": 3, "تلاته": 3, "تلات": 3, "اربعه": 4, "اربع": 4, "خمسه": 5, "خمس": 5, "سته": 6,
    "سبعه": 7, "سبع": 7, "ثمانيه": 8, "ثماني": 8, "ثمان": 8, "تمانيه": 8, "تمن": 8, "تسعه": 9, "تسع": 9,
    "عشره": 10, "عشر": 10, "احدعش": 11, "اطنعش": 12, "اتناشر": 12, "حداشر": 11,
    "عشرون": 20, "عشرين": 20, "ثلاثون": 30, "ثلاثين": 30, "تلاتين": 30, "اربعون": 40, "اربعين": 40,
    "خمسون": 50, "خمسين": 50, "ستون": 60, "ستين": 60, "سبعون": 70, "سبعين": 70, "ثمانون": 80, "ثمانين": 80,
    "تمانين": 80, "تسعون": 90, "تسعين": 90, "مايه": 100, "ميه": 100, "ميتين": 200, "مايتين": 200, "مايتان": 200,
    "الف": 1000, "الفين": 2000, "الفان": 2000, "الاف": 1000, "مليون": 1_000_000,
    "ثالثه": 3, "رابعه": 4, "خامسه": 5, "سادسه": 6, "سابعه": 7, "ثامنه": 8, "تاسعه": 9, "عاشره": 10,
}
_HOUR_ONLY = {"اولي": 1, "ثانيه": 2, "حاديه": 11}
_WORDS = _EN | _AR
_SCALE = {100, 1000, 1_000_000}
_PLAIN_ONE = {"one", "واحد", "واحده"}
_YEAR_AFTER = {"in", "since", "year", "during", "early", "late", "عام", "سنه", "منذ", "في", "العام", "السنه",
               "january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
               "november", "december", "يناير", "فبراير", "مارس", "ابريل", "مايو", "يونيو", "يوليو", "اغسطس",
               "سبتمبر", "اكتوبر", "نوفمبر", "ديسمبر"}
#: "بالمئة" is the percent sign written out, not a hundred.
_PERCENT = {"بالميه", "بالمايه", "percent"}
#: Said after a year: "1961 was a good year".
_YEAR_BEFORE = {"was", "saw", "year", "كان", "كانت", "عام", "عاما", "سنه"}
#: Money itself: "نص ريال", "دينارين" and "a few dinars" hold no number word.
_MONEY_AR = ("دولار", "ريال", "دينار", "دنانير", "درهم", "دراهم", "جنيه", "ليره", "يورو")
#: Whole words: "فلسطين" and "فلسفة" begin with the same letters.
_FILS_AR = {"فلس", "فلسا", "فلسين", "فلوس"}
_MONEY_EN = {word + end for word in ("dollar", "dinar", "riyal", "rial", "dirham", "euro", "buck", "cent", "fils")
             for end in ("", "s")}
_TOKEN = re.compile(r"\d+|[^\W\d_]+")
#: An address, a handle or a tag: its digits are part of a name.
_LINKED = ("http:", "https:", "www.", "@", "#")
_FREE_IDIOM = ("feel free", "set free", "free speech", "free will", "free time", "free from", "free of", "free to",
               "sugar free", "gluten free", "hands free", "free kick")
_OFFERS = {"gratis", "complimentary", "guarantee", "guarantees", "guaranteed", "warranty", "نضمن", "ضمان", "بلاش",
           "ببلاش"}


def _fold(text: str) -> str:
    clean = unicodedata.normalize("NFKC", text or "").casefold()
    clean = "".join(ch for ch in clean if ch != "ـ" and unicodedata.category(ch) not in ("Mn", "Cf"))
    clean = "".join(str(unicodedata.digit(ch)) if ch.isdigit() else ch for ch in clean)
    return clean.translate(str.maketrans("ةأإآٱىئ", "هاااايي"))


def _joined_digits(text: str) -> str:
    """``1,500`` and ``١٬٥٠٠`` are one number, never a year; ``9:30`` is two."""
    text = re.sub(r"(?<=\d)[,٬،](?=\d{3}(?!\d))", "\0", text)
    # A leading zero keeps a grouped number from reading as a year.
    return re.sub(r"(?<![\d\0])\d+(?:\0\d+)+", lambda found: "0" + found.group().replace("\0", ""), text).replace("\0", "")


def _tokens(text: str) -> list[tuple[str, str]]:
    """Each word or run of digits, with what stood between it and the one before."""
    found, end = [], 0
    clean = _joined_digits(" ".join(word for word in _fold(text).split() if not any(mark in word for mark in _LINKED)))
    for match in _TOKEN.finditer(clean):
        found.append((match.group(), clean[end:match.start()]))
        end = match.end()
    return found


def _bare(word: str) -> str:
    """The number word inside *word*: Arabic writes و, ب, ل and ال onto it."""
    if _number_word(word) or word == "zero":
        return word
    for prefix in ("وال", "بال", "ال", "لل", "و", "ب", "ل", "ف"):
        if word.startswith(prefix) and _number_word(word[len(prefix):]):
            return word[len(prefix):]
    return ""


def _number_word(word: str) -> int:
    """The value of one word; "خمسميه" and "خمسمايه" are written as one."""
    for hundred in ("مايه", "ميه"):
        if word.endswith(hundred) and _AR.get(word.removesuffix(hundred), 0) in range(3, 10):
            return _AR[word.removesuffix(hundred)] * 100
    return _WORDS.get(word, 0)


def numbers(text: str, *, ones: bool = False) -> set[str]:
    """The numbers *text* states, by value: 85, ٨٥, "eighty five" and "خمسة وثمانين" are one.

    A year said as a year is left out, and so is "one" unless *ones*.
    """
    tokens = _tokens(text)
    found: set[str] = set()
    total, open_words = 0, []

    def close() -> None:
        nonlocal total, open_words
        if open_words and (ones or len(open_words) > 1 or open_words[0] not in _PLAIN_ONE):
            found.add(str(total))
        total, open_words = 0, []

    for index, (word, gap) in enumerate(tokens):
        before = tokens[index - 1][0] if index else ""
        if word in _PERCENT:
            close()
            continue
        if word.isdigit():
            close()
            glued = not gap and before.isalpha()
            decimal = gap in (".", "٫") and before.isdigit()
            if glued and before not in ("ب", "ل", "و", "usd", "kd", "us"):
                continue  # B12, mp3
            if decimal:
                found.discard(str(int(before)))
                found.add((str(int(before)) + "." + word).rstrip("0").rstrip("."))
                continue
            if len(word) > 15:
                found.add(word)  # an identifier; int() refuses thousands of digits
                continue
            year = len(word) == 4 and 1000 <= int(word) <= 2100
            if year and not ones and {after for after, _gap in tokens[index + 1:index + 3]} & _YEAR_BEFORE:
                continue
            if year and (before in _YEAR_AFTER or before.removeprefix("ل") in _YEAR_AFTER or len(tokens) == 1):
                continue
            found.add(str(int(word)))
            continue
        bare = _bare(word)
        value = (_number_word(bare) if bare != "zero" else 0) if bare else None
        if value is None and before in ("الساعه", "ساعه"):
            bare = word.removeprefix("ال")
            value = _HOUR_ONLY.get(bare)
        if value is None:
            if word != "and":
                close()
            continue
        if open_words and gap.strip(" -"):
            close()
        if value in _SCALE and total:
            total = total // 1000 * 1000 + total % 1000 * value if value == 100 else total * value
        elif open_words and total % 100 and value >= 1 and value < 10 and total % 10:
            close()
            total = value
        else:
            total += value
        open_words.append(bare)
    close()
    return found


def offers(text: str) -> bool:
    """Something said to cost nothing, or promised. "Feel free" is neither."""
    words = [word for word, _gap in _tokens(text)]
    bare = {word.removeprefix("و").removeprefix("ال") for word in words}
    phrase = " " + " ".join(words) + " "
    if any(f" {said} " in phrase for said in (
            "on the house", "on us", "free of charge", "free of cost", "no charge", "no cost", "costs nothing",
            "cost nothing", "علي حسابنا", "بدون فلوس", "بلا فلوس", "من غير فلوس", "بدون مقابل", "علي الطيب")) or _OFFERS & bare:
        return True
    if any(word.removeprefix("بال").removeprefix("ال").startswith("مجان") for word in words):
        return True
    for idiom in _FREE_IDIOM:
        phrase = phrase.replace(f" {idiom} ", " ")
    return " free " in phrase


def money(text: str) -> set[str]:
    """The kinds of money *text* names."""
    found = set()
    for word, _gap in _tokens(text):
        if word in _MONEY_EN:
            found.add(word.removesuffix("s"))
        found |= {kind for kind in _MONEY_AR if kind in word}
        if any(word.startswith(prefix) and word[len(prefix):] in _FILS_AR
               for prefix in ("", "ال", "وال", "بال", "لل", "و", "ب", "ل", "ف")):
            found.add("فلس")
    return found


def only_told(text: str) -> str:
    """The sentences of a post that are no question. A number someone asks about is not a number they gave."""
    parts = re.findall(r"[^?؟!.\n]+[?؟!.\n]*", text or "")
    return " ".join(part for part in parts if "?" not in part and "؟" not in part)
