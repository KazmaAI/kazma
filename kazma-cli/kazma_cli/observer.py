"""``kazma observer`` -- pair this install with the outside observer.

The observer (``deploy/observer``, resilience plan B1) watches the install
from outside the machine. ``setup`` puts your own on your Cloudflare account
and pairs this install with it, one guided command
(``kazma_core.observability.watch_setup``). ``pair`` registers the install with it and writes
``<install>/.kazma/observer.key``; the guard then sends it a signed heartbeat
every minute. ``status`` says what the guard and the observer see;
``unpair`` stops it (``--forget`` also deletes what the observer kept).

The pairing token is the observer's ``PAIRING_TOKEN`` secret. It is read
from ``KAZMA_OBSERVER_PAIRING_TOKEN``, else the vault (the one ``setup`` made),
else asked for without echo, never taken on the command line (it would sit in
the shell's history).
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
import time
from urllib.parse import urlsplit


def _token() -> str:
    token = (os.environ.get("KAZMA_OBSERVER_PAIRING_TOKEN") or "").strip()
    if token:
        return token
    from kazma_core.observability.watch_setup import stored_pairing_token

    return stored_pairing_token() or getpass.getpass("The observer's pairing token (PAIRING_TOKEN): ").strip()


def _setup(options: argparse.Namespace) -> int:
    from kazma_core.observability.watch_setup import SetupStopped, WatchSetup

    address = "" if options.no_address else options.address
    run = WatchSetup(name=options.name, address=address, telegram=not options.no_telegram, yes=options.yes,
                     update=options.update, move=options.move, new_bot=options.new_bot,
                     account_id=options.account_id or "")
    print("Kazma Watch watches this Kazma from outside the computer, on your own Cloudflare account")
    print("(the free plan is enough), and tells you on Telegram when it stops answering.")
    print()
    try:
        done = run.setup()
    except SetupStopped as exc:
        print()
        print(f"Stopped: {exc}")
        if exc.fix:
            print(f"What to do: {exc.fix}")
        return 1
    print()
    print(f"Kazma Watch is at {done['url']}, watching this install"
          + (f" and {done['address']}." if done["address"] else " by its heartbeats."))
    print("Check it any time with: kazma observer status (or Settings -> Alerts -> Kazma Watch).")
    return 0


def _print_status(data: dict) -> None:
    if not data.get("paired"):
        print("outside watch : not paired")
        print("  pair it     : kazma observer pair")
        return
    print(f"outside watch : paired as install {data.get('install')} with {data.get('url')}")
    guard = data.get("guard") or {}
    if guard:
        ack = guard.get("last_ack")
        seen = f", last answered {int(time.time() - ack)} s ago" if isinstance(ack, (int, float)) else ""
        print(f"  guard       : {guard.get('state')}{seen}")
    else:
        print("  guard       : no record (no guard has sent a heartbeat for this install yet)")
    observer = data.get("observer") or {}
    if observer.get("ok"):
        print(f"  observer    : {observer.get('condition')}"
              + (f" ({observer.get('detail')})" if observer.get("detail") else ""))
        pct = observer.get("up_7d_pct")
        if pct is not None:
            print(f"  this week   : up {pct} %")
        for inc in (observer.get("incidents_7d") or [])[:5]:
            print(f"  incident    : {inc.get('cause')}, "
                  f"{'ongoing' if not inc.get('ended_at') else 'ended'}")
    else:
        print(f"  observer    : did not answer ({observer.get('error')})")


def _after_pairing() -> str:
    """A heartbeat within a minute needs the guard running and the watch on (the state file says which)."""
    from kazma_core.atomic_files import read_shared_text
    from kazma_core.observability.outside_watch import _guard_state_path
    from kazma_core.observability.supervisor_watch import STALE_AFTER_S
    check = "Check with: kazma observer status"
    try:
        raw = json.loads(read_shared_text(_guard_state_path()) or "{}")
    except (OSError, ValueError):
        raw = {}
    data = raw if isinstance(raw, dict) else {}
    beat, watch = data.get("heartbeat"), data.get("outside_watch")
    running = isinstance(beat, (int, float)) and time.time() - float(beat) < STALE_AFTER_S
    mode = watch.get("mode") if isinstance(watch, dict) and isinstance(watch.get("mode"), str) else ""
    if running and mode == "off":
        return "The outside watch is off, so the guard sends no heartbeat until it is on. " + check
    if not running:
        return ("No guard is running, so no heartbeat is sent until the guard runs "
                "with the outside watch on. " + check)
    if mode == "auto":
        return ("The guard is running and the outside watch is on, so it sends "
                "its first heartbeat within a minute. " + check)
    return "While the guard runs and the outside watch is on, it sends its first heartbeat within a minute. " + check


def run(args: list[str]) -> int:
    from kazma_core.observability import outside_watch

    parser = argparse.ArgumentParser(
        prog="kazma observer",
        description="Pair this install with your own outside watch.")
    sub = parser.add_subparsers(dest="action", required=True)
    p_setup = sub.add_parser("setup", help="put your own Kazma Watch on your Cloudflare account and pair it")
    p_setup.add_argument("--name", default="kazma-watch", help="the Worker's name (default: %(default)s)")
    p_setup.add_argument("--address", default=None, help="Kazma's https address from the internet")
    p_setup.add_argument("--no-address", action="store_true", help="watch by heartbeats only")
    p_setup.add_argument("--no-telegram", action="store_true", help="no watch bot (it will page nobody)")
    p_setup.add_argument("--new-bot", action="store_true", help="ask for the watch bot again")
    p_setup.add_argument("--update", action="store_true", help="deploy this build's Kazma Watch; ask nothing")
    p_setup.add_argument("--move", action="store_true", help="leave the watch this install is paired with")
    p_setup.add_argument("--account-id", default="", help="the Cloudflare account, when you have several")
    p_setup.add_argument("-y", "--yes", action="store_true", help="take the defaults")
    p_pair = sub.add_parser("pair", help="register this install and write the pairing key")
    p_pair.add_argument("--url", help="the observer's address (default: the paired one)")
    p_un = sub.add_parser("unpair", help="stop the observer watching this install")
    p_un.add_argument("--forget", action="store_true", help="also delete what the observer kept")
    p_un.add_argument("--url", default=None, help="the observer's address (default: the paired one)")
    p_st = sub.add_parser("status", help="what the guard and the observer see")
    p_st.add_argument("--json", action="store_true")
    options = parser.parse_args(args)

    if options.action == "setup":
        return _setup(options)
    try:
        if options.action in ("pair", "unpair"):
            address = options.url or (outside_watch._read_pairing() or {}).get("url")
            if not address and options.action == "pair" and sys.stdin and sys.stdin.isatty():
                try:
                    address = input("Your outside watch's address (https://…): ")
                except EOFError:
                    address = None
            url = outside_watch.require_observer_url(address)
            print(f"The pairing token will be sent to {urlsplit(url).hostname}.", flush=True)
        if options.action == "pair":
            done = outside_watch.pair_with_observer(url, _token())
            print(f"Paired as install {done['install']} with {done['url']}.")
            print(f"The key is in {done['path']} (readable by this account only).")
            # Kazma Watch writes its cards' times in the owner's zone once told
            # (Settings -> Alerts does the same after pairing from the page).
            told = outside_watch.push_watch_settings()
            if told.get("ok"):
                zone = (told.get("settings") or {}).get("timezone") or "UTC"
                print(f"Kazma Watch was told your time zone ({zone}).")
            else:
                print(f"Kazma Watch was not told your time zone ({told.get('error')}): "
                      "press Tell Kazma Watch in Settings -> Alerts.")
            print(_after_pairing())
            return 0
        if options.action == "unpair":
            done = outside_watch.unpair_from_observer(_token(), forget=options.forget, url=url)
            print(f"Unpaired install {done['install']} from {done['url']}"
                  + (" and deleted what it kept." if done["forgotten"] else "."))
            return 0
        data = outside_watch.outside_status()
        if options.json:
            print(json.dumps(data, indent=2))
        else:
            _print_status(data)
        return 0
    except outside_watch.PairingError as exc:
        print(f"Error: {exc}")
        return 1
