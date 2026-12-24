"""Writing a log line never holds up the event loop (FA-135).

The 2026-11 functional audit: the file and console handlers ran in the
caller's thread, so every log record the server wrote from the event loop
waited on the disk -- a slow write, a full console pipe, the midnight
rotation -- and every chat on that loop waited with it.

Now the root logger has one handler that hands the record to a queue; the
file and console handlers write on the log writer thread. The loop logs to a
disk that answers only once the loop has gone on; the same disk on the logger
directly is the negative control. And the real
``setup_logging``, in a fresh process, writes through the queue: the message,
its traceback and the turn id reach the file.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import queue
import subprocess
import sys
import textwrap
import threading
from pathlib import Path

from kazma_core import logging_config

REPO = Path(__file__).resolve().parents[1]


class _HeldFile(logging.Handler):
    """A file handler on a disk that takes no record until it is let go, or
    *limit* seconds have passed."""

    def __init__(self, limit: float) -> None:
        super().__init__()
        self.limit, self.lines = limit, []
        self.disk = threading.Event()
        #: For each record, whether the disk was let go while it waited.
        self.let_go: list[bool] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.let_go.append(self.disk.wait(self.limit))
        self.lines.append(self.format(record))


async def _log_then_let_go(logger: logging.Logger, held: _HeldFile, records: int) -> None:
    """The loop logs, and only then lets the disk go: a loop that waits for a
    line to be written never gets there."""
    for n in range(records):
        logger.warning("record %d from the loop", n)
        await asyncio.sleep(0)
    held.disk.set()


def _private_logger(name: str) -> logging.Logger:
    logger = logging.getLogger(name)
    logger.propagate = False
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
    logger.setLevel(logging.INFO)
    return logger


def test_a_slow_log_file_does_not_hold_up_the_loop():
    held = _HeldFile(60)
    target: queue.Queue = queue.Queue(logging_config._QUEUE_MAX)
    front = logging_config._LogQueueHandler(target)
    writer = logging_config._LogWriter(target, (held,), front)
    writer.start()
    logger = _private_logger("kazma_test.fa135.queued")
    logger.addHandler(front)
    try:
        asyncio.run(_log_then_let_go(logger, held, 3))
    finally:
        logger.removeHandler(front)
        writer.enqueue_sentinel()
        writer._thread.join(120)
    assert held.let_go == [True] * 3, "the loop waited for a line to be written"
    assert [line for line in held.lines if "record" in line] == [
        f"record {n} from the loop" for n in range(3)]


def test_the_same_file_on_the_logger_held_the_loop_up():
    """Negative control: the handler in the caller's thread, as before FA-135."""
    held = _HeldFile(0.2)
    logger = _private_logger("kazma_test.fa135.direct")
    logger.addHandler(held)
    asyncio.run(_log_then_let_go(logger, held, 1))
    assert held.let_go == [False]


def test_a_full_queue_drops_and_says_so():
    target: queue.Queue = queue.Queue(1)
    front = logging_config._LogQueueHandler(target)
    logger = _private_logger("kazma_test.fa135.full")
    logger.addHandler(front)
    for n in range(4):
        logger.warning("burst %d", n)
    assert front.take_dropped() == 3 and target.qsize() == 1


def test_the_real_setup_writes_through_the_queue(tmp_path):
    """A fresh interpreter, as the server starts: one queue handler on the
    root logger, and the file gets the message, its traceback and the turn id."""
    log_path = tmp_path / "kazma.log"
    # The marks go to a file of their own: printed, they shared stdout with the
    # log writer's console line, which CI once read in the middle of one
    # (2026-11-22, "Extra data: line 1 column 10").
    marks_path = tmp_path / "marks.json"
    script = textwrap.dedent(f"""
        import json, logging, sys
        from kazma_core import logging_config
        from kazma_core.observability.correlation import bind_turn_id
        logging_config.setup_logging("INFO")
        root = logging.getLogger()
        marks = {{"HANDLERS": [h.get_name() for h in root.handlers]}}
        bind_turn_id("turn-fa135")
        try:
            raise ValueError("boom-fa135")
        except ValueError:
            logging.getLogger("kazma_core.fa135").exception("handled the boom")
        marks["STOPPED"] = logging_config._stop_log_writer(5.0)
        with open({str(marks_path)!r}, "w", encoding="utf-8") as out:
            out.write(json.dumps(marks))
    """)
    env = {**os.environ, "KAZMA_LOG_FILE": str(log_path), "KAZMA_DATA_DIR": str(tmp_path / "data"),
           "KAZMA_LOG_FORMAT": "json", "KAZMA_USER_HOME": str(tmp_path / "home")}
    done = subprocess.run([sys.executable, "-c", script], cwd=REPO, env=env, capture_output=True,
                          text=True, timeout=120)
    assert done.returncode == 0, done.stderr[-2000:]
    marks = json.loads(marks_path.read_text(encoding="utf-8"))
    assert marks["HANDLERS"] == ["queue"] and marks["STOPPED"] is True
    text = log_path.read_text(encoding="utf-8")
    assert "handled the boom" in text and "ValueError: boom-fa135" in text
    assert "turn-fa135" in text, "the turn id is read on the caller's thread"
