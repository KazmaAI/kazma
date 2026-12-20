"""A complete editable X reply snapshot, with optional fields left untouched."""
from __future__ import annotations


def form(revision=0, **changes):
    from kazma_ui.x_reply_api import ReplyConfigBody

    values = ReplyConfigBody().model_dump(exclude_none=True)
    return dict(values, expected_revision=revision, max_posts_per_day=8, max_posts_per_month=80) | changes


def full_body(**changes):
    from kazma_ui.x_reply_api import ReplyConfigBody

    return ReplyConfigBody(**form(**changes))
