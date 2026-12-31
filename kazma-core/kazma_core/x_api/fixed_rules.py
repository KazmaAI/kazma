"""Offline checks on the exact text of automatic X replies."""
from __future__ import annotations

import re
import unicodedata
from typing import Any

from kazma_core.x_api import figures
from kazma_core.x_api._text.extract_urls import extract_urls_with_indices
from kazma_core.x_api.subject_policy import normalize_match

_SWITCHES = {"no_links", "no_other_accounts", "no_prices", "no_contacts"}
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
        if not isinstance(items, list) or any(
            not isinstance(v, str) or len(v.strip()) > 253 for v in items
        ):
            raise ValueError(f"X {key} must be a list of up to 256 nonempty strings.")
        kept = [v.strip() for v in items if v.strip()]
        # Only empty lines is a rule nobody filled in. Read as "no words", it would lift the general list.
        if len(kept) > 256 or (items and not kept):
            raise ValueError(f"X {key} must be a list of up to 256 nonempty strings.")
        result[key] = kept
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


_SIGNS = set("$€£¥₹₽₩₺¢")
_CODES = set("kd kwd usd sar aed eur gbp qar bhd omr egp jod iqd inr jpy cad aud chf cny".split())
_NAMES = {name + suffix for name in
          "dollar dinar riyal rial dirham euro pound buck cent halala penny rupee franc".split()
          for suffix in ("", "s")} | {"fils", "pence", "yen", "yuan"}
_UNITS = "دينار ريال درهم دولار جنيه يورو فلس سنت هلله ليره روبيه".split()
_DUAL = {stem + end for stem in "دينار ريال درهم دولار جنيه يورو فلس هللت ليرت روبيت".split()
         for end in ("ان", "ين")}
_AR_NAMES = set(_UNITS) | _DUAL | set(
    "دنانير دراهم ريالات دولارات جنيهات يوروهات فلوس افلس سنتات هللات ليرات روبيات".split())
_COUNTRIES = set(("kuwaiti us american british saudi emirati qatari bahraini omani egyptian jordanian iraqi "
                  "canadian australian indian japanese european swiss chinese "
                  "كويتي كويتيه امريكي امريكيه سعودي سعوديه اماراتي اماراتيه قطري قطريه بحريني بحرينيه "
                  "عماني عمانيه مصري مصريه اردني اردنيه عراقي عراقيه بريطاني بريطانيه").split())
_EXTRA = set("half quarter billion صفر ست نصف نص ربع مليار مليونين مليونان ملايين احدعشر اثناعشر حدعش اثنعش".split())
_EXTRA.update(("الفي الفا ميتي ميتا مايتي مايتا ميت ستميه ستمايه ثلثميه مليوني ملياري بليون ثلث ارباع "
               "ثلاثتعش تلتعش اربعتعش خمستعش ستعش سبعتعش ثمنتعش ثمانتعش تسعتعش").split())
_TOKEN = re.compile(
    r"(?<![^\W\d_])(?:د\.?\s?ك|د\.\s?ا|د\.\s?ب(?!\.\s?ا)|ر\.\s?[قع]|ج\.\s?م(?!\.\s?ع)|كي\sدي(?!\sاي)|ر\.?\s?س|k\.?\s?d)(?![^\W\d_])\.?|"
    r"\d+(?:[.,٫٬،]\d+)*(?:[km](?![a-z]))?|[^\W\d_]+|[^\s():]")
_EMAIL = re.compile(r"[\w.+%-]{1,64}@[\w.-]{1,253}\.[^\W\d_]{2,63}")
_YEAR = r"(?:19|20)\d{2}"
_DAY = r"(?:0?[1-9]|[12]\d|3[01])"
_MONTH = r"(?:0?[1-9]|1[0-2])"
_SEP = r"[-/.\n]"
_DATE = re.compile(
    rf"(?<!\d)(?:{_YEAR}{_SEP}{_MONTH}{_SEP}{_DAY}|"
    rf"(?:{_DAY}{_SEP}{_MONTH}|{_MONTH}{_SEP}{_DAY}){_SEP}{_YEAR}|{_YEAR}\s?[-/]\s?{_YEAR})(?!\d)")
_TIME = re.compile(r"(?<!\d)(?:[01]?\d|2[0-3]):[0-5]\d(?::[0-5]\d)?(?!\d)")
_GROUPED = re.compile(r"(?<!\d)\d{1,3}(?:[,٬،]\d{3})+(?:[.٫]\d+)?(?!\d)")
_DASHES = str.maketrans("‐‑‒–—―−－", "--------")


def _forms(word):
    for prefix in ("", "و", "ف", "ب", "ل", "ك", "لل"):
        if word.startswith(prefix):
            # After folding, ألفين starts with the same letters as the article.
            stem = word[len(prefix):]
            yield stem
            bare = stem.removeprefix("ال")
            if bare != stem:
                yield bare
            if bare.endswith("ا"):
                yield bare[:-1]


def _kind(word):
    if word[0].isdigit():
        return "amount"
    if word in _SIGNS or word in _CODES:
        return "code"
    if word in _NAMES:
        return "currency"
    if word in {lead + unit for lead in ("ب", "وب") for unit in _UNITS[:6]}:  # "for a dinar"
        return "standalone"
    short = " ".join(word.rstrip(".").split())
    if short == "كي دي" or short.replace(" ", "") in {"د.ا", "د.ب", "ر.ق", "ر.ع", "ج.م"}:
        return "code"
    if short.replace(".", "").replace(" ", "") in {"دك", "رس", "kd"}:
        return "code"
    for form in _forms(word):
        if form in _DUAL:
            return "standalone"
        if form in _AR_NAMES:
            return "currency"
        if form in _COUNTRIES:
            return "country"
        if form in _EXTRA or form == "zero" or figures._number_word(form):
            return "amount"
    return ""


def _prices(text):
    tokens = list(_TOKEN.finditer(text))
    kinds = [_kind(token.group()) for token in tokens]
    for i, kind in enumerate(kinds):
        if kind == "standalone":
            yield tokens[i].span()
        if kind not in ("currency", "code"):
            continue
        found = []
        for step in (-1, 1):
            j = i + step
            if 0 <= j < len(tokens) and kinds[j] == "country":
                j += step
            if step == -1 and j > 0 and tokens[j].group() in ("k", "m") and tokens[j - 1].group()[0].isdigit():
                j += step
            if not 0 <= j < len(tokens) or kinds[j] != "amount":
                continue
            word = tokens[i].group()
            if word.endswith("ريال") and i + 1 < len(tokens) and tokens[i + 1].group() == "مدريد":
                continue
            if (j == i + 1 and kind == "currency"
                    and re.fullmatch(_YEAR, tokens[j].group())):
                continue
            # Prefer a short amount so an adjacent phone survives contact screening.
            long = bool(re.fullmatch(r"\d{7,}", tokens[j].group()) or step == -1 and re.search(
                r"\d[-\s./()\[\]]{1,2}\Z", text[max(0, tokens[j].start() - 3):tokens[j].start()]))
            if not (long and step == 1 and kind == "currency"):
                found.append((long, tokens[min(i, j)].start(), tokens[max(i, j)].end()))
        if found:
            yield min(found)[1:]


def _phone(text, prices):
    # Replace exclusions with a hard boundary so unrelated digit runs cannot join.
    chars = list(text.translate(_DASHES).replace("\r", "\n"))
    for start, end in prices:
        chars[start:end] = "#" * (end - start)
    clean = "".join(chars)
    for pattern in (_DATE, _TIME, _GROUPED):
        clean = pattern.sub(lambda match: "#" * len(match.group()), clean)
    start = end = count = groups = 0
    for group in re.finditer(r"\d+", clean):
        if not count or not re.fullmatch(r"[-\s./()\[\]]{0,2}", clean[end:group.start()]):
            if 7 <= count and (count <= 15 or groups > 1):
                return start, end
            start = group.start()
            if start and text[start - 1] == "+":
                start -= 1
            count = groups = 0
        end = group.end()
        count += len(group.group())
        groups += 1
    if 7 <= count and (count <= 15 or groups > 1):
        return start, end
    return None


def _amount_or_contact(text, rules):
    # A compatibility character may expand to many letters. Map each back once.
    pieces, positions = [], []
    for i, char in enumerate(text):
        if char == "\r" and text.startswith("\r\n", i):
            continue
        part = figures._fold(char).replace("ؤ", "و")
        pieces.append(part)
        positions.extend([i] * len(part))
    folded = "".join(pieces)

    def original(start, end):
        # Without half a pair of direction signs, which would turn the card's own words.
        return re.sub("[\u200e\u200f\u202a-\u202e\u2066-\u2069]", "", text[positions[start]:positions[end - 1] + 1])

    prices = list(_prices(folded))
    if rules.get("no_prices") and prices:
        return "no_prices", original(*prices[0])
    if rules.get("no_contacts"):
        if email := _EMAIL.search(folded):
            return "no_contacts", original(*email.span())
        if phone := _phone(folded, prices):
            return "no_contacts", original(*phone)
    return None


def broken_rule(text, rules, *, recipient, own=""):
    """Return the first broken rule and match. Corruption requires a human decision."""
    try:
        rules = normalize_fixed_rules(rules)
    except ValueError:
        return "invalid_rules", ""
    if not any(rules.values()):
        return None
    original = text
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
    if rules.get("no_prices") or rules.get("no_contacts"):
        return _amount_or_contact(original, rules)
    return None
