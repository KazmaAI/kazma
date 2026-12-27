"""Named rclone remote targets, without command-option or backend confusion."""
from __future__ import annotations

import os

from kazma_core.security.child_env import tool_child_env


_AZURE = ("AZURE_ACCOUNT_", "AZURE_STORAGE_", "AZURE_CLIENT_", "AZURE_TENANT_ID", "AZURE_USERNAME", "AZURE_PASSWORD",
          "AZURE_FORCE_CLI_CREDENTIAL")
_GOOGLE = ("GOOGLE_APPLICATION_CREDENTIALS", "GOOGLE_ACCESS_TOKEN")
#: What a remote may sign in with, by the kind of repository. The names of the model
#: providers (``AZURE_OPENAI_*``, ``GOOGLE_API_KEY``) are none of them, but Bedrock uses ``AWS_*`` too.
_SIGN_IN = {
    "s3": ("AWS_",), "b2": ("B2_",), "azure": _AZURE, "gs": _GOOGLE, "swift": ("OS_", "ST_"), "rest": ("RESTIC_REST_",),
    "rclone": ("RCLONE_", "AWS_", "B2_", "OS_", "ST_", *_AZURE, *_GOOGLE),
}
_PROXIES = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")


def remote_env(repo: str = "rclone:") -> dict[str, str]:
    """The cleaned child environment with what this remote signs in with, and the
    way out: a proxy's address may hold a password, which the cleaning takes out."""
    keep = _SIGN_IN.get(repo.partition(":")[0], ()) + _PROXIES
    return tool_child_env({k: v for k, v in os.environ.items() if k.upper().startswith(keep)})


class RemoteRefused(ValueError):
    """A remote :func:`validate_remote` refuses. Keeps its sentence in
    ``message``: a page answers it through ``errors.refusal_message``, never
    the exception's text (AGENTS.md section 26 F)."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


def validate_remote(value: str) -> str:
    """Accept a configured remote and arbitrary data path; refuse inline
    backends. Raises :class:`RemoteRefused` (a ``ValueError``)."""
    if not isinstance(value, str) or not value or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise RemoteRefused("rclone remote must be a configured name:path without control characters")
    name, separator, _path = value.partition(":")
    if (not separator or not name or name.startswith("-") or name != name.strip()
            or not all(c.isalnum() or c in "_-. " for c in name)):
        raise RemoteRefused("Use a configured rclone remote name:path; options and inline backends are refused")
    return value
