"""Does a model's output limit hold its thinking? One call answers.

A capped run (``--stop-usd``) reserves each call's worst case. That holds only
when the model's hidden thinking counts inside its output limit. Until that is
measured, the model is refused (``longmemeval_bench.THINKING_NOT_MEASURED``).

This command asks one hard question with thinking on and a small output
limit, and reads the answer's own usage::

    python scripts/bench_thinking_limit.py --model deepseek-flash \\
        --base-url https://api.deepseek.com --key-env MY_KEY_NAME --stop-usd 0.50

* The model thought and stopped at the limit: the limit holds. Take the model
  out of ``THINKING_NOT_MEASURED``, with the printed line as the evidence.
* More tokens were billed than the limit: the model stays refused.
* It didn't think, or finished early: nothing is measured.

The limit is in doubt, so the call reserves the most any model here may
answer (:data:`MOST_OUTPUT`): ``--stop-usd`` must allow that, though a limit
that holds costs far below one cent. The key is never shown or written.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import httpx  # noqa: E402
import longmemeval_bench as lme  # noqa: E402

#: More output tokens than any model here can answer with.
MOST_OUTPUT = 400_000
LIMIT = 200
QUESTION = ("Think step by step, and check each step twice: how many ways are there to put 8 queens on a chess board "
            "so that none attacks another, and why? Prove your number without a computer.")


class _Measuring(lme.SpendCap):
    """A cap for the one call whose output limit is what is measured."""

    def request_worst(self, model: str, chars: int, max_tokens: int) -> float | None:
        return self.worst(model, chars, MOST_OUTPUT) if self.price(model) is not None else None


def verdict(usage: dict[str, Any], finish: str, limit: int = LIMIT) -> tuple[bool | None, str]:
    """Whether the limit held the thinking (None: nothing measured), and why."""
    from kazma_core.token_usage import token_counts

    billed = token_counts(usage).completion
    thought = int((usage.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0)
    if billed > limit:
        return False, f"{billed} output tokens were billed over a limit of {limit}"
    if not thought:
        return None, "the model did not say that it thought"
    if finish != "length":
        return None, f"the answer ended before its limit ({finish or 'no reason given'})"
    return True, f"{billed} output tokens were billed, {thought} of them thinking, under a limit of {limit}"


def main(argv: list[str] | None = None, transport: httpx.BaseTransport | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--model", required=True)
    p.add_argument("--base-url", required=True)
    p.add_argument("--key-env", required=True, help="the NAME of the variable that holds the key")
    p.add_argument("--stop-usd", type=float, required=True)
    args = p.parse_args(argv)
    key = os.environ.get(args.key_env, "")
    if not key:
        print(f"the variable {args.key_env} is empty", file=sys.stderr)
        return 2
    cap = _Measuring(args.stop_usd)
    client = httpx.Client(transport=lme.bench_spend.SpendTransport(transport or httpx.HTTPTransport(), cap),
                          timeout=httpx.Timeout(300.0, connect=10.0), trust_env=False)
    body = {"model": args.model, "max_tokens": LIMIT, "messages": [{"role": "user", "content": QUESTION}]}
    try:
        with client:
            answer = client.post(args.base_url.rstrip("/") + "/chat/completions", json=body,
                                 headers={"Authorization": f"Bearer {key}"})
        answer.raise_for_status()
        data = answer.json()
        finish = str(data["choices"][0].get("finish_reason") or "")
        held, why = verdict(data.get("usage") or {}, finish)
    except (httpx.HTTPError, ValueError, KeyError, IndexError) as exc:
        # Its kind and status only: an error's text can hold what was sent.
        status = getattr(getattr(exc, "response", None), "status_code", "")
        print(f"no answer to measure: {type(exc).__name__} {status}".rstrip(), file=sys.stderr)
        return 2
    word = {True: "HOLDS", False: "DOES NOT HOLD", None: "NOT MEASURED"}[held]
    print(f"{args.model}: the output limit {word} its thinking: {why} (${cap.usd:.6f})")
    return {True: 0, False: 1, None: 2}[held]


if __name__ == "__main__":
    raise SystemExit(main())
