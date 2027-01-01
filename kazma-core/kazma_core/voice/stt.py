"""Speech-to-Text (STT) provider abstraction and implementations.

All providers follow the same contract::

    async def transcribe(audio_bytes: bytes, language: str = "auto",
                         api_key: str | None = None) -> str | None

Providers are registered via ``register_stt_provider()`` and discovered
via ``get_stt_provider()`` / ``list_stt_providers()``.

Supported providers:
- ``openai``   — OpenAI's transcription API (cloud; :data:`OPENAI_STT_MODEL`)
- ``groq``     — Groq Whisper API (cloud, free tier)
- ``cohere``   — Cohere Transcribe (cloud)
- ``nvidia``   — NVIDIA NIM ASR (local or cloud)
- ``faster-whisper`` — faster-whisper (local GPU/CPU)
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import threading
from contextvars import ContextVar
from types import SimpleNamespace
from typing import Any, Protocol, runtime_checkable

import httpx
from kazma_core.http_tls import shared_ssl_context
from kazma_core.observability.log_words import error_for_log, words_for_log
from kazma_core.runtime.live_llm import header_key, url_is_local
from kazma_core.safety.deployment_policy import policy_read_failures
from kazma_core.voice.stt_keys import saved_key

__all__ = [
    "LOCAL_UNAVAILABLE",
    "OPENAI_STT_MODEL",
    "UNREADABLE",
    "STTProvider",
    "get_last_error",
    "get_stt_provider",
    "list_nvidia_stt_models",
    "list_stt_providers",
    "register_stt_provider",
    "sanitize_transcript",
    "stt_key_present",
    "transcribe",
    "transcribe_preferring",
]

LOCAL_UNAVAILABLE = "voice.local_unavailable"
#: The service a caller names when the chosen one could not be read. None has this name.
UNREADABLE = "unreadable"
_last_error: ContextVar[str | None] = ContextVar("kazma_stt_last_error", default=None)


def get_last_error() -> str | None:
    """Most recent STT *provider* failure for this task (None = no-speech)."""
    return _last_error.get()


def _note_error(message: str) -> None:
    _last_error.set(message)

logger = logging.getLogger(__name__)


def _provider_rows(store: Any, *, fresh: bool = False) -> Any:
    """A registry for one lookup. It gets no more than reading, so it doesn't
    stay behind as a listener to every settings write. *fresh* asks the store
    itself and raises when it can't be read; otherwise the last value counts."""
    from kazma_core.model_registry import ModelRegistry

    return ModelRegistry(store.snapshot("providers") if fresh else SimpleNamespace(get=store.get))


def _get_provider_api_key_from_db(provider_name: str, *, strict: bool = False) -> str:
    """The key speech uses: the environment's, else the provider's saved one.
    Blocking. A provider goes on without a key when the settings can't be
    read; with *strict* the failure is raised, so a status can say unknown."""
    env = {"openai": "OPENAI_API_KEY", "groq": "GROQ_API_KEY",
           "cohere": "COHERE_API_KEY", "nvidia": "NVIDIA_API_KEY"}.get(provider_name)
    if not env:
        return ""
    key = os.environ.get(env)
    if provider_name == "nvidia" and not key:
        key = os.environ.get("NGC_API_KEY")
    if key:
        return header_key(key)
    try:
        from kazma_core.config_store import get_config_store

        entry = _provider_rows(get_config_store(), fresh=strict).get_provider(provider_name)
        return header_key(entry.get("api_key") if entry else None)
    except policy_read_failures():
        if strict:
            raise
        return ""


def stt_key_present(provider: str) -> bool:
    """Check credentials only, without loading a model or contacting a server."""
    provider = provider.strip().lower()
    if provider == "faster-whisper":
        return True
    if provider == "nvidia" and (address := _nvidia_asr_base_url()) and not _is_llm_only_nvidia_url(address):
        return True  # The Speech NIM accepts requests without Authorization.
    key = saved_key(provider)
    return bool(header_key(key) if key else _get_provider_api_key_from_db(provider, strict=True))


def _get_provider_base_url_from_db(provider_name: str) -> str | None:
    """Fallback helper to fetch base URL from unified providers database."""
    try:
        from kazma_core.config_store import get_config_store

        entry = _provider_rows(get_config_store()).get_provider(provider_name)
        if entry and entry.get("base_url"):
            return str(entry["base_url"])
    except Exception:
        pass
    return None


def _get_configured_stt_model(provider_name: str) -> str | None:
    # A settings read: the async transcribers call it, and the NIM URL
    # helpers, through asyncio.to_thread (audit 2026-10-26 AUD-111).
    """Get the custom STT model configured in the database, if any."""
    try:
        from kazma_core.config_store import get_config_store
        cs = get_config_store()
        stored_provider = cs.get("voice.stt_provider")
        if stored_provider == provider_name:
            model = cs.get("voice.stt_model")
            if model and model != "default":
                return str(model)
    except Exception:
        pass
    return None




# ── Provider protocol ──────────────────────────────────────────────────


@runtime_checkable
class STTProvider(Protocol):
    """Any callable that transcribes audio bytes to text."""

    async def __call__(
        self,
        audio_bytes: bytes,
        *,
        language: str = "auto",
        api_key: str | None = None,
        audio_format: str = "ogg",
    ) -> str | None: ...


# ── Provider registry ──────────────────────────────────────────────────

_providers: dict[str, STTProvider] = {}


def register_stt_provider(name: str, provider: STTProvider) -> None:
    """Register an STT provider by name."""
    _providers[name] = provider
    logger.debug("[STT] Registered provider: %s", name)


def get_stt_provider(name: str) -> STTProvider | None:
    """Return the named provider, or None."""
    return _providers.get(name)


def list_stt_providers() -> list[str]:
    """Return sorted list of registered provider names."""
    return sorted(_providers.keys())


# ── High-level API ─────────────────────────────────────────────────────


# Whisper (and clones) invent a word on silence / button clicks / mic-open
# pops. These are the well-known no-speech strings — never treat them as
# a user utterance. Real short replies (yes/no/ok) are NOT in this set.
_NO_SPEECH_FOLD = frozenset({
    "thank you",
    "thanks",
    "thanks for watching",
    "thank you for watching",
    "thanks for watching please subscribe",
    "please subscribe",
    "subscribe",
    "bye",
    "goodbye",
    "you",
    "the",
    "uh",
    "um",
    "ah",
    "mm",
    "hmm",
    "huh",
    "you re welcome",
    "youre welcome",
    "peace",
    "transcribed by",
    "subtitles by",
    "شكرا",
    "شكرا لك",
    "شكرا لكم",
})
_FOLD_RE = re.compile(r"[^\w\u0600-\u06FF]+", re.UNICODE)


def sanitize_transcript(text: str | None) -> str | None:
    """Return *text* if it looks like real speech, else None.

    Drops empty / punctuation-only strings and Whisper's classic
    no-speech hallucinations ("Thank you.", "you", "Subscribe", …).
    Does **not** drop real one-word replies like "yes" / "no" / "ok".
    """
    if text is None:
        return None
    raw = str(text).strip()
    if not raw:
        return None
    folded = _FOLD_RE.sub(" ", raw).strip().lower()
    folded = re.sub(r"\s+", " ", folded)
    if not folded or len(folded) < 2:
        return None
    if folded in _NO_SPEECH_FOLD:
        return None
    return raw


def _is_local(provider: str, address: str | None) -> bool:
    """An unregistered choice may be a local service, too."""
    return (provider == "faster-whisper" or get_stt_provider(provider) is None
            or (provider == "nvidia" and url_is_local(address or "")))


def _cloud_allowed() -> bool:
    from kazma_core.config_store import get_config_store
    from kazma_core.settings_validation import switch_is_on

    try:
        return switch_is_on(get_config_store().get("safety.cloud_when_local_unavailable"))
    except policy_read_failures() as exc:
        logger.warning("[STT] Cloud permission unavailable (%s)", type(exc).__name__)
        return False


def _stayed_here(kind: str) -> None:
    _note_error(LOCAL_UNAVAILABLE)
    logger.warning("[STT] stayed here: the local service gave no transcript (%s)", kind)


async def transcribe(
    audio_bytes: bytes,
    *,
    provider: str = "openai",
    language: str = "auto",
    api_key: str | None = None,
    audio_format: str = "ogg",
    _nim_url: str | None = None,
) -> str | None:
    """Transcribe audio using the named provider.

    An unregistered name uses OpenAI only with cloud permission. With no
    *api_key*, the one saved for that provider is used (:mod:`stt_keys`),
    and without one the provider finds its own.

    Returns ``""`` (empty string) when the provider ran and heard no
    speech. Returns ``None`` only on a provider failure (no key, HTTP
    error); callers can inspect :func:`get_last_error`.
    """
    _last_error.set(None)
    provider = provider.strip().lower()
    p = get_stt_provider(provider)
    if provider == "nvidia":
        try:
            _nim_url = _nim_url or await asyncio.to_thread(_nvidia_asr_base_url)
        except policy_read_failures() as exc:
            _stayed_here(type(exc).__name__)
            return None
        if p is _NVIDIA and _nim_url:
            p = _nvidia_stt(_nim_url)
    local = _is_local(provider, _nim_url)
    local_only = local and not await asyncio.to_thread(_cloud_allowed)
    if p is None:
        if local_only:
            _stayed_here("settings unreadable" if provider == UNREADABLE else "unregistered service")
            return None
        logger.warning("[STT] Unknown provider '%s' — falling back to openai", provider)
        provider, api_key = "openai", None  # that provider's key, not OpenAI's
        p = get_stt_provider(provider)
    if p is None:
        _note_error("No STT providers registered")
        logger.error("[STT] No providers registered")
        return None
    if not api_key:
        try:
            api_key = await asyncio.to_thread(saved_key, provider)
        except policy_read_failures() as exc:
            logger.warning("[STT] the saved speech key could not be read (%s); %s uses its own", type(exc).__name__, provider)
    try:
        text = await p(audio_bytes, language=language, api_key=api_key, audio_format=audio_format)
    except (OSError, RuntimeError, ValueError, ImportError, httpx.HTTPError) as exc:
        if not local:
            raise
        _note_error(type(exc).__name__)
        text = None
    if text is None and local_only:
        kind = (get_last_error() or "").partition(":")[0]
        _stayed_here(kind if kind.isidentifier() and kind.endswith(("Error", "Timeout")) else "unavailable")
    return text


async def transcribe_preferring(
    audio_bytes: bytes,
    *,
    provider: str = "openai",
    language: str = "auto",
    api_key: str | None = None,
    audio_format: str = "ogg",
) -> str | None:
    """Try *provider*, then OpenAI and Groq when cloud use is allowed.

    NVIDIA without a Speech NIM URL is skipped (the LLM integrate URL is
    not ASR — that used to toast "add a key" on live voice). An empty
    successful transcript (no speech) is returned immediately so a later
    provider cannot hallucinate a word onto silence. *api_key* is the first
    provider's: each other one uses its own. When all fail,
    :func:`get_last_error` says why the first did.
    """
    primary = (provider or "openai").strip().lower() or "openai"
    chain: list[str] = []
    # With permission, transcribe itself tries OpenAI for an unknown choice.
    backup = "openai" if primary == "none" or get_stt_provider(primary) else ""
    for name in (primary, backup, "groq"):
        if name and name not in chain and name != "none":
            chain.append(name)

    last: str | None = None
    first_error: str | None = None
    for name in chain:
        options = {}
        if name == "nvidia":
            try:
                address = await asyncio.to_thread(_nvidia_asr_base_url)
                if not address:
                    logger.info(
                        "[STT] skipping nvidia — no Speech NIM URL "
                        "(set voice.stt_base_url or pick openai/groq)"
                    )
                    first_error = "NVIDIA ASR endpoint not configured"
                    continue
                options["_nim_url"] = address
            except policy_read_failures() as exc:
                _stayed_here(type(exc).__name__)
                return None
        last = await transcribe(
            audio_bytes,
            provider=name,
            language=language,
            api_key=api_key if name == primary else None,
            audio_format=audio_format,
            **options,
        )
        if get_last_error() == LOCAL_UNAVAILABLE:
            return None
        if last:
            return last
        if last == "":
            return ""
        first_error = first_error or get_last_error()
    if first_error:
        _note_error(first_error)
    return last


# ── Built-in providers ─────────────────────────────────────────────────


#: OpenAI's model for transcribing recorded speech: the first choice of its
#: speech-to-text guide, read on 2026-12-17 ($0.0045 a minute).
#: ``whisper-1`` and the ``gpt-4o-*-transcribe`` models stop on 2027-02-26.
OPENAI_STT_MODEL = "gpt-transcribe"


def _openai_stt_model() -> str:
    """The model an OpenAI transcription is sent to: the one chosen on
    Settings -> Voice, else :data:`OPENAI_STT_MODEL`. A chosen model that
    OpenAI no longer serves (Kazma's price list) is not sent: every request
    with it would fail, so the current model transcribes and the log says so.
    Reads the settings: call it off the loop."""
    chosen = _get_configured_stt_model("openai")
    if not chosen:
        return OPENAI_STT_MODEL
    from kazma_core.model_details import stopped_models

    if stopped_models({"name": "openai"}, [chosen]):
        logger.warning("[STT/openai] %s is no longer served by OpenAI; transcribing with %s "
                       "(choose it on Settings -> Voice)", chosen, OPENAI_STT_MODEL)
        return OPENAI_STT_MODEL
    return chosen


def _openai_stt_fields(model: str, language: str) -> dict[str, Any]:
    """The form fields of a transcription with *model*: ``gpt-transcribe``
    takes the expected languages as ``languages`` and refuses a request that
    also sends ``language``; the older models take ``language`` and the
    temperature Kazma always sent (0, the API's own default)."""
    if model == OPENAI_STT_MODEL or model.startswith(OPENAI_STT_MODEL + "-"):
        return {"model": model, **({} if language == "auto" else {"languages[]": [language]})}
    return {"model": model, "temperature": "0", **({} if language == "auto" else {"language": language})}


def _openai_stt() -> STTProvider:
    """OpenAI's transcription API STT provider."""

    async def _transcribe(
        audio_bytes: bytes,
        *,
        language: str = "auto",
        api_key: str | None = None,
        audio_format: str = "ogg",
    ) -> str | None:
        key = header_key(api_key) if api_key else await asyncio.to_thread(_get_provider_api_key_from_db, "openai")
        if not key:
            _note_error("OpenAI API key not configured")
            logger.error("[STT/openai] No API key")
            return None
        ext = audio_format or "ogg"
        mime = {
            "ogg": "audio/ogg",
            "mp3": "audio/mpeg",
            "wav": "audio/wav",
            "flac": "audio/flac",
            "m4a": "audio/mp4",
            "webm": "audio/webm",
        }.get(ext, f"audio/{ext}")
        try:
            async with httpx.AsyncClient(timeout=60.0, verify=shared_ssl_context()) as client:
                resp = await client.post(
                    "https://api.openai.com/v1/audio/transcriptions",
                    headers={"Authorization": f"Bearer {key}"},
                    files={"file": (f"audio.{ext}", audio_bytes, mime)},
                    data=_openai_stt_fields(await asyncio.to_thread(_openai_stt_model), language),
                )
                resp.raise_for_status()
                text = resp.json().get("text", "").strip()
                if text:
                    logger.info("[STT/openai] Transcribed: %s", words_for_log(text))
                return text
        except Exception as exc:
            _note_error(f"{type(exc).__name__}: {exc}")
            logger.error("[STT/openai] Failed: %s", error_for_log(exc))
            return None

    return _transcribe


def _groq_stt() -> STTProvider:
    """Groq Whisper API STT provider (free tier)."""

    async def _transcribe(
        audio_bytes: bytes,
        *,
        language: str = "auto",
        api_key: str | None = None,
        audio_format: str = "ogg",
    ) -> str | None:
        key = header_key(api_key) if api_key else await asyncio.to_thread(_get_provider_api_key_from_db, "groq")
        if not key:
            _note_error("Groq API key not configured")
            logger.error("[STT/groq] No API key")
            return None
        ext = audio_format or "ogg"
        mime = {
            "ogg": "audio/ogg",
            "mp3": "audio/mpeg",
            "wav": "audio/wav",
            "flac": "audio/flac",
            "m4a": "audio/mp4",
            "webm": "audio/webm",
        }.get(ext, f"audio/{ext}")
        try:
            async with httpx.AsyncClient(timeout=60.0, verify=shared_ssl_context()) as client:
                resp = await client.post(
                    "https://api.groq.com/openai/v1/audio/transcriptions",
                    headers={"Authorization": f"Bearer {key}"},
                    files={"file": (f"audio.{ext}", audio_bytes, mime)},
                    data={
                        "model": await asyncio.to_thread(_get_configured_stt_model, "groq") or "whisper-large-v3",
                        **({} if language == "auto" else {"language": language}),
                    },
                )
                resp.raise_for_status()
                text = resp.json().get("text", "").strip()
                if text:
                    logger.info("[STT/groq] Transcribed: %s", words_for_log(text))
                return text
        except Exception as exc:
            _note_error(f"{type(exc).__name__}: {exc}")
            logger.error("[STT/groq] Failed: %s", error_for_log(exc))
            return None

    return _transcribe


def _cohere_stt() -> STTProvider:
    """Cohere Transcribe STT provider.

    One model for Arabic, one for a named language, one that finds it.
    """

    async def _transcribe(
        audio_bytes: bytes,
        *,
        language: str = "auto",
        api_key: str | None = None,
        audio_format: str = "ogg",
    ) -> str | None:
        key = header_key(api_key) if api_key else await asyncio.to_thread(_get_provider_api_key_from_db, "cohere")
        if not key:
            _note_error("Cohere API key not configured")
            logger.error("[STT/cohere] No API key")
            return None
        # Cohere supports: flac, mp3, mpeg, mpga, ogg, wav
        ext = audio_format or "ogg"
        mime = {
            "ogg": "audio/ogg",
            "mp3": "audio/mpeg",
            "wav": "audio/wav",
            "flac": "audio/flac",
            "m4a": "audio/mp4",
            "webm": "audio/webm",
        }.get(ext, f"audio/{ext}")
        # Cohere refuses a request without ``language``, and only the 2.0
        # models find it themselves (its API page, read 2026-12-25).
        model = {"ar": "cohere-transcribe-arabic-07-2026",
                 "auto": "cohere-transcribe-2.0"}.get(language, "cohere-transcribe-03-2026")
        try:
            async with httpx.AsyncClient(timeout=60.0, verify=shared_ssl_context()) as client:
                resp = await client.post(
                    "https://api.cohere.com/v2/audio/transcriptions",
                    headers={"Authorization": f"Bearer {key}"},
                    files={"file": (f"audio.{ext}", audio_bytes, mime)},
                    data={"model": model, "language": language},
                )
                resp.raise_for_status()
                text = resp.json().get("text", "").strip()
                if text:
                    logger.info("[STT/cohere] Transcribed: %s", words_for_log(text))
                return text
        except Exception as exc:
            _note_error(f"{type(exc).__name__}: {exc}")
            logger.error("[STT/cohere] Failed: %s", error_for_log(exc))
            return None

    return _transcribe


def _nvidia_asr_base_url() -> str | None:
    """Resolve ASR base URL — never the LLM chat integrate URL.

    NVIDIA's ``integrate.api.nvidia.com/v1`` hosts *chat* models only.
    Whisper/Riva ASR is a separate OpenAI-compatible NIM you self-host
    (or set explicitly via ``voice.stt_base_url`` / ``NVIDIA_ASR_URL``).
    """
    from kazma_core.config_store import get_config_store

    explicit = get_config_store().get("voice.stt_base_url")
    if explicit and str(explicit).strip():
        return str(explicit).strip().rstrip("/")
    env = os.environ.get("NVIDIA_ASR_URL") or os.environ.get("NVIDIA_STT_URL")
    if env:
        return env.strip().rstrip("/")
    return None


def _is_llm_only_nvidia_url(url: str) -> bool:
    """True if URL is the chat integrate API (no /audio/transcriptions)."""
    from urllib.parse import urlparse

    try:
        host = (urlparse(url.strip()).hostname or "").lower()
    except ValueError:
        return False
    return host == "integrate.api.nvidia.com" and "/asr" not in url.lower()


def list_nvidia_stt_models() -> list[dict[str, str]]:
    """Catalog of NVIDIA ASR models (not LLM chat models).

    Dynamic: includes any model set in ConfigStore + known NIM ids.
    """
    models: list[dict[str, str]] = [
        {
            "id": "openai/whisper-large-v3",
            "label": "Whisper Large v3 (NIM)",
            "note": "Self-hosted NVIDIA Speech NIM — set voice.stt_base_url",
        },
        {
            "id": "whisper-large-v3",
            "label": "Whisper Large v3 (short id)",
            "note": "Alias used by some NIM containers",
        },
        {
            "id": "nvidia/parakeet-ctc-1.1b-en-us",
            "label": "Parakeet CTC 1.1B (EN)",
            "note": "Riva/NIM English ASR",
        },
        {
            "id": "nvidia/canary-1b",
            "label": "Canary 1B",
            "note": "Multilingual NIM ASR when deployed",
        },
    ]
    try:
        configured = _get_configured_stt_model("nvidia")
        if configured and not any(m["id"] == configured for m in models):
            models.insert(0, {
                "id": configured,
                "label": f"{configured} (configured)",
                "note": "From voice.stt_model",
            })
    except Exception:
        pass
    return models


def _nvidia_stt(address: str | None = None) -> STTProvider:
    """NVIDIA Speech NIM ASR (OpenAI-compatible /v1/audio/transcriptions).

    Requires a **Speech NIM** base URL (local or remote), e.g.
    ``http://localhost:9000/v1`` — **not** the LLM integrate.api.nvidia.com
    endpoint. Reuses the NVIDIA API key from the LLM providers registry
    when the NIM requires auth.
    """

    async def _transcribe(
        audio_bytes: bytes,
        *,
        language: str = "auto",
        api_key: str | None = None,
        audio_format: str = "ogg",
    ) -> str | None:
        key = header_key(api_key) if api_key else await asyncio.to_thread(_get_provider_api_key_from_db, "nvidia")
        ext = audio_format or "ogg"
        mime = {
            "ogg": "audio/ogg",
            "mp3": "audio/mpeg",
            "wav": "audio/wav",
            "flac": "audio/flac",
            "m4a": "audio/mp4",
            "webm": "audio/webm",
        }.get(ext, f"audio/{ext}")

        base_url = address or await asyncio.to_thread(_nvidia_asr_base_url)
        # Legacy mistake: using LLM provider base_url (integrate.api…) → 404
        if not base_url:
            llm_url = await asyncio.to_thread(_get_provider_base_url_from_db, "nvidia")
            if llm_url and not _is_llm_only_nvidia_url(llm_url):
                base_url = llm_url.rstrip("/")
            elif llm_url and _is_llm_only_nvidia_url(llm_url):
                _note_error("NVIDIA LLM URL has no ASR — set voice.stt_base_url")
                logger.error(
                    "[STT/nvidia] LLM base URL %s has no ASR. "
                    "Deploy a Speech NIM and set voice.stt_base_url "
                    "(e.g. http://localhost:9000/v1) or use STT provider "
                    "openai/groq for cloud Whisper.",
                    llm_url,
                )
                return None

        if not base_url:
            _note_error("NVIDIA ASR endpoint not configured")
            logger.error(
                "[STT/nvidia] No ASR endpoint configured. "
                "Set voice.stt_base_url to your Speech NIM root "
                "(OpenAI-compatible, e.g. http://127.0.0.1:9000/v1). "
                "Cloud integrate.api.nvidia.com does not host Whisper. "
                "For set-and-forget cloud STT use provider=groq or openai."
            )
            return None

        # Build /v1/audio/transcriptions from base
        target_url = base_url
        if target_url.endswith("/transcriptions"):
            pass
        elif target_url.endswith("/audio"):
            target_url = f"{target_url}/transcriptions"
        elif target_url.rstrip("/").endswith("/v1"):
            target_url = f"{target_url.rstrip('/')}/audio/transcriptions"
        else:
            target_url = f"{target_url.rstrip('/')}/v1/audio/transcriptions"

        model = (
            await asyncio.to_thread(_get_configured_stt_model, "nvidia")
            or "openai/whisper-large-v3"
        )
        headers: dict[str, str] = {"Accept": "application/json"}
        if key:
            headers["Authorization"] = f"Bearer {key}"

        try:
            async with httpx.AsyncClient(timeout=90.0, verify=shared_ssl_context()) as client:
                resp = await client.post(
                    target_url,
                    headers=headers,
                    files={"file": (f"audio.{ext}", audio_bytes, mime)},
                    data={
                        "model": model,
                        **({} if language == "auto" else {"language": language}),
                    },
                )
                if resp.status_code == 404:
                    _note_error("NVIDIA ASR endpoint returned 404")
                    logger.error(
                        "[STT/nvidia] 404 at %s — this is not a Speech NIM. "
                        "Model=%s. Configure voice.stt_base_url to a real ASR "
                        "NIM, or switch STT provider to groq/openai.",
                        target_url,
                        model,
                    )
                    return None
                resp.raise_for_status()
                result = resp.json()
                text = result.get("text", "")
                if not text and "transcriptions" in result:
                    transcriptions = result["transcriptions"]
                    if transcriptions:
                        text = transcriptions[0].get("text", "")
                text = (text or "").strip()
                if text:
                    logger.info("[STT/nvidia] Transcribed via %s: %s", model, words_for_log(text))
                return text
        except Exception as exc:
            _note_error(f"{type(exc).__name__}: {exc}")
            logger.error("[STT/nvidia] Failed model=%s: %s", model, error_for_log(exc))
            return None

    return _transcribe


#: Loaded faster-whisper models by size, kept for the life of the process: a
#: load reads hundreds of MB from disk (audit 2026-10-26 AUD-036 -- it ran on
#: every transcription, on the event loop).
_whisper_models: dict[str, Any] = {}
_whisper_lock = threading.Lock()


def _whisper_model(model_class: Any, model_size: str) -> Any:
    """The cached model for *model_size*, loaded once (blocking: call in a thread)."""
    with _whisper_lock:
        model = _whisper_models.get(model_size)
        if model is None:
            model = model_class(model_size, device="auto", compute_type="float16")
            _whisper_models[model_size] = model
        return model


def _faster_whisper_stt() -> STTProvider:
    """Local faster-whisper STT provider.

    Requires ``pip install faster-whisper``. Uses the CTranslate2 backend
    for GPU/CPU accelerated Whisper inference. The model load and the
    transcription block for seconds, so both run in a worker thread, and the
    model is loaded once per size (audit 2026-10-26 AUD-036: both ran inside
    the ``async def``, freezing the server for the whole load).
    """

    def _run(audio_bytes: bytes, audio_format: str, language: str) -> str:
        import tempfile
        from pathlib import Path

        # Importing the package loads CTranslate2: in this thread, as is the
        # settings read below -- never on the event loop.
        from faster_whisper import WhisperModel  # type: ignore[import-untyped]

        model_size = _get_configured_stt_model("faster-whisper") or os.environ.get("WHISPER_MODEL", "base")
        model = _whisper_model(WhisperModel, model_size)
        # Write audio to temp file (faster-whisper needs a file path)
        ext = audio_format or "ogg"
        with tempfile.NamedTemporaryFile(suffix=f".{ext}", delete=False) as tmp:
            tmp.write(audio_bytes)
            tmp_path = tmp.name
        try:
            lang = None if language == "auto" else language
            segments, info = model.transcribe(tmp_path, language=lang)
            text = " ".join(seg.text for seg in segments).strip()
            if text:
                logger.info(
                    "[STT/faster-whisper] Transcribed (%s, %.1fs): %s",
                    info.language,
                    info.duration,
                    words_for_log(text),
                )
            return text
        finally:
            Path(tmp_path).unlink(missing_ok=True)

    async def _transcribe(
        audio_bytes: bytes,
        *,
        language: str = "auto",
        api_key: str | None = None,
        audio_format: str = "ogg",
    ) -> str | None:
        try:
            return await asyncio.to_thread(_run, audio_bytes, audio_format, language)
        except ModuleNotFoundError as exc:
            if (exc.name or "").split(".")[0] != "faster_whisper":
                _note_error(f"{type(exc).__name__}: {exc}")
                logger.error("[STT/faster-whisper] Failed: %s", error_for_log(exc))
                return None
            _note_error("ModuleNotFoundError: faster-whisper is not installed")
            logger.error("[STT/faster-whisper] pip install faster-whisper required")
            return None
        except Exception as exc:
            _note_error(f"{type(exc).__name__}: {exc}")
            logger.error("[STT/faster-whisper] Failed: %s", error_for_log(exc))
            return None

    return _transcribe


# ── Auto-register built-in providers ───────────────────────────────────

register_stt_provider("openai", _openai_stt())
register_stt_provider("groq", _groq_stt())
register_stt_provider("cohere", _cohere_stt())
_NVIDIA = _nvidia_stt()
register_stt_provider("nvidia", _NVIDIA)
register_stt_provider("faster-whisper", _faster_whisper_stt())
