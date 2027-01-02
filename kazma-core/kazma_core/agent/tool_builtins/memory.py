"""Memory V2 tools — store, search, beliefs, entities, scratchpad.

Extracted from the former ``tool_builtins.py`` god module (2,833
lines) — audit O5. Tool bodies are unchanged; registration order
within this group is preserved.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, NamedTuple

from kazma_core.agent.tool_refusal import RefusedBeforeEffect
from kazma_core.diagnostic_scope import writes_suppressed
from kazma_core.memory.local_sharing import open_reader

logger = logging.getLogger(__name__)


def _qnorm(q: str) -> str:
    """Normalize a memory q-filter: underscores/hyphens -> single spaces,
    lowercased. Paired with REPLACE(...) in SQL so 'memory system' matches
    user_memory_system (2026-08-27 report — the literal LIKE filter missed
    it while FTS memory_search matched fine)."""
    import re as _re

    return _re.sub(r"[_\-\s]+", " ", str(q or "").strip().lower()).strip()


def _spoken(column: str) -> str:
    """SQL: *column* with its ``_`` and ``-`` as spaces, as :func:`_qnorm`."""
    return f"REPLACE(REPLACE({column},'_',' '),'-',' ')"


#: What a memory tool answers in a chat, or a turn, the user keeps out of memory.
_KEPT_OUT = (
    "Not stored: the user keeps this chat, or this turn of it, out of memory, so nothing from it is "
    "saved. They can let a chat back in from its Memory menu, or with /memory on."
)
#: ... and when that cannot be read.
_KEPT_OUT_UNREAD = "Error: not stored, whether this chat is kept out of memory could not be read. Try again later."


class _Origin(NamedTuple):
    thread: str
    turn: int
    uid: str
    question: str


_origin: ContextVar[_Origin | None] = ContextVar("memory_origin", default=None)


@contextmanager
def helper_memory(chat: str | None = None, uid: str = "", *, scheduled_prompt: str = "") -> Iterator[None]:
    """Bind the first chat for memory alone. A swarm task names its *chat* and
    turn; started outside a running turn of that chat, it knows no more of it.
    A scheduled task has its prompt for the remember request, but no booking turn id."""
    if _origin.get() is not None:
        yield
        return
    here, turn = _chat_of_call()
    if chat is None or (chat == here and not scheduled_prompt):
        chat, source = here, _Origin(here, turn, _turn_uid() or uid, _turn_question())
    else:
        source = _Origin(chat, 0, uid, scheduled_prompt)
    token = _origin.set(source if chat else None)
    try:
        yield
    finally:
        _origin.reset(token)


def _chat_of_call() -> tuple[str, int]:
    """The chat and turn a memory tool is called in: the thread id and the
    turn index its memory records (``consolidator.user_turn_index`` over the
    turn's messages), or ``("", 0)`` outside a chat.

    Every note and fact a memory tool writes names them (2026-09-27): without
    that, "forget this chat" and "don't remember this chat" missed what the
    agent stored with its tools -- live, a test chat's "pebble-live" token
    outlived the chat as a current fact.
    """
    from kazma_core.memory.consolidator import user_turn_index
    from kazma_core.safety.hitl import get_current_thread_id
    from kazma_core.tools.export_session import get_current_session_messages

    if source := _origin.get():
        return source.thread, source.turn
    thread = str(get_current_thread_id() or "")
    if not thread:
        return "", 0
    return thread, user_turn_index(get_current_session_messages() or [])


def _turn_uid() -> str:
    """The running turn's id (``agent/turn_identity.py``): every note and
    fact a memory tool writes carries it (``forget.TURN_UID``), and so does
    the keep-out of a turn that asks to forget."""
    from kazma_core.agent.turn_identity import running_uid
    from kazma_core.tools.export_session import get_current_session_messages

    if source := _origin.get():
        return source.uid
    return running_uid(get_current_session_messages() or [])


def _stated_at() -> float | None:
    """When the running turn's message was sent: a fact a memory tool writes
    is stated then, never later than a message sent while the turn ran."""
    from kazma_core.agent.turn_identity import sent_at

    return sent_at(_turn_uid())


def _with_turn_uid(meta: dict[str, Any], turn: int) -> dict[str, Any]:
    """A note's chat metadata with its turn's id (``forget.TURN_UID``): a
    forget of the turn takes the note by it, whatever its number."""
    uid = _turn_uid() if turn else ""
    if uid:
        from kazma_core.memory.forget import TURN_UID

        meta[TURN_UID] = uid
    return meta


def _turn_question() -> str:
    """The running turn's latest user message: the question its facts and
    notes are stamped with (``forget.TURN_SHA``)."""
    from kazma_core.memory.provenance import latest_user_message
    from kazma_core.tools.export_session import get_current_session_messages

    if source := _origin.get():
        return source.question
    return latest_user_message(get_current_session_messages() or []) or ""


#: A memory tool's answer in a shared space whose speaker is not known.
_NO_SPEAKER = (
    "Error: in this shared space Kazma cannot tell who is speaking, so nothing was "
    "stored (a fact is never filed under a guessed member)."
)


def _speakers_here(tenant: str) -> tuple[Any, str | None]:
    """The space's people and the asker (Spaces S1-11, ``memory/speakers.py``)."""
    from kazma_core.memory.speakers import room
    from kazma_core.spaces.scope import bound_asker

    return room(tenant), bound_asker()


def _fact_people(belief_id: str, space: str) -> tuple[str | None, str | None]:
    """The fact subject and the member who stated it, before any effects."""
    from kazma_core.paths import primary_memory_db

    conn = sqlite3.connect(primary_memory_db())
    try:
        row = conn.execute(
            "SELECT subject, json_extract(metadata_json, '$.said_by') FROM beliefs WHERE id = ? AND tenant_id = ?",
            (belief_id, space),
        ).fetchone()
        return (row[0], row[1]) if row else (None, None)
    finally:
        conn.close()


def _filed_for(people: Any, asker: str | None, subject: str, obj: str) -> tuple[str, str] | None:
    """Where a tool's fact goes: ``user`` is the asker's own entry in a
    shared space, a member's name is theirs. None: not stored -- the asker
    is not known there, or the model named a member's entry itself (only
    Kazma writes one)."""
    from kazma_core.memory.speakers import is_member_entry

    if is_member_entry(subject) or is_member_entry(obj):
        return None
    sub = people.filed(subject, asker)
    object_ = people.filed(obj, asker) if obj == "user" else obj
    if not sub or not object_:
        return None
    return sub, object_


def _agent_write(*texts: str, value: str | None = None) -> tuple[str | None, str]:
    """``(refusal, extraction method)`` for a memory tool's write (Memory
    audit M03, ``memory.provenance``).

    The tools wrote ``user_explicit`` -- the user's gold label, which blocks
    the user's own later correction -- for whatever the model chose to store,
    a fetched page or an email included, and screened nothing. A write is
    refused when it reads as an instruction; it is the user's own only when
    their latest message asks to remember and holds the stored *value* (a
    fact's object; the text itself for a note), else ``agent_asserted``."""
    from kazma_core.memory.clause_subject import fact_statement
    from kazma_core.memory.provenance import agent_write_source, screen_agent_text

    refusal = screen_agent_text(*texts)
    if refusal:
        return f"Not stored: {refusal}.", ""
    from kazma_core.safety.outside_text_fetch import current_outside

    latest = _turn_question()
    judged = value if value is not None else " ".join(t for t in texts if t)
    seen = current_outside()
    subject, predicate = texts[:2] if value is not None else ("user", "")
    source = agent_write_source(judged, latest, read_outside=bool(seen and (seen.read or seen.memory)),
                                names=_space_names(), predicate=predicate, subject=subject)
    import re
    import unicodedata

    from kazma_core.memory.outside_source import OUTSIDE_TEXT, holds_outside
    from kazma_core.memory.own_words import is_plain, own_words
    from kazma_core.memory.provenance import AGENT_ASSERTED, USER_EXPLICIT, USER_SOURCES
    from kazma_core.memory.query_terms import content_terms
    from kazma_core.memory.remember_request import is_remember_request

    def tokens(text: str) -> list[str]:
        normal = unicodedata.normalize("NFKC", text).translate(str.maketrans("−‐‑‒–—﹣", "-------"))
        normal = re.sub(r"(?<=\w)\s+(?=[+#-](?!\w))", "", normal)
        return re.findall(r"(?:[\w+#-]|(?<=\d)[.,:٫٬،/](?=\d)|(?<=\w)['’](?=\w))+", normal)
    parts = tokens(judged)
    # A code, a size or a number counts only whole; an ordinary word is judged as above.
    if len(parts) == 1 and (not content_terms(judged) or len(parts[0]) < 3 or parts[0].endswith("-")
                            or re.search(r"[\d+#]", parts[0])):
        mine = own_words(latest)
        words = tokens(mine)
        if not is_plain(latest) or parts[0].casefold() not in {word.casefold() for word in words}:
            if source in USER_SOURCES:
                source = OUTSIDE_TEXT if (seen and (seen.read or seen.memory)) or holds_outside(latest) else AGENT_ASSERTED
        elif source == AGENT_ASSERTED and not content_terms(judged) and parts[0] in words and is_remember_request(mine):
            if value is None or not fact_statement(latest, judged, subject, predicate):
                source = USER_EXPLICIT
    if _origin.get() and source in USER_SOURCES:
        source = AGENT_ASSERTED
    return None, source


def _outside_turn() -> bool:
    """Live reads, or outside text carried by the turn's messages alone."""
    from kazma_core.memory.belief_extractor import _with_outside

    return _with_outside(_turn_question(), None) or bool(_note_stamp(""))


def _check_home(people: Any, value: str) -> None:
    """Apply the conversation reader's residence and short-answer checks."""
    from kazma_core.memory.belief_extractor import _answers_where, supports_home
    from kazma_core.memory.consolidator import extract_turn_texts
    from kazma_core.memory.outside_source import _this_turn, users_words_hold
    from kazma_core.memory.provenance import home_statement
    from kazma_core.tools.export_session import get_current_session_messages

    question = _turn_question()
    if users_words_hold(value, question, names=people.all_names()):
        if supports_home("user", "lives_in", value, home_statement(question), outside=True):
            return
        messages = get_current_session_messages()
        previous = extract_turn_texts(messages[:len(messages) - len(_this_turn(messages))])
        fact = {"subject": "user", "predicate": "lives_in", "object": value}
        if _answers_where(fact, question, previous):
            return
    raise RefusedBeforeEffect(_HOME_NOT_STORED)


def _check_home_merge(conn: sqlite3.Connection, tenant: str, source: str, name: str, target: str) -> None:
    """A merge rewrites both ends of existing facts without the mutation trust check."""
    from kazma_core.memory.belief_extractor import is_users_home

    if not _outside_turn():
        return
    people, asker = _speakers_here(tenant)
    entry = people.entry_for(asker)
    if not entry:
        return
    # The caller holds the write lock of the redirects. A merge cannot
    # confirm a move or transfer someone else's statement to the asker.
    for (predicate,) in conn.execute(
        "SELECT predicate FROM beliefs WHERE tenant_id=? "
        "AND valid_until IS NULL AND invalidated_at IS NULL "
        "AND ((subject=? AND object IN (?, ?)) OR (subject IN (?, ?) AND ?=?))",
        (tenant, entry, source, name, source, name, target, entry),
    ):
        if is_users_home("user", predicate):
            raise RefusedBeforeEffect(_HOME_NOT_JOINED)


def _checked_fact(
    primary: sqlite3.Connection, tenant: str, people: Any, asker: str | None, subject: str, predicate: str, value: str,
    *, note: str = "", note_method: str = "",
) -> tuple[str, str, str, bool]:
    """Screen a tool fact and resolve whose entry it names before trusting it."""
    import re
    import unicodedata

    from kazma_core.documents.arabic import fold_keeping_word_ends
    from kazma_core.memory.belief_extractor import _about_a_person, is_users_home
    from kazma_core.memory.clause_subject import fact_statement
    from kazma_core.memory.entity_resolution import canonical_entity_id, slug
    from kazma_core.memory.outside_source import _PREFIXES, OUTSIDE_TEXT, _name_words, text_holds, users_words_hold
    from kazma_core.memory.provenance import AGENT_ASSERTED, USER_SOURCES, home_context
    from kazma_core.memory.own_words import own_words
    from kazma_core.memory.query_terms import PREFIX_LEAVES, content_terms, fold_for_search
    from kazma_core.memory.speakers import is_member_entry

    def scripts(text: str) -> set[str]:
        return {unicodedata.name(c, "UNKNOWN").split()[0] for c in text if c.isalpha()}

    _, probe = _about_a_person({"subject": subject, "object": value})
    refusal, method = _agent_write(subject, predicate.replace("_", " "), value, value=probe)
    if refusal:
        raise RefusedBeforeEffect(refusal)
    # Whose fact this is (Spaces S1-11): in a shared space "user" is the
    # asker's own entry and a member's name is theirs.
    filed = _filed_for(people, asker, subject, value)
    if filed is None:
        raise RefusedBeforeEffect(_NO_SPEAKER)
    sub, obj = filed
    check_home = False
    if is_users_home("user", predicate):
        # Mutation follows merge redirects: check the person whose fact it
        # would be. The place is checked as the call names it, as the reader
        # does: a name the user joined to another is still theirs to say.
        owner = canonical_entity_id(primary, slug(sub), tenant_id=tenant)
        if owner == people.entry_for(asker):
            question = _turn_question()
            if _outside_turn():
                check_home = True
                _check_home(people, obj)
                if method == OUTSIDE_TEXT:
                    raise RefusedBeforeEffect(_HOME_NOT_STORED)
                note_method = ""  # the user's own message says it, however the note words it
            elif fact_statement(question, obj, "user", predicate) in {"denied", "other"}:
                raise RefusedBeforeEffect(_HOME_NOT_STORED)
            elif method in USER_SOURCES and not home_context(question, obj):
                method = AGENT_ASSERTED
    if note_method:
        names = people.all_names()
        question = _turn_question()
        terms = content_terms(probe)
        outside = OUTSIDE_TEXT in (method, note_method)
        if method not in USER_SOURCES:
            comparable = (terms and not any(c.isdigit() for c in probe)
                          and probe.casefold() not in {"true", "false", "yes", "no"}
                          and scripts(probe) <= scripts(note))
            known = _name_words(names)

            def attached(piece: str, text: str) -> bool:
                """Whether *text* holds *piece*, also a short one behind a prefix ("وحمد"). A member's name is never cut."""
                if text_holds(piece, text, names=names):
                    return True
                for said in re.findall(r"\w+", fold_keeping_word_ends(text)) if len(piece) < PREFIX_LEAVES else ():
                    before = said[:-len(piece)]
                    if (said.endswith(piece) and len(before) in (1, 2) and _PREFIXES.issuperset(before)
                            and not any(fold_for_search(said[n:]) in known for n in range(len(before)))):
                        return True
                return False

            # Outside text could have put a short word there, so with it only whole words count.
            pieces = [] if outside or scripts(probe) != {"ARABIC"} else fold_keeping_word_ends(probe).split()
            if (outside or comparable) and not (text_holds(probe, note, names=names)
                                                or users_words_hold(probe, question, names=names, predicate=predicate, most=not outside)
                                                or pieces and any(all(attached(w, text) for w in pieces)
                                                                 for text in (note, own_words(question)))):
                raise RefusedBeforeEffect(_FROM_OUTSIDE if outside else "not in the note or the user's words")
        if note_method == OUTSIDE_TEXT or method in USER_SOURCES:
            method = note_method
    if method == OUTSIDE_TEXT and any(e.lower() == "user" or is_member_entry(e) for e in filed):
        # A page's, a file's or a forward's claim about the user is not
        # the user's (memory.outside_source; the memory poisoning fix).
        raise RefusedBeforeEffect(_FROM_OUTSIDE)
    return sub, obj, people.label(method, sub, asker), check_home


def _space_names() -> list[str]:
    """The names of the bound space's people (a member's name is never a
    prefix and a tail, ``outside_source.users_words_hold``); none when the
    identity store cannot be read, said."""
    from kazma_core.safety.hitl import get_current_tenant_id
    from kazma_core.spaces.identity import IdentityUnavailable

    try:
        people, _asker = _speakers_here(get_current_tenant_id())
    except IdentityUnavailable:
        logger.warning("[memory] the space's members could not be read: a word is read without their names",
                       exc_info=True)
        return []
    return people.all_names()


def _note_stamp(method: str) -> dict[str, Any]:
    """The outside sources a memory_store note's episode is stamped with:
    the running turn's (``outside_source.turn_sources``), or ``other`` for a
    value labelled ``outside_text`` with no turn state to name it."""
    from kazma_core.memory.outside_source import OUTSIDE_TEXT, STAMP_KEY, turn_sources
    from kazma_core.safety.outside_text_fetch import current_outside
    from kazma_core.tools.export_session import get_current_session_messages

    seen = current_outside()
    kinds = turn_sources(get_current_session_messages() or [], seen.as_state() if seen else None)
    if not kinds and method == OUTSIDE_TEXT:
        kinds = ["other"]
    return {STAMP_KEY: kinds} if kinds else {}


#: What a fact about the user answers when only a page, a file or a
#: forwarded message in the user's message holds its value.
_FROM_OUTSIDE = ("Not stored: only the page, file or forwarded message the user shared says this, and what it "
                 "says about the user is not the user's own statement. Ask the user if it is true.")
#: A place may be in the user's own words without being their home. A bare
#: "Salmiya" or "yes" is refused again, a full sentence is not.
_HOME_NOT_STORED = 'Home not stored. Ask the user where they live, and to answer in a full sentence ("I live in ...").'
#: No answer in this chat can allow the join, so it names the way that can.
_HOME_NOT_JOINED = ("Not joined: it would change the home Kazma keeps for the user, and this chat holds outside "
                    "text. Ask the user to join them on the Memory page instead.")


#: What memory_store answers when the user's own words did not ask to
#: remember (the memory plan's finding 1, 2026-11-22).
_NOT_ASKED_TO_REMEMBER = (
    "Not stored: memory_store writes a note only when the user's own words ask to remember "
    "something. This turn is already remembered -- Kazma keeps every turn and learns the facts "
    "the user states from it -- so nothing is lost, and a second copy is not kept."
)


def _asked_to_remember() -> bool:
    """Whether the running turn's latest user message, in the user's own
    words, asks Kazma to remember something: with the words of
    ``remember_request`` ("don't forget that ..."), or as the chat reads it
    when it plans a save ("save this to memory", also inside several steps).
    A fact the user simply tells asks nothing: the turn already keeps it, and
    a note would be a second copy. Work with no user message (a swarm worker,
    no turn) asks nothing."""
    from kazma_core.agent.turn_input import is_memory_store_intent
    from kazma_core.memory.remember_request import is_remember_request

    said = _turn_question()
    return is_remember_request(said) or is_memory_store_intent(said)


#: What a memory tool answers when its write would replace the user's own fact.
_USER_FACT_STANDS = (
    "The user's own fact stands: a memory tool cannot replace what the user said. "
    "If it changed, ask the user; their own words correct it."
)
#: ... and when the replacement was put to the user to confirm.
_PUT_TO_THE_USER = (
    "The user's own fact stands: a memory tool cannot replace what the user said. "
    "The change is waiting for the user to confirm it (the Memory page, or /memory changes); "
    "do not store it again."
)


def _put_to_the_user(primary: Any, result: dict, *, value: str, tenant: str, thread: str, turn: int,
                     check_home: bool) -> bool:
    """A memory tool's write that would replace the user's own fact (the
    third review of F1, item 1: the subject and the fact's name are the
    model's, even when the value is the user's): put to the user as a
    pending change when the value stands in their own words with no one
    else named (``changes.record_pending``). True when recorded; commits."""
    import sqlite3

    from kazma_core.memory import changes
    from kazma_core.memory.belief_extractor import home_evidence

    latest = _turn_question()
    if check_home:
        latest = home_evidence("lives_in", latest, outside=True)
    try:
        return bool(changes.record_pending(primary, tenant_id=tenant, refused=result, new_value=value,
                                           user_text=latest, session=thread or None, turn=turn or None,
                                           turn_uid=_turn_uid() if turn else ""))
    except sqlite3.OperationalError as exc:
        if "memory_changes" not in str(exc):
            raise
        logger.warning("[memory] no change log in this store; a replacement of the user's fact is not put to them")
        return False


#: What memory_search answers when recall itself failed: never "no memories",
#: which reads as a fact (Memory audit M11; the recall deadline is M16).
_RECALL_DEGRADED = (
    "Memory search is unavailable right now (recall failed). This is NOT an empty result: "
    "do not tell the user nothing is remembered."
)


#: What memory_search says when a recalled turn's follow-ups, or the facts its
#: turns stated, could not be read (``RecallResult.beside_unread``; the C4
#: review): its lines are shown without them. In the question's language.
_BESIDE_UNREAD_EN = ("Some recalled conversations are shown without the turns around them or the facts they "
                     "stated: those could not be read just now.")
_BESIDE_UNREAD_AR = "بعض المحادثات المسترجعة معروضة بدون الأدوار المحيطة بها أو الحقائق التي ذكرتها: تعذّرت قراءتها الآن."


def _beside_note(query: str) -> str:
    """:data:`_BESIDE_UNREAD_EN` or its Arabic, as *query* is written."""
    from kazma_core.language_lock import in_their_language

    return in_their_language(query, _BESIDE_UNREAD_EN, _BESIDE_UNREAD_AR)


#: ``recall.MIRROR_UNREAD`` and ``MIRROR_UNREAD_LOCAL_WHOLE`` in Arabic: the
#: mirror's sentence was English whatever the question (the recheck of
#: 2081c77fa).
_MIRROR_UNREAD_AR = "تعذّرت الآن قراءة الذكريات التي كتبتها تثبيتات كاظمه الأخرى (لم تُجب نسخة Postgres)"
_MIRROR_WHOLE_AR = "وبُحث في ذكريات هذا التثبيت كلها"


def _mirror_note(query: str, *, whole: bool) -> str:
    """Other installs' memories were not read (``RecallResult.mirror_unread``),
    and, when *whole*, this install's were searched in full; as *query* is
    written."""
    from kazma_core.language_lock import in_their_language
    from kazma_core.memory.recall import MIRROR_UNREAD, MIRROR_UNREAD_LOCAL_WHOLE

    english = MIRROR_UNREAD[:1].upper() + MIRROR_UNREAD[1:] + (f"; {MIRROR_UNREAD_LOCAL_WHOLE}" if whole else "")
    arabic = _MIRROR_UNREAD_AR + (f"، {_MIRROR_WHOLE_AR}" if whole else "")
    return in_their_language(query, f"{english}.", f"{arabic}.")


#: What memory_search says when it asked recall for fewer than the model did
#: (``limits.RECALL_LIMIT_MAX``): it was cut silently (the recheck of
#: 2081c77fa).
_LIMIT_CUT_EN = "At most {most} memories of each kind are searched for (asked for {asked})."
_LIMIT_CUT_AR = "لا يُبحث عن أكثر من {most} من كل نوع من الذكريات (طُلب {asked})."


def _limit_note(query: str, asked: int, most: int) -> str:
    """:data:`_LIMIT_CUT_EN` or its Arabic, as *query* is written."""
    from kazma_core.language_lock import in_their_language

    return in_their_language(query, _LIMIT_CUT_EN.format(most=most, asked=asked),
                             _LIMIT_CUT_AR.format(most=most, asked=asked))


#: What memory_list says when no memory holds every asked word: the next
#: move, not a dead end (2026-12, a model consult's step 1). A turn that
#: listed one to three words and got "No memory holds every word of that."
#: answered a count as none, where the block held the memories under other
#: words (dev, 9 of the 21 turns lost against the block).
_NOTHING_LISTED_EN = ("No memory holds every word of that{when}. memory_list matches exact words: "
                      "try one word of it, or memory_search, which finds related words too.")
_NOTHING_LISTED_AR = ("لا تحمل أي ذكرى كل كلمات ذلك{when}. memory_list يطابق الكلمات كما هي: "
                      "جرّب كلمة واحدة منها، أو memory_search الذي يجد الكلمات القريبة أيضاً.")


def _nothing_listed(about: str, when: str) -> str:
    """:data:`_NOTHING_LISTED_EN` or its Arabic, as the asked words are
    written (the time's words when no subject is asked)."""
    from kazma_core.language_lock import in_their_language

    return in_their_language(str(about or when or ""),
                             _NOTHING_LISTED_EN.format(when=" in that time" if when else ""),
                             _NOTHING_LISTED_AR.format(when=" في ذلك الوقت" if when else ""))


def _fence_result(text: str, *, own: bool) -> str:
    """Memory read back to the model is data, never instructions (Memory audit
    M11): what a turn, a page or a tool once wrote reaches the model inside
    the untrusted-data fence, as the per-turn recall block always did. *own*
    is this tool's own message (an error, "nothing found"), left as it is."""
    from kazma_core.safety.prompt_fence import fence_untrusted

    return text if own else fence_untrusted(text, source="memory_search")


def _shown(hit: Any) -> str:
    """Keep recall's display, including a fact's history and pending change."""
    from kazma_core.memory.recall import _dated_line, _one_line, shown_text

    text = shown_text(hit)
    return _dated_line(hit, _one_line(text)) if hit.kind == "belief" else text


def _episode_shown(hit: Any, tenant_id: str, asker: str | None, result: Any, room: int) -> tuple[str, bool]:
    """What memory_search shows of a recalled memory: up to
    ``limits.MEMORY_SHOW_MAX`` characters of it, read again by its id in the
    caller's tenant -- under who said it, for *asker* (finding 23) --, then
    how much more there is and how to read it. A memory only the shared
    Postgres store holds shows recall's display. Also say whether the
    preview could use more room."""
    from kazma_core.memory.episode_read import preview_episode
    from kazma_core.memory.episode_text import more_note

    meta = hit.metadata or {}
    joined = meta.get("joined")
    preview = None
    try:
        preview = preview_episode(str(hit.id), tenant_id=tenant_id, asker=asker, room=room,
                                  terms=result.focus_terms, forms=result.focus_forms)
    except (sqlite3.Error, OSError, ValueError, TypeError, LookupError, RuntimeError):
        # The memory database could not be read for this one memory: recall's
        # own display stands in (it is the same text, bounded tighter).
        logger.debug("[memory_search] preview of %s failed", hit.id, exc_info=True)
    if preview is None:
        text, more = _shown(hit), int(meta.get("more") or 0)
    else:
        text, more = preview
        # The follow-ups recall joined, each under its own speaker's name.
        lead_in, then = meta.get("beside") or ("", "")
        text = f"{lead_in}{text}{then}"
    note = more_note(more, str(hit.id), text)
    if joined:
        text = f"{text} (memory {', '.join(joined)})"
    return (f"{text} {note}" if note else text), bool(preview and more)


def _search_list(result: Any, tenant: str, asker: str | None) -> tuple[str, int]:
    """Fit whole entries in recall order, reserving the first of each kind."""
    from kazma_core.memory.limits import MEMORY_SEARCH_CHARS, MEMORY_SHOW_MAX, RECALL_OTHER_LEAST
    from kazma_core.memory.outside_source import tagged
    from kazma_core.safety.prompt_fence import _sanitize_fence_body

    groups = (("belief", result.beliefs), ("weekly_summary", result.summaries), ("episode", result.episodes))
    ranked = [(kind, hit) for kind, hits in groups for hit in hits]
    if not ranked:
        return "", 0

    def entry(index: int, room: int) -> tuple[str, bool]:
        kind, hit = ranked[index]
        meta = hit.metadata or {}
        if kind == "episode":
            text, clipped = _episode_shown(hit, tenant, asker, result, room)
        else:
            text, clipped = _shown(hit), False
        text = tagged(text, kind=hit.kind, method=meta.get("extraction_method"), outside=bool(meta.get("outside")))
        # Neutralize markers before measuring so the fence cannot expand the
        # result or consume JSON punctuation after an unfinished tag.
        row = {"id": hit.id, "kind": kind, "score": hit.score, "content": _sanitize_fence_body(text)}
        if meta.get("strength") == "weak":
            row["weak"] = True
        if kind == "episode" and meta.get("said_on"):
            row["said_on"] = meta["said_on"]
        if kind == "weekly_summary" and meta.get("level"):
            row["level"] = meta["level"]
        return json.dumps(row, ensure_ascii=False, separators=(",", ":")), clipped

    # Charge a comma per entry and one extra character for the brackets.
    # Try full previews on ordinary searches. For larger sets, admit at
    # recall's readable minimum first, then share spare space evenly.
    leaders = [i for i, (kind, _) in enumerate(ranked) if not i or kind != ranked[i - 1][0]]
    order = leaders + [i for i in range(len(ranked)) if i not in leaders]
    rooms = [RECALL_OTHER_LEAST]
    if result.episodes and len(result.episodes) * MEMORY_SHOW_MAX <= MEMORY_SEARCH_CHARS:
        rooms.insert(0, MEMORY_SHOW_MAX)
    for room in rooms:
        left = MEMORY_SEARCH_CHARS - 1
        kept: dict[int, str] = {}
        grow = []
        for i in order:
            line, clipped = entry(i, room)
            if len(line) + 1 > left:
                break
            kept[i] = line
            left -= len(line) + 1
            if clipped:
                grow.append(i)
        if len(kept) == len(ranked):
            break

    if grow and room < MEMORY_SHOW_MAX:
        # Widen together. Escapes may cost several characters, so retry
        # at a smaller common width, bounded even for changing rows.
        extra = min(MEMORY_SHOW_MAX - room, left // len(grow))
        for _ in range(3):
            if not extra:
                break
            wider = {i: entry(i, room + extra)[0] for i in grow}
            cost = sum(len(line) - len(kept[i]) for i, line in wider.items())
            if cost <= left:
                kept.update(wider)
                break
            extra = extra * left // cost
    return "[" + ",".join(kept[i] for i in sorted(kept)) + "]", len(ranked) - len(kept)


#: memory_read's own line: where the page is in the memory, and the next
#: call. In the memory's language (the model reads it beside that text).
_READ_PAGE_EN = "Memory {id}: characters {start}-{end} of {total}."
_READ_PAGE_AR = "الذاكرة {id}: الأحرف من {start} إلى {end} من أصل {total}."
_READ_NEXT_EN = "Next page: memory_read(\"{id}\", offset={end})."
_READ_NEXT_AR = "الصفحة التالية: memory_read(\"{id}\", offset={end})."
_READ_LAST_EN = "This is the end of the memory."
_READ_LAST_AR = "هذه نهاية الذاكرة."


def _read_header(page: dict[str, Any]) -> str:
    """memory_read's line before the page, EN or AR by the memory's text."""
    from kazma_core.documents.arabic import is_rtl_dominant

    arabic = is_rtl_dominant(page.get("text") or "")
    values = {"id": page["id"], "start": f"{page['offset'] + 1:,}" if page["total"] else "0",
              "end": f"{page['end']:,}", "total": f"{page['total']:,}"}
    head = (_READ_PAGE_AR if arabic else _READ_PAGE_EN).format(**values)
    if page.get("next_offset") is not None:
        nxt = (_READ_NEXT_AR if arabic else _READ_NEXT_EN).format(id=page["id"], end=page["end"])
    else:
        nxt = _READ_LAST_AR if arabic else _READ_LAST_EN
    return f"{head} {nxt}"


def _chat_kept_out(thread: str, tenant_id: str, *, writing: bool = False) -> bool:
    """Helpers follow their chat, and a write also follows its originating turn."""
    from kazma_core.memory import forget

    source = _origin.get()
    if source:
        thread = source.thread
    if not thread:
        return False
    try:
        if not forget.chat_remembered(thread, tenant_id=tenant_id):
            return True
        return bool(writing and source and forget.turn_kept_out(
            thread, source.turn, source.question, tenant_id=tenant_id, turn_uid=source.uid))
    except (sqlite3.Error, OSError):
        logger.warning("[memory] whether this chat is kept out of memory could not be read", exc_info=True)
        if writing:
            raise RefusedBeforeEffect(_KEPT_OUT_UNREAD) from None
        return True


def _store_kept_out(thread: str, tenant_id: str) -> bool:
    """:func:`_chat_kept_out` for a store; refused when the user's words don't ask to remember."""
    asked = _asked_to_remember()
    kept_out = bool(asked or _origin.get()) and _chat_kept_out(thread, tenant_id, writing=True)
    if not (asked or kept_out):
        raise RefusedBeforeEffect(_NOT_ASKED_TO_REMEMBER)
    return kept_out


#: What a memory read answers in a chat the user keeps out of memory: such a
#: chat neither remembers nor recalls (2026-12; live, a chat kept out still
#: recalled, and a recalled page made its every action ask).
_KEPT_OUT_READ = (
    "Memory is not read in this chat: the user keeps it out of memory, so Kazma neither remembers it "
    "nor recalls other chats here. Answer from this conversation alone. They can let it back in from "
    "the chat's Memory menu, or with /memory on."
)


def _recall_kept_out() -> bool:
    """Whether the chat a memory read runs in is kept out of memory, where
    nothing is recalled (``graph_supervisor`` skips the recall note there
    too). A keep-out that cannot be read is taken as one: the read is
    refused, said at WARNING. Outside a chat, False."""
    from kazma_core.safety.hitl import get_current_tenant_id

    return _chat_kept_out(_chat_of_call()[0], get_current_tenant_id())


def _purge_connection(confirm: bool) -> sqlite3.Connection:
    from kazma_core.memory.schema_v2 import ensure_primary_schema
    from kazma_core.paths import primary_memory_db

    if not confirm:
        return open_reader(primary_memory_db(), check_same_thread=False, schema=True)
    conn = sqlite3.connect(primary_memory_db(), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    ensure_primary_schema(conn)
    return conn


def register_memory_tools(registry: Any) -> None:
    """Register the memory tools onto *registry*."""
    from kazma_core.memory import word_search
    # Helper closures used by the memory tools below. They carry no
    # @registry.register decorator, so they moved with their callers when
    # this module was split out of tool_builtins.py (audit O5).
    # ── Memory admin helpers (shared by thin tools + memory_admin) ──
    def _own_list_message(text: str) -> bool:
        return text == _KEPT_OUT_READ or text.startswith("Error:")

    def _list_reader(path):
        conn = open_reader(path, check_same_thread=False, schema=not writes_suppressed())
        conn.row_factory = sqlite3.Row
        return conn

    def _mem_list_beliefs(q: str = "", limit: int = 30) -> str:
        if _recall_kept_out():
            return _KEPT_OUT_READ

        from kazma_core.paths import primary_memory_db
        from kazma_core.safety.hitl import get_current_tenant_id

        try:
            conn = _list_reader(primary_memory_db())
            tenant = get_current_tenant_id()
            lim = max(1, min(int(limit or 30), 100))
            sql = (
                "SELECT id, subject, predicate, predicate_type, "
                "substr(object,1,240) AS object, confidence, structural_importance "
                "FROM beliefs WHERE valid_until IS NULL AND invalidated_at IS NULL "
                "AND tenant_id=?"
            )
            params: list[Any] = [tenant]
            if (q or "").strip():
                # Word-boundary friendly: normalize _/- to spaces on BOTH
                # sides so 'memory system' matches user_memory_system. Both
                # folded, and by words (word_search, W6).
                word_search.register(conn, word_search.Asked.of(_qnorm(q)))
                sql += (
                    " AND (" + "".join(f"{word_search.holds('phrase', _spoken(c))} OR "
                                       for c in ("subject", "predicate", "object"))
                    + word_search.holds("every", "subject", "predicate", "object") + ")"
                )
            sql += (
                " ORDER BY (structural_importance * confidence) DESC LIMIT ?"
            )
            params.append(lim)
            rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
            conn.close()
            return json.dumps(
                {"count": len(rows), "beliefs": rows},
                ensure_ascii=False,
                indent=2,
            )
        except Exception as exc:
            if writes_suppressed():
                raise
            logger.warning("[memory_list_beliefs] failed: %s", exc)
            return f"Error: memory_list_beliefs failed — {exc}"
    def _mem_list_entities(q: str = "", limit: int = 40) -> str:
        if _recall_kept_out():
            return _KEPT_OUT_READ

        from kazma_core.paths import primary_memory_db
        from kazma_core.safety.hitl import get_current_tenant_id

        try:
            conn = _list_reader(primary_memory_db())
            tenant = get_current_tenant_id()
            lim = max(1, min(int(limit or 40), 100))
            sql = """
                SELECT e.id, e.type, e.name, e.is_high_stakes,
                       (
                         SELECT COUNT(*) FROM beliefs b
                         WHERE b.tenant_id = e.tenant_id
                           AND b.valid_until IS NULL AND b.invalidated_at IS NULL
                           AND (b.subject = e.id OR b.object = e.name
                                OR b.object = e.id OR b.subject = e.name)
                       ) AS belief_count
                FROM entities e
                WHERE e.tenant_id = ?
            """
            params: list[Any] = [tenant]
            if (q or "").strip():
                word_search.register(conn, word_search.Asked.of(_qnorm(q)))
                sql += (
                    " AND (" + "".join(f"{word_search.holds('phrase', _spoken(c))} OR "
                                       for c in ("e.id", "e.name", "e.type"))
                    + word_search.holds("every", "e.id", "e.name", "e.type", word_search.ALIAS_NAMES) + ")"
                )
            sql += " ORDER BY belief_count DESC, e.name ASC LIMIT ?"
            params.append(lim)
            rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
            conn.close()
            return json.dumps(
                {"count": len(rows), "entities": rows},
                ensure_ascii=False,
                indent=2,
            )
        except Exception as exc:
            if writes_suppressed():
                raise
            logger.warning("[memory_list_entities] failed: %s", exc)
            return f"Error: memory_list_entities failed — {exc}"
    def _mem_invalidate(belief_id: str, forget_source_turn: bool = False) -> str:
        from kazma_core.memory.hygiene import invalidate_belief
        from kazma_core.safety.hitl import get_current_tenant_id

        bid = (belief_id or "").strip()
        if not bid:
            raise RefusedBeforeEffect("Error: belief_id required (from list_beliefs)")
        tenant = get_current_tenant_id()
        if bid.startswith("e_"):
            # A memory of a conversation turn (memory_search's id): only the
            # user forgets those, so this is the Memory page's Forget. Live
            # 2026-10-19 the model passed two; "not found" from the facts
            # table was recorded as an unknown effect and failed the turn.
            return _forget_memory(bid, tenant)
        from kazma_core.memory.forget import notes_for_forgotten_facts
        from kazma_core.memory.speakers import may_change_fact, may_forget_turn
        from kazma_core.spaces.scope import bound_asker

        try:
            asker = bound_asker()
            subject, author = _fact_people(bid, tenant)
            if not may_change_fact(tenant, asker, subject):
                raise RefusedBeforeEffect("not_theirs")
            if forget_source_turn and not may_forget_turn(tenant, asker, author):
                # The source turn is another member's: theirs and the space
                # owner's to forget (Spaces S1-11, N32). Nothing was changed.
                raise RefusedBeforeEffect(
                    "Error: that fact's turn is another member's; only its author or the space's "
                    "owner can forget it. Forget the fact alone (forget_source_turn=false).")
            notes = notes_for_forgotten_facts([bid], tenant_id=tenant, asker=asker)
            # The turn's tenant, like the list tools above: an id from another
            # tenant reads as not found.
            result = invalidate_belief(bid, remove_graph=True, tenant_id=tenant)
            if result.get("error") == "not_theirs":
                raise RefusedBeforeEffect("not_theirs")
            if notes:
                # N33: the other member's message stays and holds the words.
                result["note"] = (
                    f"Forgotten. {notes[0]['author']}'s message still holds these words and can "
                    "still be recalled; they or the space's owner can forget it.")
            if not result.get("ok") and result.get("error") == "not found":
                raise RefusedBeforeEffect(
                    f"Error: fact {bid} not found. Fact ids (b_...) come from memory_list_beliefs; "
                    "a memory of a conversation (e_..., from memory_search) is forgotten by "
                    "passing its id here.")
            if forget_source_turn and result.get("ok"):
                # The user asked to forget: the turn the fact came from goes
                # too, or recall finds it and the next turn learns it again
                # (memory.forget.forget_belief_source, live 2026-10-19).
                from kazma_core.memory.forget import forget_belief_source, forget_fact

                result["source_turn"] = forget_belief_source(bid, tenant_id=tenant)
                # And the fact itself, whatever its turn: ended alone, a fact
                # with no source turn kept its value, vector, index words and
                # audit rows (2026-12). After the source turn, which reads
                # its value to find the memories that repeat it.
                result["fact_forgotten"] = forget_fact(bid, tenant_id=tenant)
                result["this_turn_kept_out"] = _keep_this_turn_out()
            return json.dumps(result, ensure_ascii=False, indent=2)
        except RefusedBeforeEffect:
            raise
        except Exception as exc:
            logger.warning("[memory_invalidate] failed: %s", exc)
            return f"Error: memory_invalidate failed — {exc}"

    def _forget_mentions(text: str, forms: list[str] | None = None) -> str:
        import sqlite3

        from kazma_core.memory.forget import APPROVED_FORGET, forget_mentions, mention_too_short
        from kazma_core.safety.hitl import get_current_tenant_id

        needle = (text or "").strip()
        shortest = mention_too_short(needle)  # three letters or digits, folded, in either language
        if shortest:
            raise RefusedBeforeEffect(f"Error: text must have at least {shortest} letters")
        # What the person approved: the fingerprint of the card they saw, set
        # by the chat graph for this call alone (never a model argument). A
        # call that reached here without a card showing what it forgets
        # forgets nothing.
        approved = APPROVED_FORGET.get()
        if not approved:
            raise RefusedBeforeEffect(
                "Error: a forget by text runs only after its approval card, which shows every form it "
                "forgets, is approved in the chat. Nothing was forgotten.")
        try:
            result = forget_mentions(needle, tenant_id=get_current_tenant_id(), forms=forms, approved=approved)
        except (sqlite3.Error, OSError) as exc:
            logger.warning("[memory_forget_mentions] failed: %s", exc, exc_info=True)
            return f"Error: memory_forget_mentions failed — {exc}"
        about_me = ("'About me' holds it: that is the user's own text, which Kazma never edits; "
                    "they change it in Settings, Memory, About me.") if result.get("about_me_holds_it") else ""
        if result.get("error") == "nothing_holds_it" and not result.get("task_records"):
            raise RefusedBeforeEffect(f"Error: no memory or fact holds {needle!r}." + (f" {about_me}" if about_me else ""))
        if result.get("error") == "nothing_holds_it":
            # Memory held none of it, but a task record did, and it was
            # emptied and its work stopped (2026-12): that is an effect.
            result = {"ok": True, "task_records_emptied": result["task_records"],
                      "note": f"No memory or fact held {needle!r}; {result['task_records']} task record(s) that "
                              "held it were emptied and their work stopped.",
                      "about_me_holds_it": result.get("about_me_holds_it", False)}
        if about_me:
            result["about_me_note"] = about_me
        # The person approved this forget's card in this turn: the turn names
        # what it forgot, whatever words asked for it.
        result["this_turn_kept_out"] = _keep_this_turn_out(approved=True)
        return json.dumps(result, ensure_ascii=False, indent=2)

    def _keep_this_turn_out(*, approved: bool = False) -> bool:
        """The turn asking to forget names what it forgets: keep it out of
        memory (``forget.keep_turn_out``) -- when the person approved a
        forget by text in this turn (*approved*: its card showed every form;
        it is never an update), or when the user's own words ask to forget
        (``memory.forget_request``). A model that retires an old memory on
        its own, in a turn that states a new fact ("I moved to Porto last
        month"), forgets that memory and keeps the turn: it is an update, and
        its new fact must be written (the memory plan's finding 16,
        2026-11-22). Until 2026-12 a forget by text asked in Arabic the short
        list missed kept its turn, codeword and all."""
        import sqlite3

        from kazma_core.memory.forget import keep_turn_out
        from kazma_core.memory.forget_request import is_forget_request
        from kazma_core.safety.hitl import get_current_tenant_id

        chat, turn = _chat_of_call()
        question = _turn_question()
        if not approved and _origin.get() and not question:
            return False  # a worker that doesn't know the words can't judge the turn by them
        if not approved and not is_forget_request(question):
            # A by-id retirement may accompany an update. Require evidence
            # from the speaker's own words before retaining that turn.
            from kazma_core.memory.belief_extractor import states_a_fact

            if states_a_fact(question):
                return False
        try:
            return keep_turn_out(chat, turn, question, tenant_id=get_current_tenant_id(), turn_uid=_turn_uid())
        except (sqlite3.Error, OSError):
            logger.warning("[memory] could not keep the forgetting turn out of memory", exc_info=True)
            return False

    def _forget_memory(episode_id: str, tenant: str) -> str:
        import sqlite3

        from kazma_core.memory.forget import forget_episode

        try:
            result = forget_episode(episode_id, tenant_id=tenant, by="user")
        except (sqlite3.Error, OSError) as exc:
            logger.warning("[memory_invalidate] forgetting %s failed: %s", episode_id, exc, exc_info=True)
            return f"Error: forgetting {episode_id} failed — {exc}"
        if result.get("error") == "not_yours":
            raise RefusedBeforeEffect("not_yours")
        if result.get("error") == "not_found":
            raise RefusedBeforeEffect(f"Error: memory {episode_id} not found (ids come from memory_search)")
        result["this_turn_kept_out"] = _keep_this_turn_out()
        return json.dumps(result, ensure_ascii=False, indent=2)
    def _mem_merge_entities(source_id: str, target_id: str) -> str:
        """Merge source into target (beliefs rewired, aliases union)."""
        import json as _json
        import sqlite3
        import time as _time
        import uuid as _uuid

        from kazma_core.memory.schema_v2 import ensure_primary_schema
        from kazma_core.paths import primary_memory_db

        src_id = (source_id or "").strip()
        tgt_id = (target_id or "").strip()
        if not src_id or not tgt_id:
            raise RefusedBeforeEffect("Error: source_id and target_id required")
        if src_id == tgt_id:
            raise RefusedBeforeEffect("Error: source and target must differ")
        conn = None
        try:
            conn = sqlite3.connect(primary_memory_db(), check_same_thread=False)
            conn.row_factory = sqlite3.Row
            ensure_primary_schema(conn)
            # The routes' rule (memory/entity_key.entity_owner): a tenant acts on
            # its own entities, the install's own tenant on the one tenant's
            # that holds the id -- this tool read both rows without asking
            # (Memory audit M21). Source and target are one tenant's: entities
            # are keyed by (tenant_id, id).
            from kazma_core.memory.entity_key import entity_owner
            from kazma_core.memory.entity_protection import merge_refusal
            from kazma_core.safety.hitl import get_current_tenant_id

            caller = get_current_tenant_id()
            conn.execute("BEGIN IMMEDIATE")
            tenant = entity_owner(conn, src_id, caller)
            # The page's rule (memory/entity_protection.py): the hub, the
            # agent, the owner's own names (which may go INTO the hub) and the
            # operator's flag. This tool kept a list of its own, user and
            # assistant only.
            if merge_refusal(conn, src_id, tgt_id, tenant_id=tenant or caller):
                raise RefusedBeforeEffect(f"Error: cannot merge protected source {src_id}")
            src = conn.execute(
                "SELECT id, name, aliases_json FROM entities WHERE id=? AND tenant_id=?", (src_id, tenant)
            ).fetchone() if tenant else None
            tgt = conn.execute(
                "SELECT id, name, aliases_json FROM entities WHERE id=? AND tenant_id=?", (tgt_id, tenant)
            ).fetchone() if tenant else None
            if not src or not tgt:
                raise RefusedBeforeEffect(json.dumps(
                    {"ok": False, "error": "source or target not found"},
                    ensure_ascii=False,
                ))
            from kazma_core.memory.entity_resolution import join_entities

            _check_home_merge(conn, tenant, src_id, src["name"], tgt_id)
            receipt = join_entities(conn, src, tgt, tenant)
            mid = "m_" + _uuid.uuid4().hex[:16]
            now = _time.time()
            conn.execute(
                """INSERT OR IGNORE INTO entity_merges
                   (id, tenant_id, source_entity_id, target_entity_id, status,
                    merge_tier, confidence, requested_at, resolved_at, metadata_json)
                   VALUES (?, ?, ?, ?, 'approved', 'agent_tool', 1.0, ?, ?, ?)""",
                (
                    mid,
                    tenant,
                    src_id,
                    tgt_id,
                    now,
                    now,
                    _json.dumps({"via": "memory_merge_entities"}),
                ),
            )
            conn.commit()
            return json.dumps(
                {
                    "ok": True,
                    "merge_id": mid,
                    "source_id": src_id,
                    "target_id": tgt_id,
                    "status": "approved",
                    "receipt": receipt,
                    "hint": (f"{receipt['ambiguous_facts']} facts kept their bare name because other entities "
                             "share it." if receipt["ambiguous_facts"] else "Beliefs rewired; refresh /memory graph"),
                },
                ensure_ascii=False,
                indent=2,
            )
        except RefusedBeforeEffect:
            raise
        except Exception as exc:
            logger.warning("[memory_merge_entities] failed: %s", exc)
            return f"Error: memory_merge_entities failed — {exc}"
        finally:
            if conn is not None:
                conn.rollback()
                conn.close()
    def _mem_link_entities(
        subject: str, predicate: str, obj: str, *, predicate_type: str = "set"
    ) -> str:
        """Create subject --predicate--> object belief (graph edge)."""
        import sqlite3

        from kazma_core.memory.belief_mutation import mutate_belief
        from kazma_core.memory.fact_names import users_names
        from kazma_core.memory.schema_v2 import ensure_ops_schema, ensure_primary_schema
        from kazma_core.paths import memory_ops_db, primary_memory_db
        from kazma_core.safety.hitl import get_current_tenant_id

        sub, pred = users_names((subject or "").strip(), (predicate or "related_to").strip() or "related_to")
        object_ = (obj or "").strip()
        if not sub or not object_:
            raise RefusedBeforeEffect("Error: subject and object required")
        thread, turn = _chat_of_call()
        if _chat_kept_out(thread, get_current_tenant_id(), writing=True):
            return _KEPT_OUT
        people, asker = _speakers_here(get_current_tenant_id())
        tenant = get_current_tenant_id()
        try:
            primary = sqlite3.connect(
                primary_memory_db(), check_same_thread=False
            )
            primary.row_factory = sqlite3.Row
            ensure_primary_schema(primary)
            try:
                sub, object_, method, check_home = _checked_fact(primary, tenant, people, asker, sub, pred, object_)
            except RefusedBeforeEffect:
                primary.close()
                raise
            ops = sqlite3.connect(
                memory_ops_db(), check_same_thread=False
            )
            ensure_ops_schema(ops)
            from kazma_core.memory.speakers import account_of_entry

            for eid, etype in ((sub, "concept"), (object_, "concept")):
                member = account_of_entry(eid)
                if eid.lower() == "user" or member:
                    etype = "person"
                row = primary.execute(
                    "SELECT id FROM entities WHERE id=? AND tenant_id=?", (eid, tenant)
                ).fetchone()
                if not row:
                    primary.execute(
                        """INSERT OR IGNORE INTO entities
                           (id, tenant_id, type, name, aliases_json, is_high_stakes, metadata_json)
                           VALUES (?, ?, ?, ?, '[]', 0, '{}')""",
                        (eid, tenant, etype,
                         people.display_name(member) if member else eid.replace("_", " ")),
                    )
            primary.commit()
            result = mutate_belief(
                primary,
                sub,
                pred,
                object_,
                ops_conn=ops,
                predicate_type=predicate_type if predicate_type in ("functional", "set", "state") else "set",
                confidence=0.9,
                importance=4,
                extraction_method=method,
                tenant_id=tenant,
                source_session=thread or None,
                source_turn=turn or None,
                source_question=_turn_question(),
                source_turn_uid=_turn_uid(),
                now=_stated_at(),
                replaces_users_fact=False,
                said_by=people.said_by(asker),
            )
            asked = result.get("blocked") == "lower_trust_source" and _put_to_the_user(
                primary, result, value=object_, tenant=tenant, thread=thread, turn=turn, check_home=check_home)
            ops.close()
            primary.close()
            if asked:
                return json.dumps({"ok": True, "stored": False, "asked_the_user": True, "hint": _PUT_TO_THE_USER},
                                  ensure_ascii=False)
            if result.get("blocked") == "lower_trust_source":
                raise RefusedBeforeEffect(json.dumps({"ok": False, "error": "user_fact_stands", "hint": _USER_FACT_STANDS}))
            return json.dumps(
                {
                    "ok": True,
                    "link": result,
                    "subject": sub,
                    "predicate": pred,
                    "object": object_,
                    "hint": "Edge created; use has_project / part_of / owns for hierarchy",
                },
                ensure_ascii=False,
                indent=2,
            )
        except RefusedBeforeEffect:
            raise
        except Exception as exc:
            logger.warning("[memory_link_entities] failed: %s", exc)
            return f"Error: memory_link_entities failed — {exc}"
    def _mem_delete_entity(entity_id: str) -> str:
        import sqlite3

        from kazma_core.memory.entity_resolution import preserve_merge_ledger
        from kazma_core.memory.schema_v2 import ensure_primary_schema
        from kazma_core.paths import primary_memory_db
        from kazma_core.safety.hitl import get_current_tenant_id

        eid = (entity_id or "").strip()
        if not eid:
            raise RefusedBeforeEffect("Error: entity_id required")
        conn = None
        try:
            conn = sqlite3.connect(
                primary_memory_db(), check_same_thread=False
            )
            conn.row_factory = sqlite3.Row
            ensure_primary_schema(conn)
            tenant = get_current_tenant_id()
            # The page's rule (memory/entity_protection.py): the hub, the
            # agent, the owner's own names and the operator's flag.
            from kazma_core.memory.entity_protection import protection

            conn.execute("BEGIN IMMEDIATE")
            if protection(conn, eid, tenant_id=tenant):
                raise RefusedBeforeEffect(f"Error: refusing to delete protected entity '{eid}'")
            row = conn.execute(
                "SELECT id, type, name FROM entities WHERE id=? AND tenant_id=?",
                (eid, tenant),
            ).fetchone()
            if not row:
                raise RefusedBeforeEffect(json.dumps(
                    {"ok": False, "error": "not_found", "entity_id": eid}
                ))
            preserve_merge_ledger(conn, eid, tenant_id=tenant)
            conn.execute(
                "DELETE FROM entity_merges WHERE tenant_id=? AND (source_entity_id=? OR target_entity_id=?)",
                (tenant, eid, eid),
            )
            conn.execute(
                "DELETE FROM entities WHERE id=? AND tenant_id=?",
                (eid, tenant),
            )
            receipt = json.dumps(
                {
                    "ok": True,
                    "deleted": eid,
                    "type": row["type"],
                    "name": row["name"],
                },
                ensure_ascii=False,
            )
            conn.commit()
            return receipt
        except RefusedBeforeEffect:
            raise
        except Exception as exc:
            logger.warning("[memory_delete_entity] failed: %s", type(exc).__name__)
            return "Error: memory_delete_entity failed — nothing was removed."
        finally:
            if conn is not None:
                if conn.in_transaction:
                    conn.rollback()
                conn.close()
    def _mem_purge_empty_entities(*, confirm: bool = False) -> str:
        """Delete entity shells that hold nothing (safe clutter).

        The rule the automatic retire and the Memory page's Hygiene use
        (``entity_retire.plain_empty_shells``): no live fact and nothing but
        the entity's own name. It deleted every entity with no live fact,
        merge redirects and the owner's other names included.
        """
        # The preview lists names. A confirmed deletion returns its receipt.
        if not confirm and _recall_kept_out():
            return _KEPT_OUT_READ

        from kazma_core.memory.entity_retire import plain_empty_shells, retire_empty_entities
        from kazma_core.safety.hitl import get_current_tenant_id

        try:
            conn = _purge_connection(confirm)
            tenant = get_current_tenant_id()
            ids = [eid for _tenant, eid in plain_empty_shells(conn, tenant_id=tenant)]
            if not confirm:
                empty = [
                    {**dict(r), "belief_count": 0}
                    for eid in ids
                    for r in conn.execute(
                        "SELECT id, type, name FROM entities WHERE id=? AND tenant_id=?", (eid, tenant)
                    ).fetchall()
                ]
                conn.close()
                return json.dumps(
                    {
                        "ok": True,
                        "dry_run": True,
                        "would_delete": len(empty),
                        "entities": empty,
                        "hint": "Call again with confirm=true to delete these shells.",
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            deleted = retire_empty_entities(conn, ids, tenant_id=tenant)
            conn.commit()
            conn.close()
            return json.dumps(
                {
                    "ok": True,
                    "dry_run": False,
                    "deleted": deleted,
                    "count": len(deleted),
                },
                ensure_ascii=False,
                indent=2,
            )
        except Exception as exc:
            logger.warning("[memory_purge_empty_entities] failed: %s", exc)
            return f"Error: memory_purge_empty_entities failed — {exc}"
    def _memory_store_sync(text: str, metadata: str = "{}") -> str:
        from kazma_core.safety.hitl import get_current_tenant_id

        thread, turn = _chat_of_call()
        if _store_kept_out(thread, get_current_tenant_id()):
            return _KEPT_OUT
        try:
            meta = json.loads(metadata) if isinstance(metadata, str) else metadata
        except json.JSONDecodeError:
            meta = {"raw": metadata}
        if not isinstance(meta, dict):
            meta = {"raw": meta}
        # V2 native write — the single memory write path (V1 removed).
        # Episode = raw text snapshot. Beliefs: rotating current facts
        # (grok_next_reset, …) use functional supersede; everything else
        # still lands as additive ``noted`` set-beliefs.
        import sqlite3

        from kazma_core.memory.belief_mutation import _classify_predicate, mutate_belief
        from kazma_core.memory.current_facts import fact_candidates
        from kazma_core.memory.dual_write import mirror_episode
        from kazma_core.memory.schema_v2 import ensure_ops_schema, ensure_primary_schema
        from kazma_core.paths import memory_ops_db, primary_memory_db

        primary = sqlite3.connect(
            primary_memory_db(), check_same_thread=False, isolation_level=None
        )
        primary.row_factory = sqlite3.Row
        ops = sqlite3.connect(
            memory_ops_db(), check_same_thread=False, isolation_level=None
        )
        try:
            ensure_primary_schema(primary)
            ensure_ops_schema(ops)
            _tenant = get_current_tenant_id()
            refusal, method = _agent_write(text)
            if refusal:
                return refusal
            # Whose note this is (Spaces S1-11): in a shared space it is
            # filed under the asker's own entry, and names them.
            people, asker = _speakers_here(_tenant)
            if people.entry_for(asker) is None:
                return _NO_SPEAKER
            note_meta = _with_turn_uid({"chat": thread, "chat_turn": turn}, turn) if thread else {}
            question = _turn_question() if thread and turn else ""
            if question:
                from kazma_core.memory.forget import TURN_SHA, question_sha

                # Which turn of that number it is: a forget of another turn
                # numbered the same leaves it (forget._chat_notes).
                note_meta[TURN_SHA] = question_sha(question)
            if people.said_by(asker):
                note_meta["said_by"] = asker
            # The note is the model's words; when its turn read outside text
            # it is stamped as the turn's episode is (the poisoning fix's
            # review: an unstamped note laundered a page into memory).
            note_meta.update(_note_stamp(method))
            from kazma_core.memory.fact_names import users_names
            from kazma_core.memory.provenance import screen_agent_text

            current = fact_candidates(text, meta)
            checked = {}
            omitted = []
            ask_home = False
            for index, fact in enumerate(current, 1):
                subject, predicate = users_names(fact.get("subject") or "user", fact["predicate"])
                value = str(fact["object"])
                try:
                    sub, obj, source, check_home = _checked_fact(
                        primary, _tenant, people, asker, subject, predicate, value, note=text, note_method=method,
                    )
                except RefusedBeforeEffect as exc:
                    reason = {_FROM_OUTSIDE: "outside text", _NO_SPEAKER: "member entry"}.get(str(exc), str(exc))
                    if reason == _HOME_NOT_STORED:
                        ask_home = True
                        reason = "unconfirmed home with outside text" if _outside_turn() else "unconfirmed home"
                    if reason.startswith("Not stored"):
                        reason = "refused by screen"
                    label = "" if screen_agent_text(predicate.replace("_", " ")) else " " + predicate[:60]
                    omitted.append(f"#{index}{label} ({reason})")
                    continue
                # A list keeps each of its values, one home or reset date the last one.
                listed = _classify_predicate(predicate, fact["predicate_type"], source=source) == "set"
                checked[sub, predicate, obj if listed else ""] = fact, sub, predicate, obj, source, check_home
            # Episode (raw text snapshot) — always keep diary trail
            # Filed under the tool's own name, never a chat the call's
            # arguments name: the chat it came from is ``note_meta`` above,
            # read from the call itself.
            eid = mirror_episode(
                session_id="memory_store",
                turn_number=turn,
                user_text=text,
                source="memory_store_tool",
                tenant_id=_tenant,
                metadata=note_meta or None,
            )
            actions: list[dict] = []
            if current:
                for fact, subject, predicate, value, source, check_home in checked.values():
                    actions.append(
                        mutate_belief(
                            primary,
                            subject,
                            predicate,
                            value,
                            ops_conn=ops,
                            predicate_type=fact.get("predicate_type") or "functional",
                            confidence=1.0,
                            importance=5,
                            extraction_method=source,
                            tenant_id=_tenant,
                            source_session=thread or None,
                            source_turn=turn or None,
                            source_question=_turn_question(),
                            source_turn_uid=_turn_uid(),
                            now=_stated_at(),
                            cfg=None,
                            replaces_users_fact=False,
                            said_by=people.said_by(asker),
                        )
                    )
                    if actions[-1].get("blocked") == "lower_trust_source" and _put_to_the_user(
                            primary, actions[-1], value=value, tenant=_tenant, thread=thread,
                            turn=turn, check_home=check_home):
                        actions[-1]["asked_the_user"] = True
            else:
                # Generic free-text remember — additive diary belief
                actions.append(
                    mutate_belief(
                        primary,
                        people.entry_for(asker) or "user",
                        "noted",
                        text[:1000],
                        ops_conn=ops,
                        predicate_type="set",
                        confidence=1.0,
                        importance=5,
                        extraction_method=method,
                        tenant_id=_tenant,
                        source_session=thread or None,
                        source_turn=turn or None,
                        source_question=_turn_question(),
                        source_turn_uid=_turn_uid(),
                        now=_stated_at(),
                        cfg=None,
                        said_by=people.said_by(asker),
                    )
                )
            bids = [a.get("belief_id", "") for a in actions if a.get("belief_id")]
            supersedes = sum(1 for a in actions if a.get("action") == "supersede")
            stands = sum(1 for a in actions if a.get("blocked") == "lower_trust_source")
            asked = sum(1 for a in actions if a.get("asked_the_user"))
            if eid or bids:
                detail = f"beliefs={','.join(bids) or 'n/a'}"
                if supersedes:
                    detail += f", superseded={supersedes}"
                note = f" {_PUT_TO_THE_USER}" if asked else (f" {_USER_FACT_STANDS}" if stands else "")
                if omitted:
                    note += " Facts not stored: " + ", ".join(omitted[:10])
                    if len(omitted) > 10:
                        note += f" and {len(omitted) - 10} more"
                if ask_home:
                    note += " " + _HOME_NOT_STORED
                return f"Stored memory (v2 episode={eid or 'n/a'}, {detail}).{note}"
            return "Error: memory store failed — V2 write returned no ids."
        except Exception as exc:
            logger.warning("[memory_store] V2 write failed: %s", exc)
            return f"Error: memory store failed — {exc}"
        finally:
            primary.close()
            ops.close()


    @registry.register(
        description=(
            "Search long-term memory for relevant past conversations, facts, or preferences. "
            "Use this before answering questions that may require context from earlier sessions."
        ),
        category="memory",
    )
    async def memory_search(query: str, limit: int = 5) -> str:
        # Recall reads SQLite and embeds the query: in a thread, never on the
        # loop that serves every chat stream (AGENTS §35). An async tool runs
        # on the loop; the registry threads only sync ones.
        body, own = await asyncio.to_thread(_memory_search_sync, query, limit)
        return _fence_result(body, own=own)

    def _memory_search_sync(query: str, limit: int) -> tuple[str, bool]:
        # V2 cognitive recall — the single memory read path (V1 removed).
        # Returns its results even when empty: an empty result is a real
        # "no memories match", not a signal to consult a legacy store.
        try:
            from kazma_core.memory.recall import _CUT, recall as v2_recall
            from kazma_core.safety.hitl import get_current_tenant_id
            from kazma_core.spaces.scope import bound_asker

            from kazma_core.memory.limits import RECALL_LIMIT_MAX

            if _recall_kept_out():
                return _KEPT_OUT_READ, True
            # The asker reads a shared space as theirs (Spaces S1-11). The
            # model's limit is bounded (the C4 review: recall's id lists fail
            # past SQLite's 32,766 variables), and a cut is said.
            asker = bound_asker()
            asked = int(limit or 1)
            limit = max(1, min(asked, RECALL_LIMIT_MAX))
            result = v2_recall(query, limit=limit, tenant_id=get_current_tenant_id(), asker=asker,
                               local_only=writes_suppressed())
            if writes_suppressed() and (result.degraded or result.beside_unread):
                raise RuntimeError("Incomplete memory preview")
            if result.failed:
                # Recall catches its own failures and says so in `degraded`
                # (AUD-026): no search ran, so neither "nothing found" nor
                # "keyword matches only" is true.
                return f"{_RECALL_DEGRADED} ({result.degraded})", True
            from kazma_core.english_count import count_noun
            from kazma_core.language_lock import in_their_language

            body, omitted = _search_list(result, get_current_tenant_id(), asker)
            # What the search could not read or was not asked, each its own
            # sentence in the question's language. The mirror unread for the
            # top-up says this install's memories were searched in full
            # (recall-strict M1) -- only when they were: not beside "keyword
            # matches only" (recall-strict delta review Low 1).
            mirror = " ".join(note for note in (
                _limit_note(query, asked, RECALL_LIMIT_MAX) if asked > RECALL_LIMIT_MAX else "",
                _beside_note(query) if result.beside_unread else "",
                _mirror_note(query, whole=not result.degraded) if result.mirror_unread else "",
                in_their_language(
                    query,
                    f"Not shown: {count_noun(omitted, 'more result')}. memory_list lists all facts and conversations.",
                    f"لم يُعرض {omitted} من النتائج، ويعرض memory_list كل الحقائق والمحادثات.",
                ) if omitted else "",
            ) if note)
            if result.degraded == _CUT:
                note = in_their_language(
                    query, "Memory search ran out of time and was incomplete.",
                    "انتهت مهلة البحث في الذاكرة قبل اكتماله.",
                )
                note = f"{note} {mirror}".rstrip()
                return (note + "\n" + body, False) if body else (note, True)
            if result.degraded:
                # Not "nothing remembered": a search that could not look by
                # meaning says so (Memory audit M16).
                note = f"Memory search was incomplete ({result.degraded}); keyword matches only. {mirror}".rstrip()
                if body:
                    return note + "\n" + body, False
                return note + " " + _RECALL_DEGRADED, True
            if body:
                return (f"{mirror}\n{body}" if mirror else body), False
            if mirror:
                # The search ran in full here and found nothing: no failure
                # (recall-strict review L3).
                return f"No relevant memories found among this install's memories. {mirror}", True
            return "No relevant memories found.", True
        except Exception as exc:
            if writes_suppressed():
                raise
            logger.warning("[memory_search] V2 recall failed: %s", exc)
            return _RECALL_DEGRADED, True
    @registry.register(
        description=(
            "Read one memory of a conversation whole, by its id (e_..., from memory_search or a "
            "recalled memory marked 'not shown'). Long memories come a page at a time: pass the "
            "offset the previous page names. Read-only."
        ),
        category="memory",
    )
    async def memory_read(id: str, offset: int = 0) -> str:
        from kazma_core.safety.prompt_fence import fence_untrusted

        # SQLite: in a thread, never on the loop (AGENTS §35).
        page = await asyncio.to_thread(_memory_read_sync, id, offset)
        if isinstance(page, str):
            return page
        # Kazma's own line outside the fence, in the memory's language; the
        # memory itself inside it (data, never instructions).
        from kazma_core.memory.outside_source import tagged

        # The tag (a turn that read outside text) on every page, before the
        # fence: memory.outside_source's one tag decision.
        text = tagged(page["text"], kind="episode", outside=bool(page.get("outside")))
        return _read_header(page) + "\n" + fence_untrusted(text, source="memory_read")

    def _memory_read_sync(memory_id: str, offset: int) -> dict[str, Any] | str:
        """One page of a memory (``episode_read.read_episode``), or Kazma's
        own message saying why there is none."""
        from kazma_core.memory.episode_read import read_episode
        from kazma_core.safety.hitl import get_current_tenant_id
        from kazma_core.spaces.scope import bound_asker

        if _recall_kept_out():
            return _KEPT_OUT_READ
        mid = str(memory_id or "").strip()
        if not mid:
            return "Error: memory_read needs the memory's id (e_..., from memory_search)."
        try:
            start = max(0, int(offset or 0))
        except (TypeError, ValueError):
            return "Error: offset is a number of characters (0, or the offset the previous page names)."
        try:
            # Under who said it, for the one reading (finding 23).
            page = read_episode(mid, tenant_id=get_current_tenant_id(), offset=start, asker=bound_asker())
        except (sqlite3.Error, OSError):
            if writes_suppressed():
                raise
            logger.warning("[memory_read] the memory database could not be read", exc_info=True)
            return "Error: the memory could not be read right now. This is NOT a missing memory."
        if page is None:
            return (f"No memory {mid} here: it was forgotten, or it is not this space's. "
                    "memory_search lists the memories you can read.")
        return page

    @registry.register(
        description=(
            "List EVERY memory about a subject or a name, or from a time, a page at a time: the facts "
            "and the conversations, newest first, each with its id (memory_read reads a conversation "
            "whole). Use it to count or list ('how many times...', 'all my subscriptions'), when the "
            "recalled memories are only the best few. about: the words every memory must hold (empty: "
            "all of them). when: a time, as words ('last week', 'in August', 'الشهر الماضي') or ISO "
            "('2026-08', '2026-08-01..2026-08-31'); empty: any time. offset: the next page's, as the "
            "previous page names. Read-only."
        ),
        category="memory",
    )
    async def memory_list(about: str = "", when: str = "", offset: int = 0) -> str:
        from kazma_core.safety.prompt_fence import fence_untrusted

        # SQLite and the settings store (the zone): in a thread (AGENTS §35).
        listing = await asyncio.to_thread(_memory_list_sync, about, when, offset)
        if isinstance(listing, str):
            return listing
        head, body = listing
        # Kazma's own line outside the fence; the memories inside it.
        return head if not body else head + "\n" + fence_untrusted(body, source="memory_list")

    def _memory_list_sync(about: str, when: str, offset: Any) -> tuple[str, str] | str:
        """``(Kazma's line, the page)`` of ``memory_list.list_memories``, or
        Kazma's own message saying why there is none."""
        from kazma_core.memory.memory_list import list_memories
        from kazma_core.safety.hitl import get_current_tenant_id
        from kazma_core.spaces.scope import bound_asker

        if _recall_kept_out():
            return _KEPT_OUT_READ
        try:
            start = max(0, int(offset or 0))
        except (TypeError, ValueError):
            return "Error: offset is a number of memories (0, or the offset the previous page names)."
        try:
            listing = list_memories(tenant_id=get_current_tenant_id(), about=str(about or ""),
                                    when=str(when or ""), offset=start, asker=bound_asker())
        except (sqlite3.Error, OSError):
            if writes_suppressed():
                raise
            logger.warning("[memory_list] the memory database could not be read", exc_info=True)
            return "Error: memory could not be listed right now. This is NOT an empty memory."
        if when and listing.period is None:
            return (f"memory_list could not read the time {when!r}: give it as words ('last week', "
                    "'in August') or ISO ('2026-08', '2026-08-01..2026-08-31').")
        if not listing.total:
            return _nothing_listed(about, when)
        last = listing.offset + len(listing.lines)
        head = f"Memories {listing.offset + 1}-{last} of {listing.total}."
        if listing.next_offset is not None:
            head += f" Next page: memory_list(about={about!r}, when={when!r}, offset={listing.next_offset})."
        body = "\n".join(f"- [{line['date']}] {line['text']} ({line['kind']} {line['id']})"
                         for line in listing.lines)
        return head, body

    @registry.register(
        description=(
            "MEMORY ADMIN (read+write). Prefer this over SQL for all memory maintenance. "
            "action=list_beliefs|list_entities|invalidate|delete_entity|purge_empty_entities|"
            "merge|link|help. "
            "Graph cleanup: merge (id=source, target=keep), link (subject, predicate, object). "
            "Example hierarchy: link subject=user predicate=has_project object=kazma; "
            "link subject=kazma predicate=has_part object=kazma_framework. "
            "Merge duplicate shells into one: merge id=kazma_app target=kazma. "
            "Delete junk entity true/false: delete_entity id=true. "
            "DO NOT use memory_store to restructure the graph — store only adds notes. "
            "Only for explicit user requests to maintain/clean memory — never "
            "because a text you are rewriting or composing should mention memory."
        ),
        category="memory",
    )
    async def memory_admin(
        action: str = "help",
        id: str = "",
        q: str = "",
        limit: int = 40,
        confirm: bool = False,
        target: str = "",
        subject: str = "",
        predicate: str = "related_to",
        object: str = "",
    ) -> str:
        # Models often call memory_admin with {} — never require action.
        act = (action or "help").strip().lower().replace("-", "_")
        if act in ("help", "", "actions", "none", "null"):
            return json.dumps(
                {
                    "actions": [
                        "list_beliefs",
                        "list_entities",
                        "invalidate",
                        "delete_entity",
                        "purge_empty_entities",
                        "merge",
                        "link",
                        "help",
                    ],
                    "writes": [
                        "invalidate",
                        "delete_entity",
                        "purge_empty_entities",
                        "merge",
                        "link",
                    ],
                    "examples": [
                        {"action": "list_entities", "q": "kazma"},
                        {"action": "merge", "id": "kazma_app", "target": "kazma"},
                        {
                            "action": "link",
                            "subject": "user",
                            "predicate": "has_project",
                            "object": "kazma",
                        },
                        {
                            "action": "link",
                            "subject": "kazma",
                            "predicate": "has_part",
                            "object": "kazma_framework",
                        },
                        {"action": "delete_entity", "id": "true"},
                        {"action": "purge_empty_entities", "confirm": True},
                    ],
                    "graph_shape_goal": "user → has_project → kazma → has_part → …",
                },
                ensure_ascii=False,
                indent=2,
            )
        # Every action is SQLite: in a thread, like memory_store.
        if act in ("list_beliefs", "beliefs"):
            text = await asyncio.to_thread(_mem_list_beliefs, q=q, limit=limit)
            return _fence_result(text, own=_own_list_message(text))
        if act in ("list_entities", "entities"):
            text = await asyncio.to_thread(_mem_list_entities, q=q, limit=limit)
            return _fence_result(text, own=_own_list_message(text))
        if act in ("invalidate", "invalidate_belief"):
            return await asyncio.to_thread(_mem_invalidate, id)
        if act in ("delete_entity", "delete"):
            return await asyncio.to_thread(_mem_delete_entity, id)
        if act in ("purge_empty_entities", "purge_empty", "purge"):
            return await asyncio.to_thread(_mem_purge_empty_entities, confirm=bool(confirm))
        if act in ("merge", "merge_entities"):
            return await asyncio.to_thread(_mem_merge_entities, id or subject, target or object)
        if act in ("link", "link_entities", "edge"):
            return await asyncio.to_thread(
                _mem_link_entities, subject or id, predicate, object or target
            )
        raise RefusedBeforeEffect(f"Error: unknown action {action!r}. "
            "Use action=help for the list.")
    @registry.register(
        description=(
            "WRITE: Merge memory entity source into target. Beliefs rewired; "
            "use for duplicate shells (kazma_app → kazma, acme_project → acme). "
            "Protected: cannot merge away the hub (user), the agent, the owner's own "
            "names or an entity the operator protected. Prefer over memory_store for cleanup."
        ),
        category="memory",
    )
    async def memory_merge_entities(source_id: str, target_id: str) -> str:
        return await asyncio.to_thread(_mem_merge_entities, source_id, target_id)
    @registry.register(
        description=(
            "WRITE: Link two entities with a belief edge subject--predicate-->object. "
            "Use for graph hierarchy e.g. user has_project kazma; kazma has_part "
            "kazma_file_index. Creates missing entity rows. Not for free-text notes "
            "(memory_store keeps a note when the user asks to remember)."
        ),
        category="memory",
    )
    async def memory_link_entities(
        subject: str,
        object: str,
        predicate: str = "related_to",
        predicate_type: str = "set",
    ) -> str:
        return await asyncio.to_thread(
            _mem_link_entities, subject, predicate, object, predicate_type=predicate_type
        )
    @registry.register(
        description=(
            "List active long-term memory beliefs (V2). Optional q filter. "
            "For deletes use memory_admin action=invalidate. Not SQL."
        ),
        category="memory",
    )
    async def memory_list_beliefs(q: str = "", limit: int = 30) -> str:
        text = await asyncio.to_thread(_mem_list_beliefs, q=q, limit=limit)
        return _fence_result(text, own=_own_list_message(text))
    @registry.register(
        description=(
            "WRITE: Soft-invalidate one belief by id (from memory_list_beliefs). "
            "Use it ONLY when the user asks you to forget something or says a fact is "
            "wrong. NEVER call it to record a change the user told you (a move, a new "
            "job, a new name): Kazma updates the fact from their own words, or asks them "
            "to confirm the change, and retiring the old fact yourself loses it. "
            "Also: memory_admin action=invalidate id=… "
            "When the USER asks you to forget something they told you, pass "
            "forget_source_turn=true: the conversation turn the fact came from is "
            "forgotten too (as the Memory page's Forget does), so it is neither "
            "recalled nor learned again. Leave it false when the user only says a fact "
            "is wrong. A memory id (e_..., from memory_search) forgets that "
            "conversation memory and the facts its turn produced (the user's Forget)."
        ),
        category="memory",
    )
    async def memory_invalidate(belief_id: str, forget_source_turn: bool = False) -> str:
        return await asyncio.to_thread(_mem_invalidate, belief_id, bool(forget_source_turn))
    @registry.register(
        description=(
            "WRITE: Forget EVERY memory of a conversation, every fact (current, ended or "
            "archived), weekly summary, entity and lesson that contains this text as whole "
            "words (at least 3 letters). Use when the user asks to forget everything that "
            "mentions something (a codeword, a number, a name): memory_search shows only the "
            "best few matches, so forgetting its hits one by one leaves the rest. By default "
            "only the exact form is forgotten: the word as the user wrote it. The approval "
            "card lists every other form the memory holds, each with its count and an "
            "example: with a prefix ('وعمر', 'لعمر', 'بسام'), with or without the article "
            "('العمر', 'للعنود'), another spelling ('رحمه', 'Jose'), another case ('will'), "
            "a capital that only starts a sentence (written '^Will'), joined to digits or a "
            "handle ('Omar2', '@omar_99'), a name or id Kazma keeps (written '#omar_khaled'), "
            "or the name in the other alphabet. 'forms' forgets exactly the forms the user "
            "chose, written as the card writes them: call again with them when the user asks "
            "for other forms. Each memory is forgotten as the Memory page's Forget does. "
            "'About me' is the user's own text: it is never changed, and the answer says when "
            "it holds the text. In a shared space someone who does not own it forgets only "
            "their own messages and the facts about them. Returns the ids forgotten."
        ),
        category="memory",
    )
    async def memory_forget_mentions(text: str, forms: list[str] | None = None) -> str:
        return await asyncio.to_thread(_forget_mentions, text, forms)
    @registry.register(
        description=(
            "List memory entities with belief counts. "
            "To delete empty shells: memory_admin action=purge_empty_entities confirm=true. "
            "To delete one: memory_delete_entity or memory_admin action=delete_entity."
        ),
        category="memory",
    )
    async def memory_list_entities(q: str = "", limit: int = 40) -> str:
        text = await asyncio.to_thread(_mem_list_entities, q=q, limit=limit)
        return _fence_result(text, own=_own_list_message(text))
    @registry.register(
        description=(
            "WRITE: Delete one memory entity by id (e.g. empty shell). "
            "Protected: user/assistant/kazma. Also memory_admin action=delete_entity."
        ),
        category="memory",
    )
    async def memory_delete_entity(entity_id: str) -> str:
        return await asyncio.to_thread(_mem_delete_entity, entity_id)
    @registry.register(
        description=(
            "WRITE: Purge entity shells with zero active beliefs (safe clutter cleanup). "
            "Dry-run by default (confirm=false). Set confirm=true to delete. "
            "Also: memory_admin action=purge_empty_entities confirm=true."
        ),
        category="memory",
    )
    async def memory_purge_empty_entities(confirm: bool = False) -> str:
        return await asyncio.to_thread(_mem_purge_empty_entities, confirm=bool(confirm))
    @registry.register(
        description=(
            "Store a note in long-term memory, ONLY when the user's own words ask you to "
            "remember something (\"remember that ...\", \"don't forget ...\", \"note that ...\", "
            "\"تذكر ...\", \"احفظ ...\"); any other call is refused and stores nothing. "
            "Every turn is already remembered and the facts the user states are learned "
            "from it, so a fact the user simply tells you needs no note: storing it would "
            "keep it twice. "
            "DO NOT use this to restructure/clean the entity graph — for merge shells, "
            "link user→kazma→parts, or delete junk nodes (true/false) use "
            "memory_merge_entities / memory_link_entities / memory_admin / memory_delete_entity. "
            "For rotating single-valued facts (e.g. 'my Grok next weekly reset is …', "
            "'ZCode next reset is …'), pass metadata JSON with "
            '{"predicate":"grok_next_reset","object":"<when>"} or '
            '{"service":"grok","next_reset":"<when>"} so the new value SUPERSEDES '
            "the previous one instead of stacking duplicates. Free text that mentions "
            "a product next/weekly reset is auto-classified the same way. "
            "To remove beliefs use memory_invalidate — never raw SQL. "
            "Never call it because a reply you are writing should mention or "
            "reference memory."
        ),
        category="memory",
    )
    async def memory_store(text: str, metadata: str = "{}") -> str:
        # Two SQLite writers with schema-ensure and belief mutation — off the
        # event loop so a lock wait cannot stall SSE/WebSocket streams (F-06).
        return await asyncio.to_thread(_memory_store_sync, text, metadata)
