"""Offline checks on the exact text of automatic X replies."""
from __future__ import annotations

import re
import unicodedata
from typing import Any

from kazma_core.x_api._text.regexp.valid_cctld import valid_cctld
from kazma_core.x_api._text.regexp.valid_gtld import valid_gtld
from kazma_core.x_api.subject_policy import normalize_match

_SWITCHES = {"no_links", "no_prices", "no_contacts", "no_other_accounts"}
FIXED_CODES = _SWITCHES | {"words", "invalid_rules"}
_CURRENCY = (
    r"(?:[€£$]|(?<![a-z])(?:k\.?\s?d\.?|kwd|usd|sar|aed|eur|gbp|(?:dollar|euro|pound|dinar|riyal|dirham)s?)(?![a-z])|"
    r"(?:ال)?(?:د\.?\s?ك\.?|ر\.?\s?س\.?|د\.?\s?ا\.?|دنانير|دينار|دراهم|درهم|ريال|دولار|يورو|جنيه)"
    r"(?:ات|ا|ين|ان)?(?![ء-ي]))"
)
_NUMBER = (  # as normalize_match and _ALEF leave a word
    r"(?:one|two|three|four|five|six|seven|eight|nine|ten|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|"
    r"واحد|اثنان|اثنين|ثلاث|اربع|خمس|ست|سبع|ثمان|ثماني|تسع|عشر|عشرين|ثلاثين|اربعين|خمسين|ستين|سبعين|ثمانين|تسعين|مي|مئ|مائ)[هة]?"
)
_THOUSAND = r"(?:k|m|thousand|million|الاف|الف|مليون)"
_PRICE = re.compile(
    rf"{_CURRENCY}\s*\d|\d\s*(?:{_THOUSAND}\s*)?{_CURRENCY}|(?<!\w)(?:{_NUMBER}|{_THOUSAND})\s+(?:{_THOUSAND}\s+)?{_CURRENCY}|"
    r"(?<!\w)(?:دينار|درهم|ريال|دولار|جنيه)(?:ين|ان)(?!\w)"
)
_DATE = re.compile(
    r"(?<!\d)(?:(?:19|20)\d\d[-/.](?:0?[1-9]|1[0-2])[-/.](?:[12]\d|3[01]|0?[1-9])|"
    r"(?:[12]\d|3[01]|0?[1-9])[-/.](?:0?[1-9]|1[0-2])[-/.](?:19|20)\d\d)(?!\d)"
)
_PHONE = re.compile(r"\d(?:[ ().+-]{0,4}\d){6,14}")
_EMAIL = re.compile(r"[\w.+%-]{1,64}@[\w.-]{1,253}\.\w{2,63}")
_HOST = re.compile(r"https?://[^\s/?#,،]+|[\w.-]+")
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
            raise ValueError("Each forbidden X word must be a single word.")
    for site in result.get("allowed_sites", []):
        if "." not in site or any(not re.fullmatch(r"[\w-]{1,63}", label) for label in site.split(".")):
            raise ValueError("Allowed X sites must be domain names, such as example.com.")
    return result


def _link(text, sites):
    allowed = {_clean(site) for site in sites}
    path_end = 0
    for match in _HOST.finditer(text):
        if match.start() < path_end:
            continue
        token = match.group()
        scheme, _, host = token.rpartition("://")
        host = host.rsplit("@", 1)[-1].split(":")[0].strip(".,،!)]")
        _, dot, end = host.rpartition(".")
        if not scheme and not (dot and (valid_cctld.fullmatch(end) or valid_gtld.fullmatch(end)
                                        or end.startswith("xn--") or re.fullmatch(r"\d{1,3}(?:\.\d{1,3}){3}", host))):
            continue
        if not any(host == site or host.endswith("." + site) for site in allowed):
            return token
        path_end = match.end()
        if text[path_end:path_end + 1] in ("/", "?", "#"):
            while path_end < len(text) and not text[path_end].isspace() and text[path_end] not in ",،":
                path_end += 1
    return ""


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
        base = word.removeprefix("ال").translate(_ALEF)
        if base and "ء" <= base[0] <= "ي":
            words.add(base)
            words.update(prefix + base for prefix in ("ال", "وال", "فال", "بال", "كال", "لل", "ولل", "لال"))
    for token in re.findall(r"\w+", plain):
        if token in words:
            return "words", token
    if rules.get("no_prices") and (hit := _PRICE.search(plain)):
        return "no_prices", hit.group()
    if rules.get("no_links") and (url := _link(text, rules.get("allowed_sites", []))):
        return "no_links", url
    if rules.get("no_contacts") and (hit := _EMAIL.search(text) or _PHONE.search(_DATE.sub(" | ", text))):
        return "no_contacts", hit.group()
    if rules.get("no_other_accounts"):
        permitted = {name.lstrip("@").casefold() for name in (recipient, own)}
        for handle in re.findall(r"(?<![a-z0-9_])@([a-z0-9_]+)", text):
            if handle not in permitted:
                return "no_other_accounts", handle
    return None
