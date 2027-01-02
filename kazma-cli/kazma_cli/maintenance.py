"""``kazma maintenance begin|end`` -- an update window (resilience plan B2b).

On 4 November an update tool stopped Docker Desktop and the guard restarted
Kazma about every 20 minutes for eleven hours, paging each time. Planned work
belongs inside a window:

* ``begin`` waits up to 15 minutes for chats, scheduled tasks and reminders
  to finish before asking the guard to stop Kazma. The pause lasts until
  ``end`` or expiry (``--hours``, default 2). The guard reports planned work
  to the outside watch and can send pause reminders.
* ``end`` lifts the pause, waits up to 15 minutes for ``/health/deep``, and
  pages the owner (the guard's ``--page``) if Kazma is not healthy by then.

Update tools call them from their own configuration, e.g. topgrade's
``pre_commands`` / ``post_commands`` (``docs/docs/ops/kazma-update.md``).
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime


def _health_deep() -> str:
    """Kazma's deep health check, on the port this install uses."""
    from kazma_core.server_port import local_url

    return local_url("/health/deep")


# Match the guard's default cold start budget (START_TIMEOUT_S).
END_WAIT_S = 900.0


def _guard(*args: str, timeout: float = 1200) -> tuple[int, str]:
    from kazma_core.paths import get_project_root

    script = get_project_root() / "scripts" / "service" / "kazma_guard.py"
    # Stream progress, but keep stderr private if Ctrl+C reaches both processes.
    stream = "--pause" in args
    # UTF-8: the reason may be Arabic, whatever the code page of the PC is.
    done = subprocess.run([sys.executable, "-P", "-u", "-X", "utf8", str(script), *args],
                          stdout=None if stream else subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                          timeout=timeout, check=False, encoding="utf-8", errors="replace")
    return done.returncode, ((done.stdout or "") + (done.stderr or "")).strip()


def _deep_ok(url: str | None = None) -> bool:
    url = url or _health_deep()
    try:
        from kazma_core.security.peer_integrity import open_server
        with open_server(urllib.request.Request(url), timeout=30) as resp:
            return resp.status == 200
    except (urllib.error.URLError, OSError):
        return False


def begin(reason: str, hours: float, *, guard=_guard) -> int:
    print("Waiting up to 15 minutes until no chat turn, reminder or scheduled task runs. "
          "Press Ctrl+C to stop waiting.", flush=True)
    try:
        code, out = guard("--pause", "--stop", "--when-idle", "--reason", f"maintenance: {reason}",
                          "--ttl", str(max(1, int(hours * 3600))))
    except KeyboardInterrupt:
        code, out = 130, ""
    if code in (130, -2, 0xC000013A, -1073741510):
        from kazma_cli.update import _load_guard
        from kazma_core.paths import get_project_root

        api = _load_guard(get_project_root())
        if api is None:
            state = "Could not check the pause"
        else:
            state = "A pause is active" if api.read_pause() else "No pause is active"
        print(f"\n{state} (kazma maintenance end lifts a pause).")
        return 130
    if out:
        print(out)
    if code == 3:
        print("Kazma did not report idle. Nothing was paused or stopped. Wait and try again.")
        return 1
    if code == 5:
        print("Kazma may still be running. The pause remains in place. Do not start updates. "
              "Check the server and run kazma maintenance end to lift the pause.")
        return 1
    if code != 0:
        print("Could not confirm the window. Run python scripts/service/kazma_guard.py --status before updates.")
        return 1
    print(f"Kazma is stopped. The pause lasts up to {hours:g} h or until kazma maintenance end. "
          "A running guard suspends restarts and reports planned downtime to the outside watch. "
          "Without a guard, start Kazma by hand after the updates.")
    return 0


def end(*, guard=_guard, deep_ok=_deep_ok, wait_s: float = END_WAIT_S, sleep=time.sleep) -> int:
    code, out = guard("--resume")
    print(out, flush=True)
    if code != 0:
        print("The pause could not be lifted.")
        return 1
    from kazma_core.english_count import count_noun

    print(f"Waiting up to {count_noun(int(wait_s // 60), 'minute')} until Kazma is healthy. "
          "Press Ctrl+C to stop waiting.", flush=True)
    waited = 0.0
    try:
        while waited <= wait_s:
            if deep_ok():
                print("Kazma is healthy again.")
                return 0
            sleep(10.0)
            waited += 10.0
    except KeyboardInterrupt:
        print("\nThe pause is lifted. Nobody checked whether Kazma is healthy.")
        return 130
    detail = f"/health/deep did not answer healthy within {count_noun(int(wait_s // 60), 'minute')} of the window's end."
    print(detail)
    guard("--page", "Kazma is not healthy after maintenance", "--detail", detail, timeout=120)
    return 1


def _hours(value: str) -> float:
    try:
        hours = float(value)
        if hours > 0:
            datetime.fromtimestamp(time.time() + hours * 3600, UTC)
            return hours
    except (ValueError, OverflowError, OSError):
        pass
    raise argparse.ArgumentTypeError("Enter a positive number of hours with a valid expiry date.")


def run(args: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="kazma maintenance", description="An update window.")
    sub = parser.add_subparsers(dest="action", required=True)
    b = sub.add_parser("begin", help="wait for idle and stop Kazma for planned work")
    b.add_argument("--reason", default="updates", help="what the window is for")
    b.add_argument("--hours", type=_hours, default=2.0, help="the window expires by itself after this")
    sub.add_parser("end", help="resume, and page if Kazma is not healthy within 15 minutes")
    options = parser.parse_args(args)
    if options.action == "begin":
        return begin(options.reason, options.hours)
    return end()
