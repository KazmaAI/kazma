"""What an approval card may show of a tool call's arguments.

One redactor for every approval card: the chat graph's card on Telegram,
Discord and Slack (``kazma_gateway.agent_handler.hitl``), the swarm bus's card
(``kazma_core.swarm.approval_card``) and the Swarm page's view of a bus request
(``swarm.shared_approvals.describe``). Audit 2026-11-10: the bus card posted
every argument verbatim to every chat platform, and the chat card's own list
of names (``token``, ``password``...) missed compound names --
``access_token``, ``client_secret``, ``bot_token``,
``aws_secret_access_key`` -- and ``vault_store``'s ``value``.

Built on the product's maskers: a member is hidden when its NAME is a secret by
the Settings masker's rule (``config_mask.key_is_secret``), is one of the few
names a card always hid (headers, cookies, a child's environment), or is a
secret argument of its tool (:data:`SECRET_ARGUMENTS`); every other string has
its URL passwords masked (``url_credentials.mask_url_credentials_deep``).
Every argument NAME stays on the card (SW-S03), and a card's sha256 footer
still hashes the REAL arguments, so what is approved can be checked against
what runs.

The approval record keeps the same view (2026-11-11): the gate registry
(``safety.hitl_gates``) stores a call's arguments as a card shows them, its
payload with every call's arguments masked (:func:`redacted_gate_payload`),
its free text through :func:`redact_text`, and :func:`arguments_digest` of
the REAL arguments. It stored them raw, credentials included.

What a card's text cannot show is shown as a mark (2026-12,
:func:`visible_marks`): a character that is not drawn (a zero-width space)
or that changes the order text is drawn in (a right-to-left override) made
``rm -rf ~/<RLO>txt.sh`` read ``rm -rf ~/hs.txt`` on the web card, and a
chat app draws it the same way. A tool that runs a command or code is
approved only where its arguments are read whole (:func:`deny_only_when_cut`):
a card cut at its budget offers Deny alone.

In a command, code or a draft a mask covers a plain value only (:func:`_plain_value`):
the quote, bracket or operator after it stays on the card, and a card whose mask
covers more than a value offers Deny alone too (:func:`covered_notes`).
"""

from __future__ import annotations

import ast
import hashlib
import io
import json
import re
import tokenize
import unicodedata
import warnings
from collections.abc import Callable
from contextlib import suppress
from typing import Any

from kazma_core.errors import _AR_LABELS, _LABEL_AND_SEPARATOR

__all__ = [
    "HIDDEN",
    "SECRET_ARGUMENTS",
    "SECRET_WHEN_NAMED",
    "arguments_digest",
    "as_written",
    "card_parts",
    "covered_notes",
    "deny_only_when_cut",
    "fence_safe",
    "mask_notes",
    "plain_card",
    "redact_arguments",
    "redact_gate",
    "redact_text",
    "redacted_arguments_json",
    "redacted_gate_payload",
    "visible_marks",
]

#: Letters that are drawn as nothing (Hangul fillers); every format
#: character (Unicode category Cf: zero-width, bidi controls, soft hyphen,
#: tags) is marked too, half a character (Cs: no app takes a text with one),
#: and every control character and line break that is not drawn: a patch with
#: U+0085 in it wrote a line that ran, and the card showed it as the end of
#: the comment before it (2026-12-26).
_BLANK_LETTERS = frozenset({0x115F, 0x1160, 0x3164, 0xFFA0})
_NOT_DRAWN = frozenset({"Cf", "Cs", "Cc", "Zl", "Zp"})


def _hidden_char(ch: str) -> bool:
    return ch not in "\n\t" and (unicodedata.category(ch) in _NOT_DRAWN or ord(ch) in _BLANK_LETTERS)


def visible_marks(text: str) -> tuple[str, int]:
    """*text* with every character a card would not show -- or would show
    in another order -- written as ``⟨U+XXXX⟩``, and how many there were.
    The card shows it; what runs is the call's own text."""
    if "\r\n" in text:  # the line end of a Windows file, which is drawn
        pieces = [visible_marks(piece) for piece in text.split("\r\n")]
        return "\r\n".join(shown for shown, _ in pieces), sum(count for _, count in pieces)
    if not any(_hidden_char(ch) for ch in text):
        return text, 0
    out: list[str] = []
    marked = 0
    for ch in text:
        if _hidden_char(ch):
            out.append(f"⟨U+{ord(ch):04X}⟩")  # ⟨U+XXXX⟩
            marked += 1
        else:
            out.append(ch)
    return "".join(out), marked


def fence_safe(text: str) -> str:
    """*text* that cannot end a chat card's code block (a zero-width space breaks
    every run of three backticks). Past a closed block text is live markup: a
    Discord ``||spoiler||`` hides what the person is asked to approve. One breaks
    ``<@id>`` too: an id in a call pings nobody and is read as it stands."""
    return re.sub("``(?=`)|<(?=@)", "\\g<0>\u200b", text)


def plain_card(text: str) -> str:
    """A card's *text* without the marks of :func:`as_written`."""
    return re.sub("[\u2061\u2062]", "", text)


def as_written(words: str) -> str:
    """*words* (a call's arguments, a draft) every app shows as they are, between two characters none draws."""
    return f"\u2061{plain_card(words)}\u2062"


def card_parts(text: str) -> list[str]:
    """A card's *text*: Kazma's words, a call's own, Kazma's, and so on in turn."""
    return [plain_card(part) for part in re.split("\u2061([^\u2061\u2062]*)\u2062", text)]


#: Tools whose arguments are the list of what they will do: each line is
#: something the person agrees to, and a cut list hides some of it.
_LISTS_ITS_EFFECTS = frozenset({"file_restore"})


def deny_only_when_cut(tool: str) -> bool:
    """Whether a card for *tool* cut at its budget may only be denied: a
    tool that runs a command or code (effect EXEC, ``safety.side_effects``),
    where the hidden tail of a chained command is the difference between a
    copy and a wipe, one whose card lists what it changes
    (``_LISTS_ITS_EFFECTS``), where a hidden line can be a file it deletes,
    and one that publishes a saved draft, whose words are what is approved.
    The text said "Do NOT approve this from chat" and the button approved
    (2026-12)."""
    from kazma_core.safety.commitment.proposals import is_proposal_tool
    from kazma_core.safety.side_effects import EffectKind, get_effect_profile

    name = str(tool or "")
    return name in _LISTS_ITS_EFFECTS or is_proposal_tool(name) or get_effect_profile(name).effect is EffectKind.EXEC


#: What a hidden value reads as.
HIDDEN = "[hidden]"

#: Tool -> the arguments that are secrets whatever they are called.
SECRET_ARGUMENTS: dict[str, frozenset[str]] = {
    "vault_store": frozenset({"value"}),
}

#: Tool -> (the argument naming a setting, the argument holding its value):
#: the value is hidden when the setting it names is a secret
#: (``config_mask.key_is_secret``). ``config_save(key="llm.api_key",
#: value="sk-...")`` showed the key on every card and stored it in the
#: approval record (2026-11-15).
SECRET_WHEN_NAMED: dict[str, tuple[str, str]] = {
    "config_save": ("key", "value"),
}

#: Names a card always hid that are not credentials by the Settings rule: a
#: request's headers and cookies, a child process's environment.
_ALWAYS_HIDDEN = frozenset({"header", "headers", "cookie", "cookies", "env"})

_MAX_DEPTH = 12


def _is_secret_key(name: Any) -> bool:
    from kazma_core.security.config_mask import key_is_secret

    lowered = str(name).strip().lower()
    return lowered in _ALWAYS_HIDDEN or key_is_secret(lowered)


#: Arguments that hold Python or JavaScript, where a bare word is a name or a call. Any other text is read as a command.
_CODE_ARGUMENTS = frozenset({"code", "expression", "javascript", "js", "python"})

#: One plain value: a mask or a word.
_WORD = r"(?P<word>\*+|(?:\d{6,}+:)?\w[\w.+/~@%-]*+={0,2})"
_SCHEME = r"(?i:bearer|basic|token|bot)[ \t]++"
_LABEL = r"(?i:password|passwd|secret|api[_-]?key)"
_PLAIN = re.compile(f"(?:{_SCHEME})?{_WORD}?")
#: What the name of a key or a password ends in. Any other may be a program's, a file's or a place's, or what is done.
_KEY_NAME = re.compile(r"(?i:password|passwd|passphrase|pass|pwd|pat|pin|secret|token|key|jwt|bearer|sig(?:nature)?|credentials?|"
                       r"authorization)[_-]?\d{0,2}\Z")
#: What a mask may cover: a label or a member's name, one plain value, and then only the closing quote, brackets and
#: operators that are the command's own.
_ONE_VALUE = re.compile(
    r"""(?P<head>(?P<member>["'])(?:[\w.-]{0,60}+|""" + _AR_LABELS + r""")\\?(?P=member)\s*+[:\uFF1A]\s*+|"""
    + _LABEL_AND_SEPARATOR + r"\s*+|" + _LABEL + r"""[ \t]++)?(?P<open>\\?["'])?""" + f"(?P<scheme>{_SCHEME})?{_WORD}?"
    + r"""(?(open)(?P=open))(?P<rest>[])},;:&|\\'"]*+)""")

#: Where a plain value stands, read up to its start: in an address, as a member of ``{...}``, after ``name=``, in code.
_SIGN_IN = re.compile(r"://(?:[^\s/]*:)?\Z")
_QUERY = re.compile(r"[?&][\w.-]*=\Z")
_MEMBER = re.compile(r"""[{,]\s*\\?["'][^"'\\\n]+\\?["']\s*[:\uFF1A]\s*\\?\Z""")
#: Where a command begins whichever shell reads it. cmd gives the command before it what follows ``;`` and ``^&``, so a
#: ``;`` counts only after words that use no file (``cd app; API_KEY=...``).
_QUIET = r"[ \t]*+(?:cd|echo|export|set)\s"
_PIECE = r"""(?:"[^"\n&|;]*+"|[^"\n&|;])*+;"""
_BEGINS = rf"(?:\A|(?<![\^\r])(?:[|&]|\r?\n))(?:{_QUIET}{_PIECE}(?:{_PIECE})*+)?"
_SETTING = re.compile(
    _BEGINS + r"""[ \t]*+(?:(?:export|set|env|echo)[ \t]++|mysql[ \t]++--(?=password=))?"""
    r"""(?:\w++=[\w./+-]++[ \t]++)*+["']?[^\W\d]\w*+=\Z""")
_CONNECTION = re.compile(r"""["'](?:\w++=[\w./+-]++[ \t]++)*+[\w-]++=\Z""")
_CALL_AFTER = re.compile(r"(?:\s|\\\r?\n)*+\(")
_IN_CODE = re.compile(r"[\w\]][ \t]*[=:][ \t]*\Z")
#: and the name it is given to, as a member's or as it stands. In an address ``key``, ``code`` and ``state`` may name
#: what is asked for.
_NAME = re.compile(r"""(?:["'](?P<member>[^"'\\\n]{1,60})\\?["']\]?|(?P<name>[\w.-]{1,60}))[ \t]*[=:,\uFF1A][ \t]*\\?["']?(?:"""
                   + _SCHEME + r")?\Z")
_ASKED_FOR = re.compile(r"(?i)(?<!api)(?<!api[_-])(?:key|code|state)=\Z")
#: In quotes also as the header or the phrase that the quotes hold, and in SQL.
_AUTHORIZATION = re.compile(
    r"""(?i:["'](?:proxy-)?authorization(?::\s*|\\?["']\s*[:,]\s*\\?["'])|\bauthorization\s*[=:]\s*["'])""" + _SCHEME + r"\Z")
_PHRASE = re.compile(r"(?:[\w-]{1,60}:|[\w-]{0,60}" + _LABEL_AND_SEPARATOR + r"(?<!=))[ \t]{1,9}")
_CURL_HEADER = re.compile(r"(?:\A|[;&|\n])[^\S\n]*+curl\s(?:[^\n;|&]*\s)?(?:-H|--header)[\s=]*[\"'][\w-]+:\Z")
_SQL = re.compile(r'(?i:(?:alter|create) (?:user|role) ["\w]{1,60} with password) ')
#: In a command outside quotes also after PowerShell's ``$name =``, and after the option that takes docker's password.
#: Another shell, or a program started without one, reads both as words of the command before them: there only ``cd``,
#: PowerShell's own commands and its variables may stand before ``$name``, and nothing that sets a variable elsewhere.
_VARIABLE = re.compile(r"""\A(?:\s*+(?:cd\s|\$[A-Za-z]|[A-Z][a-z]+-[A-Z])(?:"[^"\n`$]*+(?<!\\)"|'[^'\n]*+'|[^"'\n;|&{}`(),])*+"""
                       r"""(?<!\\)[;\n])*+\s*+\$[A-Za-z][\w.:]*+\s*=\s*\Z""")
_IN_ADDRESS = re.compile(r"""://[^\s'"`;|<>]*+\Z""")
#: and what takes JSON with a blank in it between single quotes, which cmd and a program without a shell don't read.
_TAKES_JSON = re.compile(r"""(?:\A|(?<!\^)[;&|\n])[^\S\n]*+(?:curl|wget|https?|echo|printf|jq|gh|aws)\s"""
                         r"""(?:"[^"]*+"|'[^']*+'|\\\r?\n|[^"'\n;&|])*+\Z""")
_LOGIN = re.compile(rf"(?:\A|&&|\A{_QUIET}[^^]*(?<![\\`^,\r])(?:[&|]|\r?\n))(?:{_QUIET}{_PIECE}(?:{_PIECE})*+)?"
                    r"[^\S\n]*+(?:docker|podman)\s+login\s[^\n;|&<>()`'\"]*(?<=\s)(?:-p|--password)[ \t]+\Z")
#: What a label is followed by that is surely no secret, so the card shows it: a value read from the environment by
#: its name, and the first word of a block (``if not password:`` and ``raise`` on the next line).
_NO_SECRET = re.compile(
    r"""\w+\s*[=:]\s*os\.(?:getenv\(|environ\.get\(|environ\[)(['"])(?:[A-Z][A-Z0-9_]{0,60}_(?:KEY|TOKEN|SECRET|PASS(?:WORD)?)|"""
    r"""[A-Z]{1,20}(?:_[A-Z]{1,20}){0,5})\1(?:,|[)\]][)\]},;:]{0,8})|\w+:[^\S\n]*+\n\s*+(?:raise|return|pass|continue|break)""")
#: The same in code, outside quotes. Names, numbers too short for a secret, nothing between quotes but a question to the
#: person or a file's path:
_CODE_WORDS = (r"""(?:(?:input|getpass)\(f?["'][^\W\d]*+[:?\u061F](?:["']|\Z)|(?:open|Path)\((["'])(?:[\w.~-]{0,24}+/){0,12}+[\w.~-]{1,24}"""
               r"""\.(?:txt|json|ya?ml|toml|ini|env|key|pem)\1|(?<!["'])(?:""|'')(?!["'])|\d{1,3}(?!\w|,\d)|[A-Za-z_]++(?!\d)|[][().,:;])""")
#: a value that is a call, and a comparison;
_CALL = re.compile(_LABEL_AND_SEPARATOR + r"""(?<==)(?:=|\s*+(?=(?:""|'')?[A-Za-z_.]++\()""" + _CODE_WORDS + "++)")
#: and the next line after a condition, which may print a word.
_CONDITION = re.compile(r"\b(?:if|elif|while)\b[^\n]*+\Z")
_NEXT_LINE = re.compile(
    _LABEL_AND_SEPARATOR + r"""(?<=:)[^\S\n]*+\n\s*+(?:print\(f?["'][^\W\d]*+[.!?\u061F]?+(?:["']\)?)?|""" + _CODE_WORDS + "++)")
#: a value that is no word of its own, or its type;
_CONSTANT = re.compile(_LABEL_AND_SEPARATOR + r"[ \t]*+(?:None|True|False|null|undefined|str|bytes|int|bool|Any|Optional\[str\]|\d{1,3}(?!\w))"
                       r"""[])},;:]*+""")
#: and a value read by its name: ``%s``, ``$NAME`` where a shell reads it, ``{name}`` in an f-string, ``${name}``.
_REFERENCE = re.compile("(?:" + _LABEL_AND_SEPARATOR + r"""[ \t]*+)?(?:(?P<any>%s)|"?(?:(?P<shell>\$[A-Za-z_]++)|(?P<both>\$\{[A-Za-z_]++\})|"""
                        r"""(?P<code>\{[A-Za-z_]++\})))[])},;:&|\\'"`]*+""")
_F_STRING = re.compile(r"(?i)(?:fr?|rf)(?:\"\"|'')?\Z")
#: A hidden value in an address ends at ``&`` where each parameter after it is one of these, which hold no secret.
_KEPT = "\ufdd0(\\d+)\ufdd0"
_PARAMETERS = re.compile(rf"""[\w-]+=\*{{4}}(?P<kept>{_KEPT})?(?P<after>(?:&(?:page|per_page|limit|offset|q|lang|format|sort|order|fields|"""
                         r"""units|city|x|y)=[^\s&"']*+)*+[])}"',;]*+)""")
#: The marks after a value.
_AFTER = re.compile(r"""(?<=\*{4})[])},;:&|\\'"]+""")
_QUOTE_OR_COMMENT = re.compile(r"""\\.|['"\n]|(?<!\S)#""", re.DOTALL)


def _quote_at(text: str, at: int, end: int, opened: int) -> tuple[int, int]:
    """Read *text* from *at* to *end*, or just past a character escaped there, where the quote or comment that began
    at *opened* (-1 for none) is open: how far, and where what is open then began."""
    while (found := _QUOTE_OR_COMMENT.search(text, at, end + 1)) and found.start() < end:
        mark, at, quote = found[0], found.end(), text[opened] if opened >= 0 else ""
        if quote == "#":
            opened = -1 if "\n" in mark else opened
        elif mark[0] == "\\":
            at -= quote == "'"  # a shell reads no escape there
        elif mark != "\n" and quote in ("", mark):
            opened = -1 if quote else found.start()
    return max(at, end), opened


#: A word that is hidden may be what an alias runs, or decoded to code where the text names an encoding of its own.
_NEVER_HIDDEN = re.compile(r"(?im)alias|^[^#\n]*+#[^\n]*?coding[:=](?![ \t]*utf-?8(?![\w.-]))")


def _is_python(text: str) -> bool:
    """Whether *text* is read as Python, each line ending as the card shows it."""
    if re.search(r"\r(?!\n)|[\f\0]", text):
        return False
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", SyntaxWarning)
            warnings.simplefilter("ignore", DeprecationWarning)
            ast.parse(text)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return False
    return True


def _fixed_words(text: str) -> list[tuple[int, int, int, bool]]:
    """Where Python reads a comment, or what a string holds as it stands (not in the braces of an f-string, where a name
    is run), in *text*: each with the last quote, or the ``#``, that begins it. [] where it reads none."""
    lines = [0, *(line.end() for line in re.finditer("\n", text)), len(text)]
    found: list[tuple[int, int, int, bool]] = []
    begun: list[int] = []
    with suppress(SyntaxError, tokenize.TokenError, IndexError, UnicodeError):
        for token in tokenize.generate_tokens(io.StringIO(text.replace("\ufdd0", "_")).readline):
            kind = tokenize.tok_name[token.type]
            start, end = (lines[row - 1] + column for row, column in (token.start, token.end))
            if kind in ("FSTRING_START", "TSTRING_START"):
                begun.append(end - 1)
            elif kind in ("FSTRING_END", "TSTRING_END"):
                begun.pop()
            elif kind in ("FSTRING_MIDDLE", "TSTRING_MIDDLE"):
                found.append((start, end, begun[-1], True))
            elif kind == "COMMENT":
                found.append((start, end, start, True))
            elif kind == "STRING":
                # Python 3.11 gives the whole f-string as one token. Only show references.
                if mark := re.match(r"""(?i)([rbuft]*+)(?:'{3}|"{3}|['"])""", token.string):
                    found.append((start, end, start + mark.end() - 1, not re.search("(?i)[ft]", mark[1])))
        found.reverse()  # each masking pass consumes the spans from left to right
        return found
    return []


def _names_a_key(name: Any) -> bool:
    from kazma_core.errors import is_arabic_credential_label

    return bool(_KEY_NAME.search(str(name))) or is_arabic_credential_label(str(name))


def _like_a_key(word: str) -> bool:
    """Whether a hidden *word* looks like a key or a password. A short plain one (``prod``, ``DELETE``) decides
    something, so it is never approved unread. A mask was judged where it was made."""
    return word[:1] == "*" or len(word) >= 16 or bool(re.search(r"\d", word) and re.search(r"[^\W\d_]", word))


def _query_value(word: str, named: bool, requested: bool) -> bool:
    """A query word must be mixed, and long when it can name the requested item."""
    mixed = bool(re.search(r"\d", word) and re.search(r"[A-Za-z]", word))
    return word[0] == "*" or "/" not in word and mixed and (len(word) >= 16 if requested else named)


def _has_label(found: re.Match[str], before: re.Match[str] | None) -> bool:
    """Whether the hidden part's own label, or the name *before* it, says that it is a key."""
    return bool(found["head"] and not found["member"] or before and _names_a_key(before["member"] or before["name"]))


def _in_json(text: str, at: int, opened: int, mark: str) -> bool:
    """A bare double quote ends the double quotes around it, and the value at *at* is a word of its own."""
    return text[at] != (mark or " ") and (
        mark != "'" or text[at - 1] in ":\\" or bool(_TAKES_JSON.search(text, max(0, opened - 2_000), opened)))


def _said_in_quotes(text: str, at: int, opened: int, code: bool, after: Callable[..., re.Match[str] | None]) -> bool:
    """Whether the words from the quote, or the ``#``, *opened* name the value at *at* as a key."""
    return bool((after(_CONNECTION) if code else after(_SETTING)) or after(_CURL_HEADER) or after(_IN_CODE) and text[opened] == "#"
                or _PHRASE.fullmatch(text, opened + 1, at) or _SQL.fullmatch(text, opened + 1, at))


def _plain_value(text: str, start: int, end: int, opened: int, code: bool) -> int:
    """Where the one plain value ends that a hidden ``text[start:end]`` surely is, with or without its label, or 0."""
    if not (found := _ONE_VALUE.fullmatch(text, start, end)):
        return 0
    at, cut, word, quoted = max(start, found.end("head")), found.start("rest"), found["word"], bool(found["open"])
    if not word:  # nothing but a label
        return cut if found["scheme"] else at
    if not _like_a_key(word) or _CALL_AFTER.match(text, cut):
        return 0
    if not found["head"] and start and text[start - 1] in "'\"" and text[cut:cut + 2].lstrip("\\")[:1] == text[start - 1]:
        if _CALL_AFTER.match(text, cut + 1):
            return 0
        at, quoted = at - 1, True  # a token in quotes of its own
        opened = -1 if opened == at else opened

    def after(place: re.Pattern[str], reach: int = 200) -> re.Match[str] | None:
        return place.search(text, max(0, at - reach), at)

    path, inside = "/" in word, opened >= 0 and (code or text[opened] != "#")  # in code the words of a string or comment
    mark = text[opened] if inside and not code else ""
    begins = not mark or not opened or text[opened - 1].isspace()  # without a shell a quote counts at a word's start alone
    named = _has_label(found, after(_NAME))
    if after(_SIGN_IN) and text[cut:cut + 1] == "@" and (inside or not code):
        return cut
    if after(_QUERY) and (inside or not code):  # in a command ``x?token=...`` may be a file
        plain = bool(code or after(_IN_ADDRESS, 2_000)) and _query_value(word, named, bool(after(_ASKED_FOR)))
    elif not named:
        plain = bool(after(_LOGIN))
    elif re.fullmatch(_LABEL, word):
        plain = False  # the name of a column or a variable: ``api_key=api_key``
    elif quoted and (inside or code) and after(_MEMBER):
        plain = not path and begins and _in_json(text, at, opened, mark)
    elif inside:
        # cmd reads no single quotes: what they hold is words of its own, and the last one ends with the quote
        whole = not mark or text[at] != mark and (text[cut:cut + 1] == mark or mark == '"' and begins)
        plain = whole and bool(after(_AUTHORIZATION) or not path and _said_in_quotes(text, at, opened, code, after))
    elif code:
        plain = quoted and bool(after(_IN_CODE))
    else:
        plain = bool(after(_SETTING) or after(_LOGIN) or quoted and text[at] in "'\"" and after(_VARIABLE, 2_000))
    return cut if plain else 0


def _in_query(text: str, start: int) -> bool:
    """Whether *start* stands among the parameters of an address, or of a path in quotes."""
    word = re.split(r"""[\s"']""", text[max(0, start - 200):start])[-1]
    at = start - len(word)
    before = text[at - 1:at]
    return "?" in word and (before in ("'", '"') or not before.strip() and bool(re.match(r"[^?:]*+://", word)))


def _no_secret(text: str, start: int, end: int, opened: int, code: bool) -> str:
    """What a card shows for a hidden ``text[start:end]`` that surely holds no secret, or none beside a mask; "" for any
    other."""
    from kazma_core.security.url_credentials import URL_PASSWORD_MASK, mask_urls_in_text

    hit = text[start:end]
    if _NO_SECRET.fullmatch(hit) or code and opened < 0 and _CONSTANT.fullmatch(hit):
        return hit
    if (name := _REFERENCE.fullmatch(hit)) and (
            name["any"] or name["both"] and code or (code and opened >= 0 and _F_STRING.search(text, max(0, opened - 3), opened)
                                                     if name["code"] else not code and (opened < 0 or text[opened] == '"'))):
        return hit
    if code and opened < 0 and (_CALL.fullmatch(hit) or _NEXT_LINE.fullmatch(hit)
                                and _CONDITION.search(text, max(0, start - 200), start)):
        return hit
    after = _PARAMETERS.fullmatch(hit)
    if after and (after["kept"] if "&" not in after["after"] else _in_query(text, start)
                  and mask_urls_in_text(after["after"]) == after["after"]):
        return hit if after["kept"] else URL_PASSWORD_MASK + after["after"]
    return ""


def _shown(text: str, code: bool, covered: list[str]) -> str:
    """What a card shows of a command, code or draft. One whose mask would cover more than a plain value is shown as
    every other masked text, and is added to *covered*."""
    from kazma_core.security.url_credentials import URL_PASSWORD_MASK, mask_urls_in_text

    stars = mask_urls_in_text(text)
    if stars == text:
        return text
    if "\ufdd0" in text:  # the mark below is Kazma's own
        covered.append(HIDDEN)
        return stars
    words: list[str] = []
    seen = ("", 0, -1)
    never, python, fixed = _NEVER_HIDDEN.search(text), code and _is_python(text), []
    # A debug field copies the expression into another constant as well.
    debug = code and re.search(r"=\s*+[!:}]", text)

    def read(shown: str) -> str:
        return re.sub("\\*{4}" + _KEPT, lambda m: words[int(m[1])], shown)

    def hide(text: str, start: int, end: int) -> str:
        nonlocal seen, fixed
        if seen[0] is not text or seen[1] > start:
            if code:
                fixed = _fixed_words(text)
            seen = (text, 0, -1)
        if code:
            # A reference like ?token={key} starts exactly where the literal part ends.
            while fixed and fixed[-1][1] < start:
                fixed.pop()
            _, until, opened, literal = fixed[-1] if fixed and fixed[-1][0] <= start else (0, 0, -1, False)
        else:
            seen = (text, *_quote_at(text, seen[1], start, seen[2]))
            opened = seen[2]
        if kept := _no_secret(text, start, end, opened, code):
            words.append(read(kept))
            return f"{URL_PASSWORD_MASK}\ufdd0{len(words) - 1}\ufdd0"
        if code and (not python or not literal or start == until):
            opened = -1
        if not never and not debug and (cut := _plain_value(text, start, end, opened, code)) and (
                not code or opened < 0 or cut <= until or text[start] in "'\""):
            return URL_PASSWORD_MASK + text[cut:end]
        covered.append(HIDDEN)
        return URL_PASSWORD_MASK

    shown = mask_urls_in_text(text, hide)
    # Beside what every masked text shows, only the marks after a value and the words kept above may be read.
    if _AFTER.sub("", re.sub("\ufdd0\\d+\ufdd0", "", shown)) != _AFTER.sub("", stars):
        covered.append(HIDDEN)
        return stars
    return read(shown)


def _hidden(value: Any, covered: list[str] | None, name: Any = "") -> str:
    """The mark for a value hidden by its *name*: approved unread only where that is a key's, and the value one plain
    word that looks like a key."""
    found = _PLAIN.fullmatch(str(value)) if _names_a_key(name) else None
    if covered is not None and not (found and _like_a_key(found["word"] or "")):
        covered.append(HIDDEN)
    return HIDDEN


#: The names in an environment, and a request's headers, whose value is no secret. Any other is hidden.
_NO_SECRET_NAMED = {
    "env": frozenset("DEBUG ENV HOME LANG LC_ALL LD_PRELOAD LOG_LEVEL NODE_ENV PATH PORT PYTHONPATH TERM TZ".split()),
    "headers": frozenset("accept accept-language cache-control content-type if-modified-since if-none-match origin pragma range "
                         "referer user-agent x-request-id x-requested-with".split()),
}
#: What ``env`` says as one word.
_STAGES = frozenset("dev development local preview prod production qa staging test testing".split())


def _members(value: Any, covered: list[str], kind: str) -> Any:
    """A child process's environment (``env``) or a request's ``headers``: the names, and every value that is surely no
    secret."""
    if not value or kind == "env" and isinstance(value, str) and value.lower() in _STAGES:
        return value
    if not isinstance(value, dict) or not all(
            re.fullmatch(r"[^\W\d][\w-]{0,63}", str(name)) and redact_text(name) == str(name) for name in value):
        return _hidden(value, covered)
    shown = {}
    for name, held in value.items():
        known = (str(name) if kind == "env" else str(name).lower()) in _NO_SECRET_NAMED[kind]
        pair = f"{name}={held}"
        shown[name] = held if isinstance(held, (str, int, float)) and redact_text(pair) == pair and (
            known or re.fullmatch(r"(?i:true|false)|\d{0,3}" + r"|\d{4}-\d\d-\d\d|\d{1,3}(?:\.\d{1,3}){1,3}" * ("version" in str(name).lower()),
                                  str(held), re.ASCII)) else _hidden(held, covered, name)
    return shown


def _walk(node: Any, depth: int, covered: list[str], runs: str) -> Any:
    """*node* as a card shows it; *covered* collects what a mask hides beside a secret where *node* *runs* (it is, or
    is in, a ``command`` or ``code``)."""
    if depth > _MAX_DEPTH:
        return _hidden(node, covered if runs else None)
    if isinstance(node, dict):
        shown = {}
        for key, value in node.items():
            name = str(key).strip().lower()
            if name == "env" or runs and name in ("header", "headers"):
                shown[key] = _members(value, covered, "env" if name == "env" else "headers")
            elif runs and (value is None or value == "" or isinstance(value, bool)):
                shown[key] = value
            elif _is_secret_key(key):
                shown[key] = _hidden(value, covered if runs else None, key)
            else:
                shown[key] = _walk(value, depth + 1, covered, "code" if runs and name in _CODE_ARGUMENTS else runs)
        return shown
    if isinstance(node, (list, tuple)):
        return [_walk(v, depth + 1, covered, runs) for v in node]
    from kazma_core.security.url_credentials import mask_url_credentials_deep

    return _shown(node, runs == "code", covered) if runs and isinstance(node, str) else mask_url_credentials_deep(node)


def _runs(tool: Any) -> str:
    """``command`` for a tool that runs one, for a tool Kazma does not know (it may run any of its arguments), and for
    one that publishes a draft, whose words are what is approved."""
    from kazma_core.safety.commitment.proposals import is_proposal_tool
    from kazma_core.safety.side_effects import EffectKind, get_effect_profile

    profile = get_effect_profile(str(tool or "").strip())
    return "command" if profile.effect is EffectKind.EXEC or not profile.registered or is_proposal_tool(tool) else ""


_WRITTEN_NAME = re.compile(_LABEL_AND_SEPARATOR + r"""\s*+["']?\w""")


def _written_names(tool: str, args: Any, covered: list[str]) -> None:
    """Check masked names in the text being written. A file card keeps calls masked even when a code card shows them."""
    from kazma_core.security.token_shapes import has_token

    if tool not in {"file_write", "file_append", "file_apply_patch", "file_apply_patch_set"} or not isinstance(args, dict):
        return
    items = args.get("patches") if tool == "file_apply_patch_set" else [args]
    for item in items if isinstance(items, list) else ():
        if isinstance(item, dict):
            for key in ("content", "new_string", "patch"):
                text = item.get(key)
                if isinstance(text, str) and (_WRITTEN_NAME.search(text) or has_token(text)):
                    _shown(text, False, covered)


def _hidden_parts(shown: Any, given: Any) -> int:
    """Count replacements in the final view, including a whole value hidden by its name."""
    from kazma_core.security.url_credentials import URL_PASSWORD_MASK, mask_urls_in_text

    if isinstance(shown, dict):
        return sum(_hidden_parts(value, given[key]) for key, value in shown.items())
    if isinstance(shown, list):
        return sum(map(_hidden_parts, shown, given))
    if not isinstance(shown, str) or shown == given:
        return 0
    if shown == HIDDEN:
        return 1

    # Only subtract literal stars that survive masking. In "password=a****b"
    # the original stars disappear with the rest of the value.
    def without_value(text: str, start: int, end: int) -> str:
        # A command can keep the punctuation after a literal mask.
        return URL_PASSWORD_MASK if _AFTER.sub("", text[start:end]) == URL_PASSWORD_MASK else "\0"

    count = shown.count(URL_PASSWORD_MASK)
    if URL_PASSWORD_MASK in given:
        count -= mask_urls_in_text(given, without_value).count(URL_PASSWORD_MASK)
    return count


def covered_notes(card: Any) -> list[dict[str, Any]]:
    """The notes (``safety.card_notes``) of an approval *card* (its payload) where a mask hides more than a secret in
    any of its calls, or in a draft it publishes, or where it names a draft by its number alone: it can only be denied,
    however much of it was shown elsewhere. [] for any other card. Blocking on a long text."""
    return _notes_for_card(card, count_parts=False)


def mask_notes(card: Any) -> list[dict[str, Any]]:
    """A new card's count and any notes that make the card Deny only."""
    return _notes_for_card(card, count_parts=True)


def _notes_for_card(card: Any, *, count_parts: bool) -> list[dict[str, Any]]:
    from kazma_core.safety.commitment.proposals import is_proposal_tool

    hidden = 0
    covered: list[str] = []
    for call in (card, *(card.get("tools") or ())) if isinstance(card, dict) else ():
        call = call if isinstance(call, dict) else {}
        args = call.get("args") or call.get("arguments")
        if isinstance(args, str):  # a worker's call is the JSON text
            with suppress(ValueError):
                args = json.loads(args)
        tool = str(call.get("name") or call.get("tool") or "").strip()
        # A turn repeats its single call in the header. Judge both as before,
        # but count only the calls listed on the card.
        if count_parts and not call.get("tools"):
            shown = redact_arguments(tool, args, covered=covered)
            hidden += _hidden_parts(shown, args)
        else:
            _walk(args, 0, covered, _runs(tool))
        _written_names(tool, args, covered)
        if (is_proposal_tool(tool) and isinstance(args, dict)
                and (args.get("proposal_id") or args.get("proposal_ref")) and not (args.get("text") or call.get("proposal") or call.get("tools"))):
            covered.append(HIDDEN)
        proposal = call.get("proposal")
        for draft in (proposal.get("items") or ()) if isinstance(proposal, dict) else ():
            text = str(draft.get("text") if isinstance(draft, dict) else draft)
            shown = _shown(text, False, covered)
            if count_parts:
                hidden += _hidden_parts(shown, text)
    notes = [{"code": "hidden_parts", "count": hidden}] if hidden else []
    if covered:
        notes.extend([{"code": "text_missing"}, {"code": "hidden_with_key"}])
    return notes


def redact_arguments(tool: str, args: Any, *, covered: list[str] | None = None) -> Any:
    """The card's view of *args*. Collect masks that require Deny in *covered* when building a new card."""
    name = str(tool or "").strip()
    shown = _walk(args, 0, covered if covered is not None else [], _runs(name))
    secret = SECRET_ARGUMENTS.get(name, frozenset())
    named = SECRET_WHEN_NAMED.get(name)
    if named and isinstance(args, dict) and _is_secret_key(args.get(named[0]) or ""):
        secret = secret | {named[1]}
    if isinstance(args, dict):
        shown.update({k: HIDDEN for k in args if str(k) in secret})
    return shown


def _as_json(value: Any) -> str:
    """Readable JSON that a database takes too: half a character stays an escape (``\\ud83d``)."""
    return json.dumps(value, ensure_ascii=False, default=str).encode("utf-8", "backslashreplace").decode("utf-8")


def redacted_arguments_json(tool: str, tool_args: str | None) -> str | None:
    """The call's JSON arguments as a card may show them (None stays None).

    Text that is not JSON is shown with its URL passwords masked.
    """
    if tool_args is None:
        return None
    try:
        parsed = json.loads(tool_args) if tool_args else {}
    except ValueError:
        return redact_text(tool_args)
    return _as_json(redact_arguments(tool, parsed))


def arguments_digest(tool_args: str | None) -> str:
    """The hash a card shows of a call's REAL arguments (the JSON text).

    The swarm bus card's footer, the Swarm page's panel and the gate record
    (``args_digest``) carry the same one, so what is approved can be matched
    to what runs, and two calls that differ only in a hidden secret are two
    calls.
    """
    return hashlib.sha256((tool_args or "").encode("utf-8")).hexdigest()[:16]


def redact_text(text: Any) -> str:
    """Free text that may quote a call (a card's message, a refusal, an
    error): every secret-shaped fragment and URL password masked."""
    from kazma_core.errors import redact_secrets
    from kazma_core.security.url_credentials import mask_urls_in_text

    return mask_urls_in_text(redact_secrets(str(text or "")))


#: Payload members that hold a call's arguments, at the top and in each entry
#: of ``tools`` (a batch card) and ``items`` (a semantic card).
_ARGUMENT_MEMBERS = ("args", "arguments")
_CALL_LISTS = ("tools", "items")


def _redact_call(entry: Any, default_tool: str) -> Any:
    if not isinstance(entry, dict):
        from kazma_core.security.url_credentials import mask_url_credentials_deep

        return mask_url_credentials_deep(entry)
    from kazma_core.security.url_credentials import mask_url_credentials_deep

    tool = str(entry.get("tool") or entry.get("name") or entry.get("tool_name") or default_tool)
    out: dict[str, Any] = {}
    for key, value in entry.items():
        if key in _ARGUMENT_MEMBERS:
            out[key] = redact_arguments(tool, value)
        elif key in _CALL_LISTS and isinstance(value, (list, tuple)):
            out[key] = [_redact_call(item, tool) for item in value]
        elif key == "message" and isinstance(value, str):
            out[key] = redact_text(value)
        else:
            out[key] = mask_url_credentials_deep(value)
    return out


def redact_gate(payload: dict[str, Any]) -> dict[str, Any]:
    """The display copy of a whole card. Keep the original for identity and execution."""
    return _redact_call(payload, "")


def redacted_gate_payload(payload_json: str | None) -> str:
    """A card's payload (JSON text) as the approval record may keep it: the
    arguments of the call, and of every call in a batch, as a card shows
    them; the message through :func:`redact_text`; URL passwords masked
    everywhere. Text that is not a JSON object is kept as free text."""
    raw = payload_json or ""
    try:
        parsed = json.loads(raw) if raw.strip() else {}
    except ValueError:
        return redact_text(raw)
    if not isinstance(parsed, dict):
        from kazma_core.security.url_credentials import mask_url_credentials_deep

        return _as_json(mask_url_credentials_deep(parsed))
    return _as_json(redact_gate(parsed))
