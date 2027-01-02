"""Retry configuration + friendly error mapping.

The live retry loops are owned by the callers (the supervisor's
``_call_llm_with_retry`` and the tool registry's backoff) — they read
``load_retry_config()`` for their budgets. There are deliberately NO
tenacity decorators here anymore: ``retry_llm_call`` / ``retry_tool_call``
were exported but never applied anywhere, and a future caller wrapping a
call the supervisor already retries would double-retry with the wrong
classification (removed in audit follow-up).
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

__all__ = ["MAX_ATTEMPTS", "MAX_WAIT", "MIN_WAIT", "RETRYABLE_EXCEPTIONS", "failure_words", "friendly_llm_error", "friendly_tool_error", "load_retry_config", "retry_hint"]

logger = logging.getLogger(__name__)

# ── Configuration defaults ───────────────────────────────────────────

MAX_ATTEMPTS = 3
MIN_WAIT = 2  # seconds
MAX_WAIT = 10  # seconds

RETRYABLE_EXCEPTIONS = (
    ConnectionError,
    TimeoutError,
    asyncio.TimeoutError,
)

# Extended set for httpx (imported lazily to avoid hard dep)
_HTTPX_RETRYABLE: tuple[type[Exception], ...] = ()


def _get_retryable() -> tuple[type[Exception], ...]:
    """Get retryable exceptions including httpx if available."""
    global _HTTPX_RETRYABLE
    if not _HTTPX_RETRYABLE:
        try:
            import httpx

            _HTTPX_RETRYABLE = (
                httpx.TimeoutException,
                httpx.ConnectError,
                httpx.RemoteProtocolError,
            )
        except ImportError:
            _HTTPX_RETRYABLE = ()
    return RETRYABLE_EXCEPTIONS + _HTTPX_RETRYABLE


# ── Config override from kazma.yaml ─────────────────────────────────


def load_retry_config() -> dict[str, Any]:
    """Load retry configuration from kazma.yaml if available."""
    try:
        from kazma_core.config_store import get_config_store

        store = get_config_store()
        return {
            "max_attempts": store.get("retry.max_attempts", MAX_ATTEMPTS),
            "min_wait": store.get("retry.min_wait", MIN_WAIT),
            "max_wait": store.get("retry.max_wait", MAX_WAIT),
        }
    except Exception as _e:
        logger.debug("retry config load failed, using defaults: %s", _e)
        return {
            "max_attempts": MAX_ATTEMPTS,
            "min_wait": MIN_WAIT,
            "max_wait": MAX_WAIT,
        }


# ── Friendly error mapping ───────────────────────────────────────────

# Auth-status detection from exception TEXT must be pattern-anchored: a
# bare ``"401" in message`` matched request ids, byte counts, and model
# names that happen to contain the digits, misreporting unrelated failures
# as invalid-API-key.
_STATUS_TEXT_RE = re.compile(r"(?:HTTP|status[ _-]?code|Error)\D{0,4}([45][0-9]{2})\b", re.IGNORECASE)


def _causes(exc: Exception):
    current: BaseException | None = exc
    visited: set[int] = set()

    while current is not None and id(current) not in visited:
        visited.add(id(current))
        yield current
        current = current.__cause__ or current.__context__


def _extract_http_status_code(exc: Exception) -> int | None:
    """Extract HTTP status code from an exception or its cause chain."""
    for current in _causes(exc):
        response = getattr(current, "response", None)
        status_code = getattr(response, "status_code", getattr(current, "status_code", None))
        if isinstance(status_code, int):
            return status_code

        match = _STATUS_TEXT_RE.search(str(current))
        if match:
            return int(match.group(1))

    return None


def _prompt(text: str) -> str:
    # A Latin filename can outweigh every word of an Arabic request.
    return " ".join(w for w in text.split() if not re.fullmatch(r"\S+\.[a-zA-Z0-9]{1,10}\W*", w)) or text


def failure_words(user_text: str | None, en: str, ar: str) -> str:
    if user_text is None:
        try:
            from kazma_ui.i18n import current_language
        except ImportError:
            return en
        return ar if current_language() == "ar" else en
    from kazma_core.language_lock import in_their_language
    return in_their_language(_prompt(user_text), en, ar)


def retry_hint(user_text: str | None) -> str:
    return " " + failure_words(user_text, "Send your message again in a moment.", "أعد إرسال رسالتك بعد قليل.")


def _reason(exc: Exception, user_text: str | None) -> str:
    from kazma_core.llm_provider import provider_text

    # Keep the client's masked detail, dropping its diagnostic prefix and endpoint.
    detail = provider_text(exc, spaces=True, limit=None)
    if detail.startswith(("LLM call failed", "LLM stream failed")) and ": " in detail:
        detail = detail.partition(": ")[2]
    if not detail:
        return ""
    return " " + failure_words(user_text, "The provider says: ", "نصّ المزوّد: ") + detail[:240]


def friendly_llm_error(
    exc: Exception, *, model: str = "", base_url: str = "", user_text: str | None = None
) -> str:
    """Name the failure and give the next step before the turn checks its receipts."""
    from kazma_core.errors import redact_secrets

    def say(en: str, ar: str) -> str:
        return "⚠️ " + failure_words(user_text, en, ar)

    def temporary(en: str, ar: str) -> str:
        return say(en, ar) + retry_hint(user_text)

    kind = getattr(exc, "kind", "")
    if kind == "content_refused":
        from kazma_core.agent.content_refusal import refusal_failed_text
        model = redact_secrets(model.strip()) if re.fullmatch(r"[A-Za-z][\w-]*(?:\.\d[\w-]*)*", model.strip()) else ""
        return refusal_failed_text(_prompt(user_text or ""), model, backup_tried=bool(getattr(exc, "backup_tried", False)))

    if kind == "unusable_answer":
        # Preserve the structured, masked error description, never a raw body sample.
        sent = getattr(exc, "answer", "")
        descriptions = (
            ("an HTML page", "صفحة HTML"), ("text that is not JSON", "نصًا بغير صيغة JSON"),
            ("an empty body", "ردًا فارغًا"), ("an error instead of an answer", "رسالة خطأ"),
            ("JSON that is not an answer", "بيانات JSON بلا إجابة"),
            ("an answer with no choices", "ردًا بلا خيارات"), ("a stream with no choices", "بثًا بلا خيارات"),
        )
        en, ar = next((pair for pair in descriptions if sent.startswith(pair[0])), ("unusable data", "بيانات غير صالحة"))
        if sent.startswith("an error instead of an answer: "):
            en, ar = (label + ": " + redact_secrets(sent.partition(": ")[2])[:200] for label in (en, ar))
        return say(f"The provider replied with {en}, not with a model answer. Check the provider or switch models.",
                   f"أرسل المزوّد {ar} بدلًا من إجابة النموذج. تحقّق من المزوّد أو اختر نموذجًا آخر.")

    reasons = {
        "model_not_allowed": ("This model is not one you may use. Choose another model or ask the admin.",
                              "لا يُسمح لك باستخدام هذا النموذج. اختر نموذجًا آخر أو اسأل المسؤول."),
        "daily_limit": ("You reached your daily limit. Use a model with your own key or wait until midnight.",
                        "بلغت حدّك اليومي. اختر نموذجًا له مفتاح خاص بك أو انتظر حتى منتصف الليل."),
        "own_key_unreadable": ("Kazma could not check your key and sent nothing. Check your account settings.",
                               "تعذّر على كاظمه التحقّق من مفتاحك فلم ترسل الطلب. راجع إعدادات حسابك."),
        "owner_environment": ("Only the owner's space can use this sign-in. Choose another provider.",
                              "تسجيل الدخول هذا خاص بمساحة المالك. اختر مزوّدًا آخر."),
        "context_overflow": ("The request exceeds the model's context window. Choose a model with a larger window.",
                             "يتجاوز الطلب سعة سياق النموذج. اختر نموذجًا بسعة أكبر."),
    }
    if kind in reasons:
        return say(*reasons[kind])
    status = _extract_http_status_code(exc)
    variable = getattr(exc, "missing_key_env", "")
    if variable and not re.fullmatch(r"[A-Z0-9_]+_KEY", variable):
        kind, variable = "auth", ""
    if variable or kind == "auth" or status in (401, 403):
        from urllib.parse import urlsplit

        try:
            from kazma_ui.i18n import t
        except ImportError:
            if variable:
                return say(f"This model's provider has no API key. Add it in Settings > Providers & Connectors, or set {variable}.",
                           f"مفتاح المزوّد مفقود. أضفه في الإعدادات أو اضبط المتغيّر {variable}.")
            return say("The provider rejected the API key. Check it in Settings.", "رفض المزوّد المفتاح. راجعه في الإعدادات.")

        if variable:
            host = getattr(exc, "missing_key_host", "") if variable == "CUSTOM_API_KEY" else ""
            words = f"settings.provider_check.missing_{'server_' if host else ''}key"
            en, ar = (t(words, lang, variable=variable, host=host) for lang in ("en", "ar"))
            if getattr(exc, "openai_key_unused", False):
                en, ar = (f"{said} {t('settings.provider_check.openai_key_scope', lang)}"
                          for said, lang in ((en, "en"), (ar, "ar")))
        else:
            try:
                host = urlsplit(base_url.strip()).hostname
            except ValueError:
                host = None

            where = redact_secrets(" / ".join(p for p in (model.strip(), host) if p))
            en = t("settings.provider_check.rejected_key", "en", target=f" by {where}" if where else "")
            ar = t("settings.provider_check.rejected_key", "ar", target=f" ({where})" if where else "")
        return say(en, ar)

    if status == 402 or "has no credit left" in str(exc):
        return say("The provider account has no credit left. Top it up or switch providers.",
                   "نفد رصيد حساب المزوّد. اشحن الرصيد أو اختر مزوّدًا آخر.")
    if kind == "stream_truncated":
        return temporary("The connection closed and the model's answer was cut off.", "انقطع الاتصال قبل اكتمال إجابة النموذج.")
    if kind == "rate_limit_exhausted" or status == 429:
        attempts = int(getattr(exc, "attempts", 0) or 0)
        waited = float(getattr(exc, "waited_s", 0.0) or 0.0)
        en = f" It refused {attempts} requests in a row, over {waited:.0f} seconds of waiting." if attempts > 1 else ""
        ar = f" عدد الطلبات المرفوضة تباعًا {attempts}، ومدة الانتظار بالثواني {waited:.0f}." if attempts > 1 else ""
        return temporary(f"The provider is limiting requests (HTTP 429).{en}", f"يحدّ المزوّد من عدد الطلبات (HTTP 429).{ar}")
    if status in range(500, 600):
        return temporary(f"The provider reported a server error (HTTP {status}).", f"حدث خطأ في خادم المزوّد (HTTP {status}).")
    if status in range(400, 500) and status != 408:
        return say(f"The provider rejected the request (HTTP {status}).", f"رفض المزوّد الطلب (HTTP {status}).") + _reason(exc, user_text)
    import httpx
    for cause in _causes(exc):
        if isinstance(cause, (TimeoutError, httpx.TimeoutException)) or status == 408:
            return temporary("The request timed out waiting for the model.", "انتهت المهلة أثناء انتظار ردّ النموذج.")
        if (isinstance(cause, ConnectionRefusedError) or "connection refused" in str(cause).lower()
                or isinstance(cause, (ConnectionError, httpx.ConnectError)) and str(cause).lower() == "refused"):
            return temporary("The provider refused the connection.", "رفض المزوّد الاتصال.")
        if isinstance(cause, (httpx.RemoteProtocolError, httpx.ReadError, ConnectionResetError)):
            return temporary("The connection dropped during the reply.", "انقطع الاتصال أثناء الردّ.")
        if isinstance(cause, (ConnectionError, httpx.ConnectError)):
            return temporary("Could not connect to the model.", "تعذّر الاتصال بالنموذج.")
    return say("The model request failed.", "فشل طلب النموذج.") + _reason(exc, user_text)


def friendly_tool_error(exc: Exception) -> str:
    """Map tool execution failures to user-friendly messages."""
    if isinstance(exc, ConnectionError):
        return "Error: Could not connect to the service. Check your internet connection."
    if isinstance(exc, TimeoutError):
        return "Error: The request timed out. Please try again."
    return f"Error: {exc}"
