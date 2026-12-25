"""The mail Kazma writes, whose Arabic subject and names leave whole.

Python before 3.13 folds a long header between two encoded words and drops the space there, so the reader saw two words
as one. Only the writing out differs here: a header read from the mail is Python's own, so who gets it cannot change."""

from __future__ import annotations

from email.header import Header
from email.message import EmailMessage
from email.policy import EmailPolicy
from email.utils import quote
from typing import Any

__all__ = ["new_mail"]


class _WholeWords(EmailPolicy):
    """Writes a header that is not plain ASCII with ``email.header``, which keeps every space."""

    def _whole(self, name: str, value: Any) -> str:
        """*name*'s lines, or "" for a header Python writes right itself."""
        people = getattr(value, "addresses", None)
        if self.utf8 or str(value).isascii() or any(not one.addr_spec.isascii() for one in people or ()):
            return ""

        def told(text: str) -> str:
            return f'"{quote(text)}"' if text.isascii() else Header(text, "utf-8", header_name=name).encode()

        text = told(str(value)) if people is None else ",\n ".join(
            f"{told(one.display_name)}\n <{one.addr_spec}>" if one.display_name else one.addr_spec for one in people)
        return f"{name}: {text}\n".replace("\n", self.linesep)

    def fold(self, name: str, value: Any) -> str:
        return self._whole(name, value) or super().fold(name, value)

    def fold_binary(self, name: str, value: Any) -> bytes:
        return self._whole(name, value).encode("ascii") or super().fold_binary(name, value)


def new_mail() -> EmailMessage:
    """An empty mail to fill and send."""
    return EmailMessage(policy=_WholeWords())
