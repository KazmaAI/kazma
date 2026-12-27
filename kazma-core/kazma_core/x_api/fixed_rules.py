"""Offline checks on the exact text of automatic X replies."""
from __future__ import annotations

import re
import unicodedata
from typing import Any

from kazma_core.x_api._text.extract_urls import extract_urls_with_indices
from kazma_core.x_api.subject_policy import normalize_match

_SWITCHES = {"no_links", "no_other_accounts"}
FIXED_CODES = _SWITCHES | {"words", "invalid_rules"}
_ALEF = str.maketrans("أإآٱ", "اااا")


def _clean(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKC", text) if unicodedata.category(c) != "Cf").casefold()


def normalize_fixed_rules(value: Any) -> dict:
    if not isinstance(value, dict) or value.keys() - _SWITCHES - {"words", "allowed_sites"}:
        raise ValueError("X fixed rules must be an object containing only known rules.")
    for key in _SWITCHES:
        if type(value.get(key, False)) is not bool:
            raise ValueError(f"X {key} must be true or false.")
    result = dict(value)
    for key in ("words", "allowed_sites"):
        if key not in value:
            continue
        items = value[key]
        if not isinstance(items, list) or len(items) > 256 or any(
            not isinstance(v, str) or not 1 <= len(v.strip()) <= 253 for v in items
        ):
            raise ValueError(f"X {key} must be a list of up to 256 nonempty strings.")
        result[key] = [v.strip() for v in items]
    for word in result.get("words", []):
        if not re.fullmatch(r"\w+", normalize_match(_clean(word))):
            raise ValueError("Each forbidden X word must be a single word without punctuation or signs.")
    for site in result.get("allowed_sites", []):
        if "." not in site or any(not re.fullmatch(r"[\w-]{1,63}", label) for label in site.split(".")):
            raise ValueError("Allowed X sites must be domain names, such as example.com.")
    return result


def _link(text, sites):
    allowed = {_clean(site) for site in sites}

    def held(token):
        host = re.split(r"[:/?#]", re.sub(r"^https?://", "", token), maxsplit=1)[0]
        return not any(host == site or host.endswith("." + site) for site in allowed)

    # The finder misses names joined to signs, another script ("وbad.org") or hyphens: read the rest again without them.
    for pattern, new in ((r"(?!)", ""), (r"[^\w.-]|_|(?<=[a-z0-9])(?=[^\W_a-z0-9])|(?<=[^\W_a-z0-9])(?=[a-z0-9])", " "),
                         (r"(\.[a-z]{2,63})-+|(?<!\bxn)--+", r"\1 ")):
        text = re.sub(pattern, new, text)
        for link in reversed(extract_urls_with_indices(text)):
            if held(link["url"]):
                return link["url"]
            text = text[:link["indices"][0]] + " " + text[link["indices"][1]:]
    return next(filter(held, re.findall(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", text)), "")


def broken_rule(text, rules, *, recipient, own=""):
    """Return the first broken rule and match. Corruption requires a human decision."""
    try:
        rules = normalize_fixed_rules(rules)
    except ValueError:
        return "invalid_rules", ""
    if not any(rules.values()):
        return None
    text = _clean(text)
    plain = normalize_match(text).translate(_ALEF)
    words = set()
    for item in rules.get("words", []):
        word = normalize_match(_clean(item))
        words.add(word.translate(_ALEF))
        base = (word if word == "الله" else word.removeprefix("ال")).translate(_ALEF)
        if base and "ء" <= base[0] <= "ي":
            words.add(base)
            words.update(prefix + base for prefix in ("ال", "وال", "فال", "بال", "كال", "لل", "ولل", "لال", "وبال", "وكال", "فبال", "فكال", "فلل"))
            if len(base) > 3:  # a shorter one is inside other words: "كامل" holds "امل"
                words.update(letter + base for letter in "وفبكل")
    for token in re.findall(r"\w+", plain):
        if token in words:
            return "words", token
    if rules.get("no_links") and (url := _link(text, rules.get("allowed_sites", []))):
        return "no_links", url
    if rules.get("no_other_accounts"):
        permitted = {name.lstrip("@").casefold() for name in (recipient, own)}
        for handle in re.findall(r"(?<![a-z0-9_])@([a-z0-9_]+)", text):
            if handle not in permitted:
                return "no_other_accounts", "@" + handle
    return None
