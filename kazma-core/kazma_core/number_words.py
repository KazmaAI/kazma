"""Shared number words, with Arabic keys in folded spelling."""
from __future__ import annotations

EN = {word: value for value, word in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
    "seventeen eighteen nineteen".split())}
EN |= {word: value * 10 for value, word in enumerate(
    "twenty thirty forty fifty sixty seventy eighty ninety".split(), 2)}
EN |= {"dozen": 12, "hundred": 100, "thousand": 1000, "million": 1_000_000}
#: Written as ``consent._words`` folds them: ة is ه, أ is ا, ئ is ي, ى is ي.
#: "ست" is also a lady and is left out; "ثانيه" is also "another" and needs the hour.
AR = {
    "واحد": 1, "واحده": 1, "اثنين": 2, "اثنان": 2, "اثنتين": 2, "اثنتان": 2, "اتنين": 2, "ثنتين": 2,
    "ثلاثه": 3, "ثلاث": 3, "تلاته": 3, "تلات": 3, "اربعه": 4, "اربع": 4, "خمسه": 5, "خمس": 5, "سته": 6,
    "سبعه": 7, "سبع": 7, "ثمانيه": 8, "ثماني": 8, "ثمان": 8, "تمانيه": 8, "تمن": 8, "تسعه": 9, "تسع": 9,
    "عشره": 10, "عشر": 10, "احدعش": 11, "اطنعش": 12, "اتناشر": 12, "حداشر": 11,
    "عشرون": 20, "عشرين": 20, "ثلاثون": 30, "ثلاثين": 30, "تلاتين": 30, "اربعون": 40, "اربعين": 40,
    "خمسون": 50, "خمسين": 50, "ستون": 60, "ستين": 60, "سبعون": 70, "سبعين": 70, "ثمانون": 80, "ثمانين": 80,
    "تمانين": 80, "تسعون": 90, "تسعين": 90, "مايه": 100, "ميه": 100, "ميتين": 200, "مايتين": 200, "مايتان": 200,
    "الف": 1000, "الفين": 2000, "الفان": 2000, "الاف": 1000, "مليون": 1_000_000,
}
