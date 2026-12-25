"""The speech keys saved on Settings -> Voice, one setting per service.

Until 2026-12-25 one setting held one key, so the key of the service chosen
before was sent to the next one with every recording. A key's name now says
whose it is, whoever changes the chosen service: a page, a tool, a restore.
"""

from __future__ import annotations

import logging
from typing import Any

from kazma_core.observability.log_words import words_for_log

__all__ = ["OLD_KEY", "key_setting", "move_old_key", "save_choice", "saved_key", "with_own_names"]

logger = logging.getLogger(__name__)

#: The one key of an older Kazma. Read only to be moved (:func:`move_old_key`).
OLD_KEY = "voice.stt_api_key"
_PROVIDER, _ADDRESS = "voice.stt_provider", "voice.stt_base_url"
#: NVIDIA's speech address is typed, so its key is kept with the one it was typed for.
_NVIDIA, _NVIDIA_ADDRESS = "voice.stt.nvidia.api_key", "voice.stt.nvidia.address"
_SERVICES = frozenset({"cohere", "groq", "nvidia", "openai"})


def _text(value: Any) -> str:
    text = str(value or "").strip()
    return "" if text.lower() == "none" else text


def key_setting(service: str) -> str | None:
    """The setting that holds *service*'s key, None for one that takes none."""
    service = service.strip().lower()
    return f"voice.stt.{service}.api_key" if service in _SERVICES else None


def saved_key(service: str, store: Any = None) -> str | None:
    """The key saved on Settings -> Voice for *service*, else None. NVIDIA's
    only while its address is the one the key was typed for. Blocking."""
    from kazma_core.security.url_credentials import same_address

    name = key_setting(service)
    if name is None:
        return None
    if store is None:
        from kazma_core.config_store import get_config_store

        store = get_config_store()
    voice = store.snapshot("voice")
    if name == _NVIDIA and not same_address(_text(voice.get(_ADDRESS)), _text(voice.get(_NVIDIA_ADDRESS))):
        return None
    return _text(voice.get(name)) or None


def _rows(service: str, key: str, address: str) -> list[tuple[str, Any, str]]:
    name = key_setting(service)
    if name is None:
        return []
    return [(name, key, "voice"), *([(_NVIDIA_ADDRESS, address, "voice")] if name == _NVIDIA else [])]


def save_choice(store: Any, service: str, address: str, typed: str) -> None:
    """Save the service chosen on Settings -> Voice, the typed address, and
    the key typed for that service (empty: its saved one stays)."""
    move_old_key(store)
    rows = _rows(service, typed, address) if typed else []
    store.batch_set([(_PROVIDER, service, "voice"), (_ADDRESS, address, "voice"), *rows])
    if rows:
        store.delete(OLD_KEY)  # one that move_old_key could give to nobody


def move_old_key(store: Any) -> None:
    """Give an older Kazma's one key to the service chosen now, at the start
    and before another is chosen. A newer key of that service stands. For a
    service that takes no key it stays, unused: whose it is cannot be known."""
    voice = store.snapshot("voice")
    key = _text(voice.stored(OLD_KEY))
    if not key:
        return
    service = _text(voice.get(_PROVIDER)) or "openai"
    rows = _rows(service, key, _text(voice.get(_ADDRESS)))
    if not rows:
        logger.warning("[STT] an older saved speech key is not used: %s takes none, so whose it is is not known. "
                       "Type it again on Settings -> Voice, beside its service", words_for_log(service))
        return
    if not _text(voice.stored(rows[0][0])):
        store.batch_set(rows)
        if _text(store.snapshot("voice").stored(rows[0][0])) != key:
            logger.warning("[STT] the saved speech key could not be moved to its service's setting; the next start tries again")
            return
    store.delete(OLD_KEY)
    logger.info("[STT] the saved speech key belongs to %s alone now", words_for_log(service))


def with_own_names(rows: list[tuple[str, Any, str]]) -> list[tuple[str, Any, str]]:
    """kazma.yaml's settings, its ``voice.stt_api_key`` under the name of the
    service the file names beside it."""
    said = {key: value for key, value, _category in rows}
    if OLD_KEY not in said:
        return rows
    own = _rows(_text(said.get(_PROVIDER)) or "openai", _text(said[OLD_KEY]), _text(said.get(_ADDRESS)))
    return [row for row in rows if row[0] != OLD_KEY] + own
