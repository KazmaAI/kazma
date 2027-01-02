"""Who started a memory write, and what it may overrule (Memory audit M03).

A fact's ``extraction_method`` says where it came from, and the source-trust
gate (``belief_mutation``) uses it to decide whether a new statement may
replace a current one. Until 2026-10-13 the ladder was upside down:

- the agent's own tools (``memory_store``, ``memory_link_entities``) wrote
  ``user_explicit`` -- the user's gold label -- whatever the model was told
  to store, a fetched page or an email included, with no injection screen;
- the user's own words, read from their message, were ``llm_inferred``;
- so a fact the model stored blocked the user's later correction ("I live in
  Lisbon now": ``lower_trust_source``).

The ladder, from the top:

``user_explicit``
    The user's own channel: the Memory page, a chat command, or a memory tool
    called on a turn whose latest user message asks to remember and holds the
    words being stored (:func:`agent_write_source`).
``user_stated``
    The user's literal statement, read from their own message by the
    heuristic pass ("my name is", "I live in", "I work at"). Never a fact
    the model's pass read: whether the model's name fits the words ("I'm
    visiting Dubai" as a home) only the user can say, so such a reading is
    put to them as a pending change (``memory/changes.py``; the second
    security review of F1, 2026-11-18).
``system_tool`` / ``agent_asserted`` / ``llm_inferred``
    A migration, an agent tool call the user did not ask for, the extractor's
    model pass.
``outside_text``
    A fact read from text the user handed over -- a fetched page, an attached
    file, a forwarded message (``memory.outside_source``, the memory
    poisoning fix, 2026-12-01). Never about the user: such a fact is not
    filed at all. Recall tags it as read from outside text.

A fact from the user (``user_explicit`` or ``user_stated``) is replaced only by
the user's own words (:func:`may_overrule`), in its own turn too: the model
pass may no longer correct the heuristic reading of the same turn. An agent
write that would replace a user fact is refused, and the tool says so: the
user corrects their own facts. Agent writes are screened for injection first
(:func:`screen_agent_text`).
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from kazma_core.memory.own_words import is_plain, own_words

__all__ = [
    "AGENT_ASSERTED",
    "LLM_INFERRED",
    "OUTSIDE_TEXT",
    "SYSTEM_TOOL",
    "USER_EXPLICIT",
    "USER_SOURCES",
    "USER_STATED",
    "agent_write_source",
    "latest_user_message",
    "may_overrule",
    "screen_agent_text",
]

USER_EXPLICIT = "user_explicit"
USER_STATED = "user_stated"
SYSTEM_TOOL = "system_tool"
AGENT_ASSERTED = "agent_asserted"
LLM_INFERRED = "llm_inferred"
#: A fact read from text the user handed over (``memory.outside_source``).
OUTSIDE_TEXT = "outside_text"

#: Facts the user said: only the user's own words replace them.
USER_SOURCES = frozenset({USER_EXPLICIT, USER_STATED})


def may_overrule(existing: str | None, incoming: str) -> bool:
    """Whether a statement from *incoming* may replace a fact from
    *existing*: a fact the user stated yields only to the user's own words.
    Not to the model's reading of the same turn either: it let a careless
    reading of "My name is Sam. I met Dana yesterday." make the user Dana
    (the second security review of F1, 2026-11-18). A reading the user may
    mean is put to them (``memory/changes.py``)."""
    if existing not in USER_SOURCES:
        return True
    return incoming in USER_SOURCES


def _number_spelling(text: str) -> str:
    """Comparison only. Keep the decimal inside one token through the clause and speaker checks."""
    from kazma_core.documents.arabic import _DIGIT_FOLD
    from kazma_core.memory.outside_source import _GROUP

    text = re.sub(r"[−–](?=\d)", "-", _GROUP.sub("", text.translate(_DIGIT_FOLD)))
    return re.sub(r"(?<=\d)\.(?=\d)", "٫", text)


def _quantities(text: str) -> tuple[set[str], set[tuple[str, str]]]:
    """The complete numbers with a minus sign, and each with the word or mark after it."""
    from kazma_core.memory.outside_source import _NUMBER

    numbers, units = set(), set()
    for match in _NUMBER.finditer(text):
        numbers.add(match[0])
        if unit := _UNIT_AFTER.match(text, match.end()):
            units.add((match[0], unit[1].casefold()))
    return numbers, units


def _same_quantities(message: str, text: str) -> bool:
    """Whether *message* says each number of *text*, and no other number of the same thing:
    "3 kids" stands in "3 lovely kids", "3 dogs" not in "2 dogs, 3 cats", "5 m" not in "5 km"."""
    (said, near), (wanted, units) = _quantities(message), _quantities(text)
    counted = {unit for _, unit in near}
    return wanted <= said and all(
        (number, unit) in near or len(unit) > 1 and unit.isalpha() and unit not in counted for number, unit in units)


_UNIT_AFTER = re.compile(r"[ \t]*+(°?[^\W\d_]++[²³]?|[%٪°])")


def _holds(message: str, text: str) -> bool:
    """Whether *message* holds all *text*'s content words. A
    hyphenated word counts as held when its parts are ("AUDIT-2611" in the
    message holds ``audit`` and ``2611``, and the reverse)."""
    from kazma_core.memory.clause_subject import _NEGATIONS, _fold
    from kazma_core.memory.query_terms import content_terms

    message, text = _number_spelling(message), _number_spelling(text)
    wanted = content_terms(text, digits=True)
    if not wanted or not _same_quantities(message, text):
        return False
    terms = content_terms(message, digits=True)
    present = set(terms)
    for term in terms:
        present.update(part for part in term.split("-") if len(part) >= 2)

    def held(word: str) -> bool:
        parts = [p for p in word.split("-") if p]
        return word in present or (len(parts) > 1 and all(p in present for p in parts))

    def significant(value: str) -> set[str]:
        # Negations, short numbers and addresses can disappear in a search index.
        words = re.findall(r"[\w'’]+", value) + [w.strip(".,،") for w in value.split() if "@" in w]
        return {w.strip("'’").casefold() for w in words if "@" in w or any(ch.isdigit() for ch in w)
                or _fold(w).lower().replace("'", "").replace("’", "") in _NEGATIONS}

    return all(held(w) for w in wanted) and significant(text) <= significant(message)


def _positive_value(value: str) -> str:
    """The object after a negative qualifier, e.g. 'pork' in 'no pork'."""
    from kazma_core.memory.clause_subject import _negates

    parts = value.split(maxsplit=1)
    return parts[1] if len(parts) == 2 and _negates(*parts) else value


def home_statement(message: str) -> str:
    """A request to remember can itself start with a negation."""
    from kazma_core.memory.remember_request import _ENGLISH_RE, asks_to_remember

    head = _ENGLISH_RE.search(message.lower().replace("’", "'"))
    if head and head[0].endswith("forget") and asks_to_remember(message[:head.end()] + ":", heading=True):
        return message[head.end():].lstrip()
    return message


_IT_IS_IN = re.compile(r"\s*(?:it(?:['’]s| is) (?:in|at)|و?ه[وي] في)\b", re.IGNORECASE)


def home_context(message: str, value: str) -> bool:
    """On a clean turn, keep labels and residence wording even in fragments."""
    from kazma_core.memory.belief_extractor import _HOME_TERMS, supports_home
    from kazma_core.memory.clause_subject import _TOKEN_RE, _fold, _plain_word
    from kazma_core.memory.outside_source import _CLAUSE

    message, value = _number_spelling(message), _number_spelling(value)
    if supports_home("user", "lives_in", value, home_statement(message), outside=True):
        return True
    place, context, living = _fold(value), [], False
    for clause in _CLAUSE.findall(own_words(message)):
        tokens = _TOKEN_RE.findall(clause)
        # "I live in a small flat. It's in Doha."
        living = (any(_plain_word(t, _HOME_TERMS) for t in tokens)
                  or living and _IT_IS_IN.match(clause))
        if living:
            context.append(clause)
        label, _, tail = clause.rpartition(":")
        if label.strip() and _fold(tail.lstrip()).startswith(place):
            return True
    return _holds(" ".join(context), value)


def agent_write_source(text: str, latest_user_message: str | None, *, read_outside: bool = False,
                       names: Iterable[str] = (), predicate: str = "", subject: str = "user") -> str:
    """A note needs the user's request and words. A fact also checks
    for a denial or a different speaker.

    *text* is the value -- a fact's object, a note's text -- never the
    subject and predicate the model named it with (FA-228: the model names a
    fact in English, ``audit_2611_test_codeword``, so an Arabic "remember
    this" never held those words and the user's own fact was stored as the
    model's). Both are judged on the user's own words (``memory.own_words``):
    a value held only by an attached document or a quote is the agent's.

    ``user_explicit`` only when the whole message is the user's plain
    statement (``own_words.is_plain``): a request to remember around a mail,
    a chat, a page's note or someone's words is ``user_stated`` at most (the
    third review of F1, item 2). *names*: the space's people's names
    (``outside_source.users_words_hold``)."""
    from kazma_core.memory.clause_subject import fact_statement
    from kazma_core.memory.outside_source import _affirmed, holds_outside, users_words_hold
    from kazma_core.memory.remember_request import is_remember_request

    message = _number_spelling(own_words(latest_user_message))
    outside = read_outside or holds_outside(latest_user_message)
    compared = _number_spelling(latest_user_message or "")
    text = _number_spelling(text)
    if is_remember_request(message):
        probe = text
        if predicate and (core := _positive_value(text)) != text and not _holds(_affirmed(message), core):
            probe = core  # "I don't eat pork" can be filed as "no pork"
        if not _holds(message, probe):
            return OUTSIDE_TEXT if outside else AGENT_ASSERTED
        relation = predicate if probe == text else "not " + predicate
        if outside and not users_words_hold(probe, compared, names=names, predicate=relation):
            return OUTSIDE_TEXT
        if predicate and fact_statement(compared, text, subject, predicate):
            return AGENT_ASSERTED
        return USER_EXPLICIT if is_plain(latest_user_message) else USER_STATED
    if outside and not users_words_hold(text, compared, names=names, predicate=predicate):
        # The turn read outside text (*read_outside*: its state, by route;
        # or a fence in the message) and the user's own words do not hold
        # the value: it came from a page, a file, a mail or a forward.
        return OUTSIDE_TEXT
    return AGENT_ASSERTED


def screen_agent_text(*texts: str) -> str | None:
    """Why an agent memory write is refused, or None. The extractor's
    sanitizer screened its own facts; the tools screened nothing."""
    from kazma_core.safety.prompt_fence import filter_injection, is_override_delta

    for text in texts:
        if not (text or "").strip():
            continue
        if is_override_delta(text) or filter_injection(text) is None:
            return "it reads as an instruction to the assistant, not a fact"
    return None


def latest_user_message(messages: list[dict] | None) -> str:
    """The text of the newest user message of a turn's messages."""
    for message in reversed(messages or []):
        if (message or {}).get("role") == "user":
            content = message.get("content")
            if isinstance(content, list):
                return " ".join(
                    str(p.get("text") or "") for p in content if isinstance(p, dict) and p.get("type") == "text"
                )
            return str(content or "")
    return ""
