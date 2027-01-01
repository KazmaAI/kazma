"""Which form of a noun an Arabic count takes: the web UI's catalog and an approval card's notes both ask here."""

from __future__ import annotations


def get_arabic_plural_form(count: int | float) -> str:
    """Return the CLDR plural category for Arabic based on count.

    Categories: 'zero', 'one', 'two', 'few', 'many', 'other'
    """
    n = abs(float(count))
    if n == 0:
        return "zero"
    if n == 1:
        return "one"
    if n == 2:
        return "two"

    mod100 = int(n) % 100
    if 3 <= mod100 <= 10:
        return "few"
    if 11 <= mod100 <= 99:
        return "many"
    return "other"
