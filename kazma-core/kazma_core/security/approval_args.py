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

In a command, code or a draft a mask covers a plain value only (:func:`_command_masker`):
the quote, bracket or operator after it stays on the card, and a card whose mask
covers more than a value offers Deny alone too (:func:`covered_notes`).
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections.abc import Callable
from contextlib import suppress
from typing import Any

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
    "plain_card",
    "redact_arguments",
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


#: Arguments that hold a command or code, whichever tool takes them (an MCP server's too).
_COMMAND_ARGUMENTS = frozenset({"cmd", "code", "command", "commands", "expression", "javascript", "js", "script"})

#: What is more than a plain value: what calls, joins, separates, redirects or ends a command, a command after an
#: empty assignment (``NAME= command``), a path, an address and a pattern.
_MORE_THAN_A_VALUE = re.compile(
    r"[`;|&<>(,\r\n\v\f\x1c-\x1e\x85\u2028\u2029]|\$\{(?!\w+\})|(?<=[^\s=])=\s"
    r"|[=:\uFF1A]\s*['\"]?(?:~|\.{0,2}(?:/|\\(?!['\"]))|\.?\*)")
#: Before a label that takes the next word, or one right after its colon, as its value: an option, SQL's WITH, setx.
_TAKES_A_VALUE = re.compile(
    r"(?:(?<!\S)-(?!-no-)\S*|(?<!\S)(?:-[Hu]|--header|--user)[\s=]*['\"]?[\w.-]*|\b(?i:with|setx)\s+)\Z")
#: Before a label whose next word is no value: PowerShell runs it (``$name=word``), Python too (``if name: word``), it
#: is sed's pattern, or the database of a client whose ``--password`` only asks for one.
_NO_VALUE_AFTER = re.compile(
    r"(?:\$(?:\w+:)?|\b(?:if|elif|while|and|or|not|in|else)\s+|(?<![^\s'\"])s[/#@|]\S*"
    r"|\b(?:mysql|mariadb|psql|pg_|(?:drop|create)(?:db|user))[^\n]*\s--)\Z")

#: What a label is followed by that is surely no secret, so the card shows it: a value read from the environment by
#: its name, and the first word of a block (``if not password:`` and ``raise`` on the next line).
_NO_SECRET = re.compile(
    r"""\w+\s*[=:]\s*os\.(?:getenv\(|environ\.get\(|environ\[)(['"])[A-Z][A-Z0-9_]{0,60}_(?:KEY|TOKEN|SECRET|PASS(?:WORD)?)"""
    r"""\1(?:,|[)\]][)\]},;:]{0,8})|\w+:[^\S\n]*+\n\s*+(?:raise|return|pass|continue|break)""")
_QUOTE_OR_COMMENT = re.compile(r"""\\.|['"]|(?<!\S)#""", re.DOTALL)


def _quote_at(text: str, at: int, end: int, quote: str) -> tuple[int, str]:
    """Read *text* from *at*, where *quote* ("" for none) is open, to *end* or just past a character escaped there:
    how far, and the quote open then."""
    while (found := _QUOTE_OR_COMMENT.search(text, at, end + 1)) and found.start() < end:
        mark, at = found[0], found.end()
        if mark in ("'", '"'):
            quote = mark if not quote else "" if quote == mark else quote
        elif mark == "#" and not quote and (at := text.find("\n", at, end)) < 0:
            break
    return max(at, end), quote


def _value_end(text: str, at: int, end: int, quote: str) -> int:
    """Where the value ending a hidden ``text[at:end]`` is over: after it come only a closing quote, brackets and
    operators, which are the command's own (``"X-Api-Key: abc"``, ``f(password="abc")``, ``KEY=abc;``)."""
    marks = r"[),;:&|\]}]*"
    for cut in range(max(at + 1, end - 8), end):
        quoted = text[cut - 1] in "'\"" or text[cut] == quote
        after = marks + (f"(?:{quote}{marks})?" if quote else "") if quoted else r"[,;&|\\]+"
        if ((quoted or not quote) and re.fullmatch(after, text[cut:end]) and _quote_at(text, at, cut, quote) == (cut, quote)
                and all(text.count(left, at, cut) == text.count(right, at, cut) for left, right in ("[]", "{}"))):
            return cut
    return end


def _covers_more(text: str, start: int, end: int) -> bool:
    """Whether a hidden ``text[start:end]`` is more than a secret, with or without its label."""
    from kazma_core.errors import _LABEL_AND_SEPARATOR

    piece, before = text[start:end], text[max(0, start - 200):start]
    if _MORE_THAN_A_VALUE.search(piece):
        return True
    if piece[0] in "'\"" or re.fullmatch(r"\$\{?\w+\}?|\*+", piece):
        return False
    if label := re.compile(_LABEL_AND_SEPARATOR).match(text, start, end):
        value = text[label.end():end]
        glued = text[label.end() - 1] != "=" and value == value.lstrip()  # ``secret:data``, a place as well
        return not re.match(r"\s*(?:['\"${*]|\Z)", value) and bool(
            _NO_VALUE_AFTER.search(before) or glued and not _TAKES_A_VALUE.search(before))
    if re.search(r"\s", piece):  # a label and the next word
        return (bool(re.search(r"\s['\"]?-|[/\\~]", piece) or _NO_VALUE_AFTER.search(before))
                or not _TAKES_A_VALUE.search(before))
    if text[end:end + 1] in ("@", "("):  # a password in an address, a call
        return text[end] == "("
    words = piece[0] in "/~" or not re.search(r"\d", piece)
    if re.search(r"[?&](?i:key|code)=\Z", before):
        return words or "/" in piece
    return words and (piece[0] in "/~" or not re.search(r"(?:=|(?i:bearer|basic)\s+)\Z", before))


def _command_masker(covered: list[str]) -> Callable[[str, int, int], str]:
    """What a card shows for each secret of a command, code or draft. One whose mask would cover more than a plain
    value stays hidden whole and is added to *covered*."""
    from kazma_core.security.url_credentials import URL_PASSWORD_MASK

    seen = ("", 0, "")

    def hide(text: str, start: int, end: int) -> str:
        nonlocal seen
        if seen[0] is not text or seen[1] > start:
            seen = (text, 0, "")
        at, quote = _quote_at(text, seen[1], start, seen[2])
        seen, cut = (text, at, quote), _value_end(text, at, end, quote)
        if _NO_SECRET.fullmatch(text, start, end):
            return text[start:end]
        if (_covers_more(text, start, cut) or _quote_at(text, at, cut, quote)[1] != quote
                or re.search(r"\"{3}|'{3}", text[start:end])):
            covered.append(HIDDEN)
            return URL_PASSWORD_MASK
        return URL_PASSWORD_MASK + text[cut:end]

    return hide


def _hidden(value: Any, covered: list[str] | None) -> str:
    if covered is not None and (isinstance(value, (dict, list)) or _MORE_THAN_A_VALUE.search(f"={value}")):
        covered.append(HIDDEN)
    return HIDDEN


def _environment(value: Any, covered: list[str]) -> Any:
    """A child process's environment: its names. Only a secret's own (``OPENAI_API_KEY``) may be approved unread."""
    from kazma_core.security.config_mask import key_is_secret
    from kazma_core.security.url_credentials import mask_url_credentials_deep
    if not value:
        return value
    names = [str(name) for name in value] if isinstance(value, dict) else [""]
    if not all(key_is_secret(name.lower()) for name in names):
        covered.append(HIDDEN)
    if not all(re.fullmatch(r"[^\W\d]\w{0,63}", name) and mask_url_credentials_deep(name) == name for name in names):
        return _hidden([value], covered)
    return {name: _hidden(held, covered) for name, held in value.items()}


def _walk(node: Any, depth: int, covered: list[str], runs: bool) -> Any:
    """*node* as a card shows it; *covered* collects what a mask hides beside a secret where *node* *runs* (it is, or
    is in, a command or code)."""
    if depth > _MAX_DEPTH:
        return _hidden(node, covered if runs else None)
    if isinstance(node, dict):
        return {k: _environment(v, covered) if str(k).strip().lower() == "env"
                else _hidden(v, covered if runs else None) if _is_secret_key(k)
                else _walk(v, depth + 1, covered, runs or str(k).lower() in _COMMAND_ARGUMENTS) for k, v in node.items()}
    if isinstance(node, (list, tuple)):
        return [_walk(v, depth + 1, covered, runs) for v in node]
    from kazma_core.security.url_credentials import mask_url_credentials_deep, mask_urls_in_text

    stars = mask_url_credentials_deep(node)
    if not runs or stars == node or not isinstance(node, str):
        return stars
    shown = mask_urls_in_text(node, _command_masker(covered))
    # What the masks hide stays hidden: only the marks after a value may be read beside them.
    if len({re.sub(r"(?<=\*{4})[])},;:&|\\'\"]+", "", each) for each in (stars, mask_url_credentials_deep(shown))}) == 1:
        return shown
    covered.append(HIDDEN)
    return stars


def _runs(tool: Any) -> bool:
    from kazma_core.safety.side_effects import EffectKind, get_effect_profile

    return get_effect_profile(str(tool or "").strip()).effect is EffectKind.EXEC


def covered_notes(card: Any) -> list[dict[str, Any]]:
    """The notes (``safety.card_notes``) of an approval *card* (its payload) where a mask hides more than a secret in
    any of its calls, or in a draft it publishes: it can only be denied, however much of it was shown elsewhere.
    [] for any other card. Blocking on a long text."""
    from kazma_core.security.url_credentials import mask_urls_in_text

    covered: list[str] = []
    for call in (card, *(card.get("tools") or ())) if isinstance(card, dict) else ():
        call = call if isinstance(call, dict) else {}
        args = call.get("args") or call.get("arguments")
        if isinstance(args, str):  # a worker's call is the JSON text
            with suppress(ValueError):
                args = json.loads(args)
        _walk(args, 0, covered, _runs(call.get("name") or call.get("tool")))
        proposal = call.get("proposal")
        for draft in (proposal.get("items") or ()) if isinstance(proposal, dict) else ():
            mask_urls_in_text(str(draft.get("text") if isinstance(draft, dict) else draft), _command_masker(covered))
    return [{"code": "text_missing"}, {"code": "hidden_with_key"}] if covered else []


def redact_arguments(tool: str, args: Any) -> Any:
    """*args* as an approval card may show them: names kept, secrets hidden."""
    name = str(tool or "").strip()
    secret = SECRET_ARGUMENTS.get(name, frozenset())
    named = SECRET_WHEN_NAMED.get(name)
    if named and isinstance(args, dict) and _is_secret_key(args.get(named[0]) or ""):
        secret = secret | {named[1]}
    if isinstance(args, dict):
        return {**_walk(args, 0, [], _runs(name)), **{k: HIDDEN for k in args if str(k) in secret}}
    return _walk(args, 0, [], _runs(name))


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
        elif key in _CALL_LISTS and isinstance(value, list):
            out[key] = [_redact_call(item, tool) for item in value]
        elif key == "message" and isinstance(value, str):
            out[key] = redact_text(value)
        else:
            out[key] = mask_url_credentials_deep(value)
    return out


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
    return _as_json(_redact_call(parsed, str(parsed.get("tool") or "")))
