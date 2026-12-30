"""The speech keys saved on Settings -> Voice, one setting per service.

Until 2026-12-25 one setting held one key, so the key of the service chosen
before was sent to the next one with every recording. A key's name now says
whose it is, whoever changes the chosen service: a page, a tool, a restore.

The one key of an older Kazma stays where it is and is never copied: a start
in production, or with several people, may not read it (it is kept under the
person who saved it). Only whose it is gets written down, before another
service can be chosen (:func:`note_old_key`).
"""

from __future__ import annotations

import logging
from typing import Any

from kazma_core.observability.log_words import words_for_log

__all__ = ["OLD_KEY", "OLD_KEY_FOR", "note_old_key", "save_choice", "saved_key"]

logger = logging.getLogger(__name__)

#: The one key of an older Kazma, and the service it was typed for.
OLD_KEY, OLD_KEY_FOR = "voice.stt_api_key", "voice.stt.whose.old_key"
_PROVIDER, _ADDRESS = "voice.stt_provider", "voice.stt_base_url"
#: NVIDIA's speech address is typed: its key is for the address typed beside it.
_NVIDIA_ADDRESS = "voice.stt.whose.nvidia_base_url"
_SERVICES = frozenset({"cohere", "groq", "nvidia", "openai"})


def _text(value: Any) -> str:
    text = str(value or "").strip()
    return "" if text.lower() == "none" else text


def _key_setting(service: str) -> str | None:
    """The setting that holds *service*'s key, None for one that takes none."""
    service = service.strip().lower()
    return f"voice.stt.{service}.api_key" if service in _SERVICES else None


def _old_key_service(voice: Any) -> str:
    """Whose the old key is: as written down, else the chosen service's."""
    return (_text(voice.stored(OLD_KEY_FOR)) or _text(voice.get(_PROVIDER)) or "openai").lower()


def saved_key(service: str, store: Any = None) -> str | None:
    """The key saved on Settings -> Voice for *service*, else None. NVIDIA's
    only while its address is the one the key was typed for. Blocking."""
    from kazma_core.security.url_credentials import same_address

    name, service = _key_setting(service), service.strip().lower()
    if name is None:
        return None
    if store is None:
        from kazma_core.config_store import get_config_store

        store = get_config_store()
    voice = store.snapshot("voice")
    key, typed_for = _text(voice.stored(name)), voice.stored(_NVIDIA_ADDRESS)
    if not key and _old_key_service(voice) == service:
        key = _text(voice.stored(OLD_KEY))
        if typed_for is None:  # nothing written down yet: as before the update
            return key or None
    if service == "nvidia" and not same_address(_text(voice.get(_ADDRESS)), _text(typed_for)):
        return None
    return key or None


def _whose_old_key(voice: Any) -> list[tuple[str, Any, str]]:
    """The rows that say whose the old key is, while nothing says it yet."""
    if _text(voice.stored(OLD_KEY_FOR)):
        return []
    service = _old_key_service(voice)
    rows = [(OLD_KEY_FOR, service, "voice")]
    if service == "nvidia" and voice.stored(_NVIDIA_ADDRESS) is None:
        rows.append((_NVIDIA_ADDRESS, _text(voice.get(_ADDRESS)), "voice"))
    return rows


def note_old_key(store: Any) -> None:
    """At each start of an install that holds an old key: write down whose it
    is, once. A refused write never stops the start; the next one tries again."""
    from kazma_core.safety.deployment_policy import policy_read_failures

    try:
        rows = _whose_old_key(store.snapshot("voice"))
        if not rows:
            return
        store.batch_set(rows)
    except policy_read_failures() as exc:
        logger.warning("[STT] whose the saved speech key is could not be written down (%s); "
                       "the next start tries again", type(exc).__name__)
        return
    service = rows[0][1]
    if _key_setting(service):
        logger.info("[STT] the saved speech key belongs to %s alone now", service)
    else:
        logger.warning("[STT] the saved speech key is not used: %s takes none, so whose it is is not known. "
                       "Type it again on Settings -> Voice, beside its service",
                       service if service == "faster-whisper" else words_for_log(service))


def save_choice(store: Any, service: str | None, address: str | None, typed: str,
                *, key_for: tuple[str, str] | None, other: list[tuple[str, Any, str]]) -> bool:
    """Commit the patch together. Refuse a key if its destination changed."""
    voice = store.snapshot("voice")
    chosen = service if service is not None else _text(voice.get(_PROVIDER)) or "openai"
    target = address if address is not None else _text(voice.get(_ADDRESS))
    if typed and key_for is not None and [_text(v) for v in key_for] != [_text(chosen), _text(target)]:
        return False
    name = _key_setting(chosen)
    rows = _whose_old_key(voice) if voice.stored(OLD_KEY, "") != "" else []  # also a key that cannot be read here
    if service is not None:
        rows.append((_PROVIDER, service, "voice"))
    if address is not None:
        rows.append((_ADDRESS, address, "voice"))
    if typed and name:
        rows.append((name, typed, "voice"))
        if name == _key_setting("nvidia"):
            rows = [row for row in rows if row[0] != _NVIDIA_ADDRESS] + [(_NVIDIA_ADDRESS, target, "voice")]
    rows.extend(other)
    if store.batch_set(rows) != len(rows):
        raise RuntimeError("Incomplete voice settings write")
    return True
