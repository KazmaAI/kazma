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
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from typing import Any

__all__ = [
    "HIDDEN",
    "SECRET_ARGUMENTS",
    "SECRET_WHEN_NAMED",
    "arguments_digest",
    "as_written",
    "card_parts",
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


def _walk(node: Any, depth: int) -> Any:
    if depth > _MAX_DEPTH:
        return HIDDEN
    if isinstance(node, dict):
        return {k: (HIDDEN if _is_secret_key(k) else _walk(v, depth + 1)) for k, v in node.items()}
    if isinstance(node, (list, tuple)):
        return [_walk(v, depth + 1) for v in node]
    from kazma_core.security.url_credentials import mask_url_credentials_deep

    return mask_url_credentials_deep(node)


def redact_arguments(tool: str, args: Any) -> Any:
    """*args* as an approval card may show them: names kept, secrets hidden."""
    name = str(tool or "").strip()
    secret = SECRET_ARGUMENTS.get(name, frozenset())
    named = SECRET_WHEN_NAMED.get(name)
    if named and isinstance(args, dict) and _is_secret_key(args.get(named[0]) or ""):
        secret = secret | {named[1]}
    if isinstance(args, dict):
        return {
            k: (HIDDEN if (str(k) in secret or _is_secret_key(k)) else _walk(v, 1))
            for k, v in args.items()
        }
    return _walk(args, 0)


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
