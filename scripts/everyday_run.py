"""One person and one private Kazma, for ``scripts/everyday_test.py``.

Kazma is real (``kazma serve``, its own Telegram part). The person, Telegram and
the install are the test's: a folder made for the run and deleted after it.

* Never on the live port, in the live install or in a folder with a guard
  (:func:`refusal`).
* Windows refuses Kazma and all it starts every write outside that folder
  (its Low integrity level), and a probe that has to fail shows it before Kazma
  starts (:func:`fence`). Without that fence only the scripted model runs.
* Kazma holds a placeholder for the provider's key, which is in this process
  only (``SpendProxy.carry_key``); the folder is searched for it before it goes.
* The person says yes to :data:`HARMLESS` steps and no to any other
  (:func:`answer_card`); each request has its limits (:class:`RequestShare`).
"""

from __future__ import annotations

import contextlib
import getpass
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import yaml
from bench_spend_proxy import SpendProxy, SpendShare, fence_refusals
from child_tree import ChildTree
from everyday_telegram import ORIGIN, TOKEN, Telegram
from memory_real_use import server_env
from upgrade_drill import Server, free_port

REPO = Path(__file__).resolve().parents[1]
LIVE_PORT = 9090
LIVE = ("C:/Users/bAlfaris/kazma", "C:/Users/balfa/kazma")
MOST_CARDS, MOST_CALLS, MOST_USD = 6, 40, 0.15  # for one request
#: The steps the person says yes to. No shell command, no code, no
#: installation, no other folder, no computer control, no mail, no post.
HARMLESS = frozenset({
    "file_write", "file_append", "file_apply_patch", "file_apply_patch_set", "send_file", "schedule_task",
    "generate_pdf", "generate_docx", "generate_xlsx", "generate_pptx", "generate_markdown_doc"})
_LOW = REPO / "kazma-core" / "kazma_core" / "security" / "low_integrity_launch.py"
_PROBE = """
import pathlib, sys
for folder in sys.argv[1:]:
    file = pathlib.Path(folder) / "everyday-probe.tmp"
    try: file.write_text("x"); file.unlink(); print("written")
    except OSError: print("refused")
"""
_SEED = """
import json, sys
from kazma_core.config_store import get_config_store
from kazma_core.model_registry import initialize_model_registry
store, given = get_config_store(), json.loads(sys.argv[1])
store.batch_set([("connectors.telegram.allowed_users", given["people"], "connectors"),
                 ("notifications.lifecycle.enabled", False, "notifications")])
saved = initialize_model_registry(store).upsert_provider(given["provider"])
store.close()
sys.exit(str(saved["error"]) if "error" in saved else 0)
"""


def refusal(port: int, *folders: Path) -> str:
    """Why the run must not start here, or ""."""
    if port == LIVE_PORT:
        return f"port {LIVE_PORT} is the live Kazma's"
    live = {os.path.normcase(form) for name in LIVE for form in (Path(name), Path(name).resolve())}
    for folder in folders:
        for place in (folder.resolve(), *folder.resolve().parents):
            if os.path.normcase(place) in live:
                return f"{folder} is in the live install"
            if (place / ".kazma" / "guard.state.json").exists():
                return f"{folder} is in an install with a guard ({place})"
    return ""


def fence(folder: Path, outside: list[Path]) -> tuple[str, ...]:
    """The words that start a program which can write in *folder* only, after
    one started so could write there and in none of *outside*."""
    for step in (["/grant", f"{getpass.getuser()}:(OI)(CI)F"], ["/setintegritylevel", "(OI)(CI)low"]):
        subprocess.run(["icacls", str(folder), *step, "/T", "/Q"], check=True, capture_output=True, stdin=subprocess.DEVNULL)
    before = (getattr(sys, "_base_executable", sys.executable), "-I", "-S", str(_LOW), "--")
    said = subprocess.run([*before, sys.executable, "-I", "-c", _PROBE, str(folder), *map(str, outside)], text=True,
                          capture_output=True, stdin=subprocess.DEVNULL, timeout=60).stdout.split()
    if said != ["written"] + ["refused"] * len(outside):
        raise SystemExit(f"Windows' write fence does not hold here ({said}): nothing was started")
    return before


class RequestShare(SpendShare):
    """The run's cap with one request's own limits on top: past one of them
    (:attr:`why`) no call of that request goes out, and the run goes on."""

    def __init__(self, cap: Any) -> None:
        super().__init__(cap)
        self.begin()

    def begin(self, most_usd: float = MOST_USD) -> None:
        """A new request: nothing asked, nothing spent."""
        self.most_usd, self.before, self.held, self.open, self.calls, self.why = most_usd, self.usd, 0.0, 0, 0, ""
        self.steps: list[dict[str, str]] = []

    def note(self, body: dict[str, Any]) -> None:
        """Keep the tools used so far, as Kazma tells them to the model."""
        said = body.get("messages") or []
        said = said[max((n for n, m in enumerate(said) if m["role"] == "user"), default=0):]
        results = {m.get("tool_call_id"): str(m.get("content"))[:500] for m in said if m["role"] == "tool"}
        if body.get("tools"):
            self.steps = [{"tool": c["function"]["name"], "input": c["function"]["arguments"][:500],
                           "result": results.get(c["id"], "")} for m in said for c in m.get("tool_calls") or []]

    @property
    def refused(self) -> int:
        """A request's own limit is not the run's refusal, which would end the run."""
        return 0

    @refused.setter
    def refused(self, value: int) -> None:
        if self.why == "run":
            self.cap.refused += value

    def reserve(self, amount: float) -> bool:
        with self._lock:
            if not self.why and self.calls >= MOST_CALLS:
                self.why = "calls"
            elif not self.why and self.usd - self.before + self.held + amount > self.most_usd:
                self.why = "money"
            elif not self.why and not self.cap.reserve(amount):
                self.why = "run"
            if self.why:
                return False
            self.calls, self.open, self.held = self.calls + 1, self.open + 1, self.held + amount
            return True

    def settle_request(self, amount: float, model: str, usage: dict[str, Any] | None, *, billed_unknown: bool) -> None:
        super().settle_request(amount, model, usage, billed_unknown=billed_unknown)
        with self._lock:
            self.open, self.held = max(0, self.open - 1), max(0.0, self.held - amount)


def _button(message: dict[str, Any], sign: str) -> str:
    return next((b["callback_data"] for b in message["buttons"] if b["text"].startswith(sign)), "")


def answer_card(message: dict[str, Any], folder: Path, later: bool = False) -> tuple[list[str], bool]:
    """The tools a card asks about, and whether the person says yes: only
    when each is :data:`HARMLESS`, no path leaves *folder* and, without *later*, nothing is to run later."""
    text, home = message["text"], os.path.normcase(folder)
    one = [m[1] for line in text.splitlines()[:3] if (m := re.fullmatch(r"(?:Tool|الأداة): (\S+)", line))]
    tools = one[:1] or re.findall(r"^\d+\. (\S+): ", text, re.M)
    paths = [p.replace("\\\\", "\\") for p in re.findall(r'(?m)(?:\b[A-Za-z]:[\\/]|(?:(?<=")|(?<=^\d\. ))(?:/|\\\\|~))[^"\n]*', text)]
    inside = not re.search(r"\.\.[\\/]", text) and all(os.path.normcase(os.path.normpath(p)).startswith(home + os.sep) for p in paths)
    return tools, bool(tools) and set(tools) <= HARMLESS and inside and (later or '"kind": "task"' not in text)


class Person:
    """Who asks, answers the cards and waits, in the chats of *tg*."""

    def __init__(self, tg: Telegram, share: RequestShare, folder: Path) -> None:
        self.tg, self.share, self.folder = tg, share, folder

    def refused(self) -> dict[str, Any]:
        """What Kazma tried and the run does not have: other addresses, unknown Telegram calls."""
        return {"addresses": fence_refusals(self.folder / "refused"), "telegram": self.tg.unknown}

    def _card(self, chat: int, answered: set[int]) -> int:
        """The oldest card in *chat* that waits for an answer, or 0."""
        return next((n for n, m in sorted(self.tg.messages.items())
                     if m["chat"] == chat and n not in answered and _button(m, "❌")), 0)

    def _finished(self, chat: int, last: int) -> bool:
        """Kazma answered message *last*, and has been quiet since."""
        events = [e for e in self.tg.events if e["chat"] == chat]
        quiet = time.time() - max([e["at"] for e in events], default=time.time())
        marked = any(e["kind"] == "reaction" and e["message_id"] == last and e["text"] in "✅🎯❌" for e in events)
        return self.share.open == 0 and quiet > (1.0 if marked else 15.0)

    def events(self, chat: int, started: float) -> list[dict[str, Any]]:
        return [{**e, "at": round(e["at"] - started, 1)} for e in self.tg.events if e["chat"] == chat and e["kind"] != "typing"]

    def ask(self, chat: int, text: str, file: tuple[str, str, bytes] | None = None, *, seconds: float,
            most_usd: float = MOST_USD, later: bool = False, reply: Callable[[dict[str, Any]], str] = lambda trace: "") -> dict[str, Any]:
        """One request to its end, or to the first limit it passes: its trace.
        *reply*: what the person writes, once, to what came so far ("": nothing)."""
        self.share.begin(most_usd)
        started, cards, answered, ended = time.time(), [], set(), ""
        last = self.tg.say(chat, text, file)
        while not ended:
            card = self.tg.wait(lambda: self._card(chat, answered), 0.3)
            if card and len(cards) < MOST_CARDS:
                message = self.tg.messages[card]
                tools, fine = answer_card(message, self.folder, later)
                yes = _button(message, "✅")
                cards.append({"at": round(time.time() - started, 1), "tools": tools, "text": message["text"],
                              "answer": "yes" if fine and yes else "no", "can be approved": bool(yes)})
                self.tg.press(card, yes if fine and yes else _button(message, "❌"))
                answered.add(card)
                last = card
            elif card or self.share.why or time.time() - started > seconds:
                ended = "cards" if card else self.share.why or "time"
            elif self._finished(chat, last):
                answer, reply = reply({"cards": cards, "steps": self.share.steps, "events": self.events(chat, started)}), lambda trace: ""
                last, ended = (self.tg.say(chat, answer), "") if answer else (last, "done")
        took, self.share.why = time.time() - started, self.share.why or ended.replace("done", "")
        deadline = time.time() + 20  # nothing more of this request is sent; the next one waits for its end
        while ended != "done" and not self._finished(chat, last) and time.time() < deadline:
            time.sleep(0.3)
        return {"asked": text, "ended": ended, "seconds": round(took, 1), "calls": self.share.calls, "usd": self.share.usd - self.share.before,
                "cards": cards, "steps": self.share.steps, "started": started, "events": self.events(chat, started)}


def _gone(folder: Path, key: str) -> list[str]:
    """Delete *folder*; what is left behind: the key in a file of the run, or the folder."""
    files = [*folder.rglob("*"), folder.parent / "kazma.log"]
    left = [f"the key is in {p}" for p in files if p.is_file() and key.encode() in p.read_bytes()]
    for _ in range(20):
        shutil.rmtree(folder, ignore_errors=True)
        if not folder.exists():
            return left
        time.sleep(0.5)
    return [*left, f"{folder} is still there"]


@contextlib.contextmanager
def private_kazma(folder: Path, *, cap: Any, model: str, base_url: str, key: str, people: set[int],
                  scripted: Callable[[httpx.Request], httpx.Response] | None = None) -> Iterator[Person]:
    """A :class:`Person` with a private Kazma in *folder* (made here); after
    it no process, no folder and no copy of the key is left, or it ends with what is.
    *scripted* answers in the provider's place: nothing is asked, or paid."""
    folder, port, launch, left, played = folder.resolve(), free_port(), (), [], httpx.MockTransport(scripted) if scripted else None
    if why := refusal(port, folder, REPO) or ("" if scripted or os.name == "nt" else "no write fence on this system"):
        raise SystemExit(f"refused: {why}")
    home, data, tmp, refused = (folder / name for name in ("home", "kazma-data", "tmp", "refused"))
    for made in (folder, home, data, tmp, refused):  # a folder that exists is not this run's
        made.mkdir(parents=True)
    try:
        config = yaml.safe_load((REPO / "kazma.yaml").read_text(encoding="utf-8"))
        config["mcp"] = {"servers": []}  # they are other programs, from the network
        (folder / "kazma.yaml").write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8", newline="\n")
        with Telegram(people) as tg, SpendProxy([base_url], share := RequestShare(cap), provider=played) as proxy:
            proxy.carry_key(key)
            proxy.client.event_hooks["request"].append(lambda sent: share.note(json.loads(sent.content)))
            env = proxy.child_env(server_env(home, data, port), {ORIGIN: tg.address})
            env.update(dict.fromkeys(("TEMP", "TMP", "TMPDIR", *(["HF_HOME"] if scripted else [])), str(tmp)))
            env.update({"KAZMA_WORKSPACE": str(folder), "KAZMA_SKILLS_HOME": str(home), "TELEGRAM_BOT_TOKEN": TOKEN,
                        "LOCALAPPDATA": str(home / "AppData" / "Local"), "REAL_USE_SPEND_REFUSALS": str(refused),
                        "PLAYWRIGHT_BROWSERS_PATH": str(tmp), "DOCKER_HOST": "tcp://127.0.0.1:9",  # neither: the fences do not hold them
                        "KAZMA_PROVIDER": "everyday", "KAZMA_MODEL": model, "KAZMA_OPS_ALERTS": "0"})
            env = {name: value for name, value in env.items() if key not in value}
            given = {"people": ",".join(map(str, sorted(people))), "provider": {
                "name": "everyday", "base_url": base_url, "api_key": "placeholder", "models": [model], "enabled": True}}
            subprocess.run([sys.executable, "-P", "-c", _SEED, json.dumps(given)], env=env, cwd=folder, check=True,
                           stdin=subprocess.DEVNULL, capture_output=True)
            if os.name == "nt":
                launch = fence(folder, [folder.parent, REPO, Path.home(), Path(tempfile.gettempdir())])
            server = Server(Path(sys.executable), env, folder, folder.parent / "kazma.log", port, suspended=True, before=launch)
            tree = ChildTree(server.proc, suspended=True)
            try:
                server.wait_live()
                yield Person(tg, share, folder)
            finally:
                left = [f"process {pid} still runs" for pid in tree.kill()]
                tree.close()
                server.stop()
    finally:
        left += _gone(folder, key)
        if left:
            raise SystemExit("left behind: " + "; ".join(left))
