"""Credentials recognised by their VALUE: the one table every masker reads.

A rule that decides by a key's name cannot see a token pasted into a command
line, quoted in an error or logged inside a request: ``curl -H
"Authorization: Bearer ..."`` in a ``shell_exec`` call, a Slack ``xapp-``
token in a log line. Until 2026-11-15 the shared redactor
(``errors.redact_secrets``) knew a handful of shapes (OpenAI, Slack ``xox``,
GitHub, Google API keys, Telegram) and the configuration and approval-card
maskers knew none. :data:`TOKEN_SHAPES` is the one table; :func:`mask_tokens`
applies it. The redactor (logs, the problem report, ``read_system_logs``),
the URL-password maskers (``url_credentials.mask_urls_in_text``,
``mask_url_credentials_deep``), the Settings and ``config_read`` masker
(``config_mask.mask_deep``) and every approval card read it.
``tests/test_token_shapes_masked.py`` feeds each shape through every masker
found in the source.

Every pattern is linear on hostile text (``tests/test_regexes_stay_linear.py``):
each starts at a literal or at the start of a run (a lookbehind), so a failed
attempt never rescans a long run from every position inside it.
"""

from __future__ import annotations

import re
from collections.abc import Callable

__all__ = ["MASK", "TOKEN_SHAPES", "has_token", "mask_tokens"]

#: What a token is replaced with. Four stars: the settings store refuses to
#: write a value holding them (``is_masked_secret_placeholder``), so a form
#: that posts a masked value back never stores the stars.
MASK = "****"

_B64 = r"[A-Za-z0-9_\-]"
_HTTP = r"https?:\\?/\\?/"
# JSON may escape a slash. Shell separators and closing punctuation end the URL.
_HOOK_TAIL = r"(?:[-a-z0-9._~%/?&=+:@!*]|\\/)++"

#: Groups in _KEEP_GROUPS preserve an authorization scheme or webhook host.
TOKEN_SHAPES: tuple[tuple[str, str], ...] = (
    ("slack_hook", r"(?i:(?P<keep_slack>" + _HTTP + r"hooks\.slack(?:-gov)?\.com(?::443)?)"
                   r"\\?/(?:services|workflows|triggers|actions|commands)\\?/" + _HOOK_TAIL + ")"),
    ("discord_hook", r"(?i:(?P<keep_discord>" + _HTTP + r"(?:(?:canary|ptb|www)\.)?discord(?:app)?\.com(?::443)?)"
                     r"\\?/api\\?/(?:v\d++\\?/)?webhooks\\?/\d++\\?/" + _HOOK_TAIL + ")"),
    ("teams_hook", r"(?i:(?P<keep_teams>" + _HTTP + r"(?:[\w-]++\.webhook|outlook)\.office\.com(?::443)?)"
                   r"\\?/webhook(?:b2)?\\?/" + _HOOK_TAIL + ")"),
    ("workflow", r"(?i:(?P<keep_flow>" + _HTTP + r"[\w.-]+?\.(?:logic\.azure|api\.powerplatform)\.com(?::443)?)"
                 r"(?=\\?/|\?)" + _HOOK_TAIL + ")"),
    ("signature", r"(?i:(?P<keep_sig>(?:[?&]|\\u0026|%26)(?:amp;)*+sig(?:=|%3d))(?:[-a-z0-9._~%/?=+:@!*]|\\/)++)"),
    # An Authorization header's credential: Bearer/Basic/Token, 16+ with a
    # digit or 24+ ("basic configuration" is prose); Discord's "Bot" carries
    # its dotted token.
    ("authorization", r"(?P<keep>\b(?i:bearer|basic|token)\s++)"
                      r"(?:(?=[A-Za-z0-9._~+/=\-]*+\d)[A-Za-z0-9._~+/=\-]{16,}+|[A-Za-z0-9._~+/=\-]{24,}+)"),
    ("discord_bot", r"(?P<keep_bot>\b(?i:bot)\s++)" + _B64 + r"{20,}+\." + _B64 + r"{4,}+\." + _B64 + r"{20,}+"),
    ("discord_token", r"(?<![A-Za-z0-9_\-])[MNO]" + _B64 + r"{23,27}\." + _B64 + r"{6}\." + _B64 + r"{27,}+"),
    ("openai_stripe", r"\b(?:sk|rk)[\-_]" + _B64 + r"{8,}+"),
    ("slack", r"\bx(?:ox[abeoprs]|app)-[A-Za-z0-9\-]{8,}+"),
    ("npm", r"(?<![A-Za-z0-9])npm_[A-Za-z0-9]{36,}+(?:_[A-Za-z0-9]{36,}+)*+"),
    ("pypi", r"\bpypi-AgE" + _B64 + r"{29,}+"),
    ("github", r"\b(?:gh[pousr]_|github_pat_)[A-Za-z0-9_]{8,}+"),
    ("gitlab", r"\bglpat-[A-Za-z0-9_\-]{16,}+"),
    ("huggingface", r"\bhf_[A-Za-z0-9]{20,}+"),
    ("google_api_key", r"\bAIza[A-Za-z0-9_\-]{30,}+"),
    # Google's newer Agent Platform keys ("AQ."), measured 2026-12-01.
    ("google_agent_key", r"\bAQ\.[A-Za-z0-9_\-]{20,}+"),
    ("google_oauth", r"\bya29\.[A-Za-z0-9_\-]{16,}+"),
    ("google_refresh", r"(?<![A-Za-z0-9/])1//0[A-Za-z0-9_\-]{16,}+"),
    ("meta", r"\bEAA[A-Za-z0-9]{24,}+"),
    ("aws_access_key", r"\b(?:AKIA|ASIA|ABIA|ACCA)[A-Z0-9]{16}\b"),
    ("kazma_api_token", r"\bkazma_[0-9a-f]{32,}+"),
    ("jwt", r"(?<![A-Za-z0-9_\-])eyJ" + _B64 + r"{8,}+\.eyJ" + _B64 + r"{8,}+\." + _B64 + r"*+"),
    ("telegram_bot", r"(?<![0-9])(?:bot)?[0-9]{6,}+:[A-Za-z0-9_\-]{30,}+"),
)

_COMPILED = re.compile("|".join(f"(?P<{name}>{pattern})" for name, pattern in TOKEN_SHAPES))
_KEEP_GROUPS = ("keep", "keep_bot", "keep_slack", "keep_discord", "keep_teams", "keep_flow", "keep_sig")


def _replace(match: re.Match[str], mask: str | Callable[[str, int, int], str]) -> str:
    kept = next((kept for group in _KEEP_GROUPS if (kept := match.group(group)) is not None), "")
    return kept + (mask if isinstance(mask, str) else mask(match.string, match.start() + len(kept), match.end()))


def mask_tokens(text: str, mask: str | Callable[[str, int, int], str] = MASK) -> str:
    """*text* with every token-shaped value replaced by *mask*, or by what *mask*
    gives for it (the text, where the value starts and where it ends)."""
    if not isinstance(text, str) or not text:
        return text
    return _COMPILED.sub(lambda m: _replace(m, mask), text)


def has_token(text: str) -> bool:
    """True when *text* holds a token-shaped value."""
    return isinstance(text, str) and _COMPILED.search(text) is not None
