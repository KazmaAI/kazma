"""What a research report may cite: the pages the run really read.

The one place that decides which page a citation names and whether the run
read it. The synthesis model is asked to cite its sources, and it can cite a
page no fetch ever returned, or list it under Sources; the report rubric then
compared the body's links with the report's own tail, which held that same
list and the pipeline log's discovery and failure lines, so an unread link
"resolved". Now:

* a page's identity is its address as read (the final address after
  redirects, when the backend established it: :func:`page_identity`); two
  requested addresses that reached one page are one source. Two different
  final addresses are two pages: a host, a port, a trailing slash or a
  query can name another document, and only a redirect seen by the fetch
  is evidence that two addresses name one. Both sides of a comparison --
  the address a citation writes and the address read -- are read by the
  one rule for an address, which merges only what RFC 3986 calls one
  request (:func:`page_identity`): the scheme and host case, the host's
  DNS form (UTS #46 non-transitional: ß, ς and the joiners stay), an IPv6
  address in one spelling, a default port, an escape's hex case, the
  escape of an unreserved character, and a character beyond ASCII written
  as its UTF-8 escapes (RFC 3987, as every client sends it). The escape of
  any other character stays, so ``%28`` is never ``(`` (recheck 3, Y1),
  dot-segments are left as written, and nothing is folded as text is: a
  look-alike of a separator, a ligature or a curled apostrophe is another
  character, and another address (recheck 2, X2);
* every cited link and source file in the body is checked against the run's
  manifest of sources read (:class:`ReadSource`): a page not among them is
  flagged ``not_read``; a passage whose words the page's material (what the
  synthesis was given) does not hold is flagged ``not_supported``, in either
  language. Only comparisons with enough text in the same language count.
  A close match with reversed wording or a changed number is flagged;
* the model's own Sources list is replaced by one made from the manifest,
  and flagged citations are listed in a section of their own before it, in
  the report's language.

Everything here is pure (no I/O): the pipeline reads the material.
"""

from __future__ import annotations

import ipaddress
import logging
import re
from collections import Counter
from dataclasses import dataclass, field
from functools import cache
from urllib.parse import urlsplit, urlunsplit

import idna

from kazma_core.web_acquire.serp import urls_in_prose

__all__ = [
    "CitationReview",
    "Flagged",
    "ReadSource",
    "page_identity",
    "review_citations",
    "split_sources",
    "urls_in_text",
]

logger = logging.getLogger(__name__)

#: An address in running text, only to take it out of a passage's words
#: (the addresses themselves are read by ``serp.urls_in_prose``).
_URL_IN_TEXT = re.compile(r"https?://[^\s<>\"`]+", re.I)
#: RFC 3986's unreserved characters (section 2.3): the only ones whose
#: escape names the same request as the character (section 6.2.2.2).
_UNRESERVED = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")
_HEX_DIGITS = frozenset("0123456789ABCDEFabcdef")
#: Ports a scheme names when it names none.
_DEFAULT_PORTS = {"http": 80, "https": 443}
#: Before the text of an address no parse could read: it names only itself,
#: never a parsed address (no parsed form holds a control character).
_UNPARSED = "\x00unparsed\x00"
#: A source file a passage may cite instead of a link.
_SOURCE_FILE = re.compile(r"(?<![\w-])(?:digest-)?(src-\d+)\.md\b")
#: Where a section ends: the next second-level heading or a rule.
_SECTION_END = re.compile(r"^(?:##\s|(?:---\s*$))", re.M)
#: Require this many words on both sides, including words such as "not".
_JUDGED_TERMS = 4
#: The share of a passage's content words its page's material must hold.
_SUPPORT_SHARE = 0.2
_EXCERPT = 120


def urls_in_text(text: str) -> list[str]:
    """The links in *text*, in order, each exactly as written: a Markdown
    link's destination whole, a bare address with its interior apostrophes
    and balanced brackets, without the punctuation that ends its sentence
    (``serp.urls_in_prose``, the one reader of addresses in prose)."""
    return urls_in_prose(text)


def _target_text(text: str, *, path: bool) -> str:
    """The one normal form of an address's path (*path*) or query, for both
    sides of every comparison, by RFC 3986 section 6.2.2 and nothing more:

    * an escape's hex in upper case (6.2.2.1);
    * the escape of an unreserved character is that character (6.2.2.2) --
      but an escaped dot stays in a path, where it could make a dot-segment;
    * the escape of every other character stays: a delimiter, a
      sub-delimiter (``%28`` is not ``(``: a server may route them apart,
      recheck 3, Y1), ``%`` itself, a control and any byte beyond ASCII;
    * a character beyond ASCII written as itself is its UTF-8 escapes (an
      IRI's address, RFC 3987 section 3.1, as every client sends it), so
      Arabic written as letters or escaped is one request;
    * every ASCII character written stays as written, and dot-segments
      (``/./``, ``/../``) are left alone: clients resolve them differently.

    No Unicode folding: NFKC made the escaped fullwidth solidus of
    ``/chapter%EF%BC%8F1`` a ``/`` (recheck 2, X2). Raises ValueError for
    text no request can carry as written (a ``%`` that starts no escape, a
    control character or a space, a lone surrogate): such an address is
    only itself (:func:`page_identity`)."""
    out: list[str] = []
    at = 0
    while at < len(text):
        char = text[at]
        if char == "%":
            pair = text[at + 1:at + 3]
            if len(pair) != 2 or not set(pair) <= _HEX_DIGITS:
                raise ValueError("a % that starts no escape")
            named = chr(int(pair, 16))
            out.append(named if named in _UNRESERVED and not (path and named == ".") else f"%{pair.upper()}")
            at += 3
            continue
        if char <= " " or char == "\x7f":
            raise ValueError("a control character or a space in an address")
        if char.isascii():
            out.append(char)
        else:
            out.append("".join(f"%{byte:02X}" for byte in char.encode("utf-8")))  # a surrogate raises
        at += 1
    return "".join(out)


def _host(name: str) -> str:
    """A host as the request names it: an IPv6 address in its one spelling
    in its brackets (so its last group is never a port), an ASCII name in
    lower case, and any other name in its DNS form by UTS #46
    non-transitional processing (case and width mapped as a browser maps
    them; ß, ς and the joiners kept, so ``faß.example`` is
    ``xn--fa-hia.example``, never ``fass.example`` -- the IDNA 2003 codec
    of the standard library folded them, recheck 3, R1/N11). A name no
    IDNA processing accepts stays as written: it names only itself."""
    if name.startswith("["):
        literal = name[1:-1]
        try:
            return f"[{ipaddress.IPv6Address(literal).compressed}]"
        except ValueError:
            return name
    if name.isascii():
        return name.lower()
    try:
        return idna.encode(name, uts46=True, transitional=False).decode("ascii")
    except (idna.IDNAError, UnicodeError):
        return name


def _authority(netloc: str) -> tuple[str, str]:
    """``(userinfo, host)`` of *netloc* as written (the case of the host
    kept for :func:`_host`; ``urlsplit``'s ``hostname`` lower-cases it by
    Python's own rules first). The userinfo is part of the request (its
    credentials go in a header): one address with it and one without are
    two."""
    userinfo, at, hostport = netloc.rpartition("@")
    if hostport.startswith("["):
        host = hostport[:hostport.index("]") + 1] if "]" in hostport else hostport
    else:
        host = hostport.partition(":")[0]
    return (userinfo + at, host)


def page_identity(url: str) -> str:
    """The page an address names, for comparing two exact addresses: the
    scheme in lower case, the userinfo kept, the host as the request names
    it (:func:`_host`), the port unless it is the scheme's default, no
    fragment (never sent), an empty path as ``/``, and the path and query
    in their normal form (:func:`_target_text`); a ``?`` with nothing
    after it stays (RFC 3986 section 6.2.3). Nothing else is merged:
    ``www.``, a trailing slash, a port, a reserved character's escape and
    the query can each name another page, and the run has no evidence that
    they do not. An address no parse can read is only itself. Prose
    punctuation is the reader's to take off (:func:`urls_in_text`), never
    this rule's: a receipt's address is exact."""
    raw = (url or "").strip()
    try:
        if any(char <= " " or char == "\x7f" for char in raw):
            raise ValueError("urlsplit drops a tab or a newline: the address is only itself")
        parts = urlsplit(raw)
        port = parts.port
        userinfo, name = _authority(parts.netloc)
        host = _host(name)
        scheme = parts.scheme.lower()
        if port is not None and _DEFAULT_PORTS.get(scheme) != port:
            host = f"{host}:{port}"
        path = _target_text(parts.path or ("/" if host else ""), path=True)
        query = _target_text(parts.query, path=False)
        userinfo = _target_text(userinfo, path=False)
    except ValueError:
        return _UNPARSED + raw
    identity = urlunsplit((scheme, userinfo + host, path, query, ""))
    if not query and "?" in raw.partition("#")[0]:
        identity += "?"  # an empty query is still a query
    return identity


def _sources_heading() -> re.Pattern[str]:
    """The Sources heading in every language a report is written in: the
    report's own word for it (``research_synthesize.REPORT_WORDS``)."""
    from kazma_core.tools.research_synthesize import REPORT_WORDS

    names = "|".join(sorted({re.escape(words["sources"]) for words in REPORT_WORDS.values()}))
    return re.compile(rf"^##\s+({names})\b.*$", re.I | re.M)


def split_sources(text: str) -> tuple[str, str, str]:
    """``(body, sources section, rest)``: the body is everything before the
    last Sources heading (in either language), the section runs from that
    heading to the next second-level heading or rule, and the rest is what
    follows (the claims and the pipeline log). Without the heading, the
    whole text is body."""
    text = text or ""
    found = list(_sources_heading().finditer(text))
    if not found:
        return text, "", ""
    cut = found[-1]
    tail = text[cut.end():]
    end = _SECTION_END.search(tail)
    if end is None:
        return text[: cut.start()], tail, ""
    return text[: cut.start()], tail[: end.start()], tail[end.start():]


@dataclass(frozen=True)
class ReadSource:
    """One source the run read and gave to the synthesis.

    *url*: the page as read (its final address when known); *aliases*: other
    addresses that reached the same page (the one asked for, a duplicate's);
    *path*: its saved extract; *material*: the text the synthesis was given
    for it (its digest); *identity_known*: False when the backend did not
    establish where the request ended (the address asked for stands in)."""

    url: str
    path: str = ""
    material: str = ""
    aliases: tuple[str, ...] = ()
    identity_known: bool = True

    def identities(self) -> set[str]:
        return {page_identity(u) for u in (self.url, *self.aliases) if u}

    def file_key(self) -> str:
        found = _SOURCE_FILE.search(self.path.replace("\\", "/").rsplit("/", 1)[-1])
        return found.group(1) if found else ""


@dataclass(frozen=True)
class Flagged:
    """A citation needing attention, its report_words reason and a bounded excerpt."""

    cited: str
    reason: str
    passage: str


@dataclass
class CitationReview:
    """*checked* and *agreed* count comparisons per occurrence: an unread link and a skipped comparison are in
    neither. *cited* holds the distinct agreeing URLs."""

    text: str
    flagged: list[Flagged] = field(default_factory=list)
    cited: set[str] = field(default_factory=set)
    checked: int = 0
    agreed: int = 0
    not_compared: list[Flagged] = field(default_factory=list)


def _passages(body: str) -> list[str]:
    """The body's passages: paragraphs, and each list item and table row on its own."""
    body = re.sub(r"```.*?```", "", body or "", flags=re.S)
    out: list[str] = []
    for block in re.split(r"\n\s*\n", body):
        current: list[str] = []
        for line in block.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if re.match(r"(?:[-*+]|\d+[.)])\s|\|", stripped) and current:
                out.append(" ".join(current))
                current = []
            current.append(stripped)
        if current:
            out.append(" ".join(current))
    return out


_SENTENCE = re.compile(r"(?<=[.!?؟;؛])\s+|\n+")
#: "It opens in 2031. (link) Trains ...", "... 2031. [Title](link) Trains ...": the link belongs to the sentence before it.
_LINK_AFTER = re.compile(r"([.!?؟;؛])((?:\s*(?:\([^()\[\]\n]{1,30}:\s)?[(\[*]*(?:(?<=\[)[^\[\]\n]{1,80}\]+\()?"
                         r"(?:https?://|(?:digest-)?src-\d+\.md)\S*+)++)(?!\s+[a-z])")
#: The title or "Source:" of a link that closes a sentence is no word of the claim.
_CREDIT = re.compile(r"(?:\([^()\[\]\n]{1,30}:\s*)?(?:\[{1,3}[^\[\]\n]{1,80}\]+\([\s),;|*]*)++|(?:\([^()\[\]\n]{1,30}:\s*$)")
#: Not words: a thousands mark, "No." before a number, "ما" in "ما بين" and the zeros of 03, 2.500 and 2.0.
_NOISE = re.compile(r"(?<=\d)[,٬](?=\d{3}(?!\d))|\bNo\.? ?(?=\d)|\bو?ما(?=\s+بين\b)|(?<![\d.,٫])[0٠]+(?=[1-9١-٩])"
                    r"|(?:(?<=[.٫]\d)|(?<=[.٫]\d\d)|(?<=\d)[.٫](?=[0٠]{1,2}(?!\d)))[0٠]+(?!\d)")
_PATH = re.compile(r"[\w./\\-]+")
# Whole words, after fold_for_search. Each row names one axis and its two ends.
_PAIRS = (
    ("permit permits permitted allow allows allowed",
     "forbid forbids forbidden ban bans banned prohibit prohibits prohibited"),
    ("required mandatory compulsory", "optional"), ("before", "after"), ("more", "less fewer"),
    ("open opens opened", "closed closes close"),
    ("rose rise rises risen increase increases increased grew grow grows higher",
     "fell fall falls fallen decrease decreases decreased decline declined drop dropped lower"),
    ("يسمح تسمح مسموح مسموحه", "يمنع تمنع ممنوع ممنوعه"), ("قبل", "بعد"), ("اكثر", "اقل"),
    ("الزامي الزاميه اجباري اجباريه مطلوب مطلوبه", "اختياري اختياريه"),
    ("مفتوح مفتوحه يفتح تفتح فاتح", "مغلق مغلقه يغلق تغلق مسكر مسكره"),
    ("ارتفع ارتفعت يرتفع ترتفع ارتفاع زاد زادت نما نمت اعلي",
     "انخفض انخفضت ينخفض تنخفض انخفاض تراجع تراجعت هبط هبطت انكمش انكمشت ادني"),
)
_SIDE = {w: (axis, sign) for axis, row in enumerate(_PAIRS) for sign, group in enumerate(row) for w in group.split()}


def _reading(sentence: str) -> tuple[list[str], list[int]]:
    """Keep negations at the word they modify, even when the index drops them. "30-day" holds a figure."""
    from kazma_core.documents.arabic import fold_for_search
    from kazma_core.memory.clause_subject import _negates
    from kazma_core.memory.denial_adds import _MORE_NEGATIONS
    from kazma_core.memory.query_terms import text_words

    tokens = text_words(re.sub(r"(?<=\d)-|-(?=\d)", " ", fold_for_search(_NOISE.sub("", sentence))))
    plain, denied = list[str](), list[int]()
    for i, token in enumerate(tokens):
        following = tokens[i + 1] if i + 1 < len(tokens) else ""
        if token in _MORE_NEGATIONS or _negates(token, following, tokens[i - 1] if i else ""):
            if following in {"only", "just", "فقط"}:
                continue
            if token == "cannot":
                plain.append("can")
            if plain and plain[-1] in {"does", "do", "did"}:
                plain.pop()
            denied.append(len(plain))
        else:
            if len(token) >= 6 and token.startswith("ما") and token.endswith("ش"):
                denied.append(len(plain))
                token = token[2:-1]
            elif i and tokens[i - 1] == "ما" and token.endswith("ش"):
                token = token[:-1]
            plain.append(token)
    return plain, denied


def _direction(left: list[str], right: list[str], denied: list[int], page_denied: list[int], figures: set[str]) -> str:
    """A reversal needs the same subject and context in the same order. Looser wording can only withhold agreement."""
    from kazma_core.memory.event_text import _stem

    if left == right and denied == page_denied:
        return "agree"
    if len(left) == len(right):
        changes = [i for i, (x, y) in enumerate(zip(left, right)) if x != y]
        if len(denied) + len(page_denied) == 1:
            at = (denied or page_denied)[0]
            same_verb = changes == [at] and left[at].isascii() and _stem(left[at]) == _stem(right[at])
            if at < len(left) and (same_verb or not changes):
                return "opposite"
        if len(changes) == 1 and denied == page_denied:
            x, y = left[changes[0]], right[changes[0]]
            if x.isdecimal() and y.isdecimal():
                return "number"
            if x in _SIDE and _SIDE.get(y) == (_SIDE[x][0], 1 - _SIDE[x][1]):
                return "opposite" if not denied else "unclear"
    # A qualification after the complete claim ("... but not on Fridays").
    if not denied and page_denied and set(left) <= set(right[:page_denied[0]]):
        return "agree"
    if len(denied) != len(page_denied) or (left == right and denied != page_denied):
        return "unclear"
    sides = {_SIDE[w] for w in left if w in _SIDE}
    if any((axis, 1 - sign) in sides for axis, sign in (_SIDE[w] for w in right if w in _SIDE)):
        return "unclear"
    # A figure can stand in another sentence of the page than the words do, unless theirs has figures of its own.
    own = {w for w in right if w.isdecimal()}
    return "agree" if all(w in (own or figures) for w in left if w.isdecimal()) else "unclear"


def _page(material: str) -> tuple[str, str, list[tuple[list[str], list[int]]], set[str]]:
    """A page's own words, their language, its sentences and its figures."""
    from kazma_core.language_lock import language_by_words
    from kazma_core.memory.query_terms import content_terms
    from kazma_core.safety.prompt_fence import fenced_parts

    # The digest's English header, footer and chunk numbers are not evidence.
    parts = [body for _, _, source, body in fenced_parts(material) if source.startswith("research_digest:")]
    if parts:
        material = re.sub(r"(?m)^- \*\*\[\d+\]\*\* ", "", "\n".join(parts)).strip()
        # digest_research_file can repeat a short page as its own heading.
        half = material[:len(material) // 2]
        material = half if material == f"{half} {half}" else material
    material = _URL_IN_TEXT.sub(" ", material)
    if len(material.split()) < _JUDGED_TERMS or len(content_terms(material)) < 2:
        return "", "", [], set()
    sentences = [_reading(s) for s in _SENTENCE.split(material) if s.strip()]
    return material, language_by_words(material), sentences, {w for s, _ in sentences for w in s if w.isdecimal()}


def _compare(words: str, passage: str, page: tuple[str, str, list[tuple[list[str], list[int]]], set[str]]) -> str:
    """What the page says about the sentence *words* of *passage*."""
    from kazma_core.language_lock import language_by_words
    from kazma_core.memory.query_terms import content_terms, coverage, normalised_once

    material, language, sentences, figures = page
    left, denied = _reading(words)
    terms = content_terms(words)
    if not material or len(words.split()) < _JUDGED_TERMS or not terms:
        return "short"
    if language_by_words(words) != language:
        return "language"
    with normalised_once():
        if coverage(terms, material, asked=words) < _SUPPORT_SHARE:
            # "This matters for planning (link)." leans on the sentences around it.
            around = coverage(content_terms(passage), material, asked=passage)
            return "unclear" if around >= _SUPPORT_SHARE else "short" if len(terms) < _JUDGED_TERMS else "not_supported"
    # Rank without the disputed direction or figure: two conflicting statements on one subject tie.
    wanted = {w for w in left if w not in _SIDE and not w.isdecimal()}
    best, outcomes = 0, set[str]()
    for right, page_denied in sentences:
        score = len(wanted.intersection(right))
        if score > best:
            best, outcomes = score, set()
        if score == best:
            outcomes.add(_direction(left, right, denied, page_denied, figures))
    return outcomes.pop() if len(outcomes) == 1 else "unclear"


def _excerpt(passage: str) -> str:
    text = _URL_IN_TEXT.sub("", passage)
    text = re.sub(r"\s+", " ", text).strip(" -*")
    return text if len(text) <= _EXCERPT else text[: _EXCERPT - 1].rstrip() + "…"


def _written_whole(url: str) -> str:
    """*url* written so the one reader of addresses (:func:`urls_in_text`)
    reads it back whole wherever it stands: bare when it does, else as an
    autolink (``<url>``). Bare, ``/study!`` was read back as ``/study``, and
    the rubric checked a citation against an address the run never read
    (recheck 2, X4)."""
    if urls_in_prose(f"({url}),") == [url] or any(mark in url for mark in "<> \t\n"):
        return url
    return f"<{url}>"


def _sources_section(sources: list[ReadSource], words: dict[str, str]) -> str:
    lines = [f"## {words['sources']}", ""]
    for number, source in enumerate(sources, 1):
        line = f"{number}. {_written_whole(source.url)}"
        if source.path:
            line += f" — `{source.path}`"
        others = [alias for alias in source.aliases if page_identity(alias) != page_identity(source.url)]
        if others:
            line += f" ({words['reached_from']}: " + ", ".join(map(_written_whole, others)) + ")"
        if not source.identity_known:
            line += f" ({words['address_unconfirmed']})"
        lines.append(line)
    if not sources:
        lines.append(f"_{words['no_sources']}_")
    return "\n".join(lines) + "\n"


def _review_section(review: CitationReview, words: dict[str, str]) -> str:
    # Why, and how many: an Arabic report over English pages would repeat itself here.
    why = " · ".join(f"{words[r]}: {n}" for r, n in Counter(f.reason for f in review.not_compared).most_common())
    line = words["comparison"].format(review.agreed, len(review.not_compared)) + (f" ({why})." if why else ".")
    lines = [f"## {words['review']}", "", line]
    lines += ["", f"### {words['unbacked']}", ""] if review.flagged else []
    for item in review.flagged:
        reason = words[item.reason]
        cited = _written_whole(item.cited) if item.cited.lower().startswith(("http://", "https://")) else item.cited
        lines.append(f"- {cited} — {reason}: “{item.passage}”")
    return "\n".join(lines) + "\n"


def review_citations(text: str, sources: list[ReadSource], *, words: dict[str, str]) -> CitationReview:
    """Check *text*'s citations against *sources* (the pages read), replace
    its Sources list with the manifest's, and list what it cites that they
    do not back. *words*: the report's own words in its language
    (``research_synthesize.report_words``)."""
    body, _model_sources, rest = split_sources(text)
    by_identity: dict[str, ReadSource] = {}
    by_file: dict[str, ReadSource] = {}
    for source in sources:
        for identity in source.identities():
            by_identity.setdefault(identity, source)
        if source.file_key():
            by_file.setdefault(source.file_key(), source)
    review = CitationReview(text="")
    page = cache(_page)  # One digest per page, held only for this review.
    for passage in _passages(body):
        previous = ""
        for sentence in _SENTENCE.split(_LINK_AFTER.sub(r"\2\1", passage)):
            prose = _URL_IN_TEXT.sub(" ", sentence)
            claim = _SOURCE_FILE.sub(" ", _PATH.sub(lambda p: " " if _SOURCE_FILE.search(p[0], 1) else p[0], prose))
            claim = _CREDIT.sub(lambda m: "" if m.end() == len(m.string) else m[0], claim)
            previous = claim.strip(" -*`().<>[]|") or previous
            cited = [(url, by_identity.get(page_identity(url))) for url in urls_in_text(sentence)]
            cited.extend((m[0], by_file.get(m[1])) for m in _SOURCE_FILE.finditer(prose))
            for name, source in cited:
                reason = _compare(previous, _URL_IN_TEXT.sub(" ", passage), page(source.material)) if source else "not_read"
                item = Flagged(name, reason, _excerpt(previous))
                if reason in {"short", "language", "unclear"}:
                    review.not_compared.append(item)
                    continue
                review.checked += source is not None
                if reason == "agree" and source:
                    review.cited.add(source.url)
                    review.agreed += 1
                elif item not in review.flagged:
                    review.flagged.append(item)
    parts = [body.rstrip(), ""]
    if review.agreed or review.not_compared or review.flagged:
        parts += [_review_section(review, words)]
    parts += [_sources_section(sources, words)]
    if rest.strip():
        parts += [rest.strip(), ""]
    review.text = "\n".join(parts)
    return review
