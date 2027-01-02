"""One TLS context for every httpx client, built once and off the event loop.

``httpx.AsyncClient()`` with the default ``verify=True`` builds a fresh
``ssl.SSLContext`` and loads the whole CA bundle into it -- synchronously, in
the constructor. Built inside an ``async def``, that CA load runs on the event
loop that serves every chat stream, once per client. It is normally a few
milliseconds; on a starved machine two loop-stall dumps caught it holding the
loop (the X poller, 2026-09-23), and 131 async call sites paid it per request.

:func:`shared_ssl_context` returns the same context httpx would have built
(``httpx.create_ssl_context()`` -- certifi, plus ``SSL_CERT_FILE`` /
``SSL_CERT_DIR`` when set), created once. :func:`prewarm` builds it in a
thread at boot so no event-loop caller ever pays for it. An ``SSLContext`` is
safe to share between clients and threads.

The LLM provider keeps its own context (``llm_provider._shared_ssl_context``,
the system store) -- a different trust root on purpose, untouched here.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from email.utils import parsedate_to_datetime
from http.client import IncompleteRead
from typing import Any

logger = logging.getLogger(__name__)

__all__ = ["open_download", "prewarm", "server_client", "shared_ssl_context", "trust_env"]

_CONTEXT: Any = None
_LOCK = threading.Lock()


def trust_env(url: str) -> bool:
    """For single-origin HTTPX clients that do not follow redirects."""
    from kazma_core.security.peer_integrity import use_env_proxy
    from kazma_core.url_utils import dialled

    return use_env_proxy(url if url.startswith("::") else dialled(url)[0])


def server_client(url: str, *, timeout: Any, verify: Any = None, relative: bool = False):
    import httpx

    return httpx.AsyncClient(timeout=timeout, trust_env=trust_env(url), base_url=url if relative else "",
                             verify=shared_ssl_context() if verify is None else verify, follow_redirects=False)


def shared_ssl_context() -> Any:
    """The process-wide httpx TLS context (``True`` if it cannot be built).

    ``True`` is httpx's own "verify normally" default, so a failure here
    degrades to per-client contexts -- never to disabled verification.
    """
    global _CONTEXT
    if _CONTEXT is not None:
        return _CONTEXT
    with _LOCK:
        if _CONTEXT is None:
            try:
                import httpx

                _CONTEXT = httpx.create_ssl_context()
            except (OSError, ValueError):  # ssl.SSLError is an OSError; a bad SSL_CERT_FILE too
                logger.warning("[http_tls] shared TLS context unavailable", exc_info=True)
                return True
    return _CONTEXT


def open_download(url: str, *, timeout: float) -> Any:
    """``urllib.request.urlopen`` for a download setup makes, verified
    against certifi's roots (this module's context), never the machine's
    store alone.

    Python's default context on Windows reads only the roots already in the
    machine's store, and a fresh Windows adds a root only when Windows itself
    builds a chain that needs it: on the clean drill VM (2026-11-12) every
    GitHub release download setup made failed "unable to get local issuer
    certificate" while ``Invoke-WebRequest`` to the same host worked."""
    import ssl
    import urllib.request

    context = shared_ssl_context()
    if not isinstance(context, ssl.SSLContext):
        context = ssl.create_default_context()
    return urllib.request.urlopen(url, timeout=timeout, context=context)  # noqa: S310 -- https, verified


def prewarm() -> None:
    """Build the context now (call from a worker thread at startup)."""
    shared_ssl_context()


def _retry_seconds(value: str) -> int | None:
    try:
        value = value.strip()
        if value.isascii() and value.isdecimal():
            seconds = int(value)
        else:
            date = parsedate_to_datetime(value)
            if date.tzinfo is None:
                return None
            seconds = math.ceil(date.timestamp() - time.time())
        return seconds if 0 <= seconds <= 120 else None
    except (ValueError, OverflowError, OSError):
        return None


class SetupDownload:
    """Keep a short, recognizable failure even across the model helper processes."""
    def __enter__(self):
        return self

    def check_length(self, response, received):
        headers = getattr(response, "headers", None) or {}
        size = str(headers.get("Content-Length", ""))
        if not headers.get("Content-Encoding") and size.isdecimal() and len(size) < 20 and received < int(size):
            raise IncompleteRead(b"", int(size) - received)

    def __exit__(self, exc_type, exc, tb):
        error, seen = exc, set()
        while isinstance(error, Exception) and id(error) not in seen:
            seen.add(id(error))
            response = getattr(error, "response", None)
            code = getattr(response, "status_code", getattr(error, "code", None))
            if isinstance(code, int):
                if code not in (408, 429, 500, 502, 503, 504):
                    break
                headers = getattr(response if response is not None else error, "headers", None) or {}
                delay = _retry_seconds(headers.get("Retry-After", ""))
                hint = f", retry after {delay} s" if delay is not None else ""
                message = getattr(error, "msg", None) or getattr(response, "reason_phrase", "")
                raise OSError(f"Download server busy (HTTP {code} {str(message)[:160]!r}){hint}") from exc
            if isinstance(error, (ConnectionError, TimeoutError, IncompleteRead)) or type(error).__name__ == "RemoteProtocolError":
                raise OSError(f"Download server busy or unreachable ({str(error)[:160]!r})") from exc
            if isinstance(error, OSError) and error.errno is not None:
                break
            reason = getattr(error, "reason", None)
            error = reason if isinstance(reason, Exception) else error.__cause__ or error.__context__
