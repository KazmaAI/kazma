"""A model that says what it is told to: the provider of a run that costs nothing.

It answers in the provider's place (``bench_spend_proxy.SpendProxy``'s *provider*): no connection is opened.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any

import httpx


class ScriptedModel:
    """Each answer is the next of :attr:`steps`: a text, a tool's name and
    arguments ("{file}": the file the tool before it saved), or seconds to
    wait. Whoever does not hold *key* is refused, in words that quote theirs."""

    def __init__(self, key: str, *steps: Any) -> None:
        self.key, self.steps = key, steps

    def _message(self, body: dict[str, Any]) -> dict[str, Any]:
        asked = max(n for n, m in enumerate(body["messages"]) if m["role"] == "user")
        results = [str(m["content"]) for m in body["messages"][asked:] if m["role"] == "tool"]
        step = self.steps[min(len(results), len(self.steps) - 1)] if body.get("tools") else "{}"
        if isinstance(step, float):
            time.sleep(step)
            step = "Done."
        if isinstance(step, str):
            return {"role": "assistant", "content": step}
        made = re.search(r"Saved to: (.+)", results[-1]) if results else None
        given = json.dumps({k: made[1].strip() if made and v == "{file}" else v for k, v in step[1].items()})
        call = {"index": 0, "id": f"call-{len(results)}", "type": "function", "function": {"name": step[0], "arguments": given}}
        return {"role": "assistant", "content": "", "tool_calls": [call]}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        status, kind, text = 200, "application/json", '{"data": []}'
        if request.headers["Authorization"] != f"Bearer {self.key}":
            status, text = 401, f"wrong key: {request.headers['Authorization']}"
        elif request.method == "POST":
            body = json.loads(request.content)
            message, stream = self._message(body), bool(body.get("stream"))
            choice = {"index": 0, "delta" if stream else "message": message, "finish_reason": "tool_calls" if "tool_calls" in message else "stop"}
            text = json.dumps({"id": "x", "object": "chat.completion" + ".chunk" * stream, "model": body["model"], "choices": [choice],
                               "usage": {"prompt_tokens": 9000, "completion_tokens": 90, "total_tokens": 9090}})
            if stream:
                kind, text = "text/event-stream", f"data: {text}\n\ndata: [DONE]\n\n"
        return httpx.Response(status, headers={"Content-Type": kind}, stream=httpx.ByteStream(text.encode()))
