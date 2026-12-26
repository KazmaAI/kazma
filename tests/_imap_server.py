"""A small IMAP mailbox on 127.0.0.1, over TLS, for tests.

``folders`` is ``{name: {uid: [raw mail, flags]}}``: a UID means a mail only
within its folder, as on a real server. ``answers`` replaces the answer to a
command, ``""`` being a connection it drops; ``asked`` keeps every command.
``able`` is what it says it can do (an older server lacks ``MOVE`` or
``UIDPLUS``), and ``uses`` a folder's special use, such as ``\\Trash``.
"""

from __future__ import annotations

import contextlib
import email
import email.policy
import re
import socketserver
import ssl
import threading
from typing import Any

_WORD = re.compile(rb'"((?:[^"\\]|\\.)*)"|(\([^()]*\))|([^\s()"]+)')


class _Talk(socketserver.StreamRequestHandler):
    server: ImapServer

    def handle(self) -> None:
        box = self.server
        with contextlib.suppress(OSError):  # the client hung up
            tls = box.tls.wrap_socket(self.request, server_side=True)
            self.rfile, self.wfile = tls.makefile("rb"), tls.makefile("wb", 0)
            box.reached.set()
            box.told_to_go_on = box.go_on.wait(5)
            self.wfile.write(b"* OK ready\r\n")
            while (line := self.rfile.readline()) and self.answer(line):
                pass

    def answer(self, line: bytes) -> bool:
        words: list[bytes] = []
        while True:
            literal = re.search(rb"\{(\d+)\}\r\n$", line)
            words += [next(w for w in m.groups() if w is not None) for m in _WORD.finditer(line)]
            if not literal:
                break
            self.wfile.write(b"+ go on\r\n")
            words[-1] = self.rfile.read(int(literal[1]))
            line = self.rfile.readline()
        tag, name, *rest = words
        if name == b"UID":
            name, rest = b"UID " + rest[0].upper(), rest[1:]
        self.server.asked.append(b" ".join([name, *rest]).decode())
        said = self.server.answers.get(name.decode())
        if said is None:
            said = getattr(self, name.decode().lower().replace(" ", "_"), lambda *_: "BAD unknown command")(*rest)
        if said:
            self.wfile.write(tag + b" " + said.encode() + b"\r\n")
        return bool(said) and name != b"LOGOUT"

    def tell(self, text: str | bytes) -> str:
        self.wfile.write(b"* " + (text.encode() if isinstance(text, str) else text) + b"\r\n")
        return "OK done"

    def uids(self, given: bytes) -> list[int]:
        """The mails a UID set names: ``5``, ``5,6`` or ``1:*``, which is every mail."""
        spans = [span.partition(":") for span in given.decode().split(",")]
        return [u for u in sorted(self.here) for a, _, b in spans if int(a) <= u and (b == "*" or u <= int(b or a))]

    def capability(self) -> str:
        return self.tell("CAPABILITY IMAP4rev1 " + self.server.able)

    def login(self, person: bytes, password: bytes) -> str:
        return "OK in" if password == b"app-password" else "NO [AUTHENTICATIONFAILED] Invalid credentials"

    def logout(self) -> str:
        return self.tell("BYE")

    def select(self, name: bytes, *more: bytes) -> str:
        if more or name.decode() not in self.server.folders:
            return "BAD one name, please" if more else "NO no such folder"
        self.here = self.server.folders[name.decode()]
        return self.tell(f"{len(self.here)} EXISTS")

    examine = select

    def uid_search(self, *asked: bytes) -> str:
        found = set(self.here)
        if not all(w.isascii() for w in asked) and asked[:2] != (b"CHARSET", b"UTF-8"):
            return "BAD say which charset"
        for key, value in zip(asked, [*asked[1:], b""], strict=True):
            if key in (b"SUBJECT", b"FROM"):
                found = {u for u in found if value.decode().lower() in str(email.message_from_bytes(
                    self.here[u][0], policy=email.policy.default)[key.decode()]).lower()}
            elif key == b"UNSEEN":
                found = {u for u in found if "\\Seen" not in self.here[u][1]}
            elif key == b"DELETED":
                found = {u for u in found if "\\Deleted" in self.here[u][1]}
            elif key == b"UID":
                found &= set(self.uids(value))
        return self.tell("SEARCH " + " ".join(map(str, sorted(found))))

    def uid_fetch(self, given: bytes, items: bytes) -> str:
        for uid in self.uids(given):
            raw, flags = self.here[uid]
            text = raw.partition(b"\r\n\r\n")[0] + b"\r\n\r\n" if b"HEADER" in items else raw
            # A server is free to put the flags after the mail or before it.
            said = b" FLAGS (%s)" % " ".join(sorted(flags)).encode()
            before, after = (said, b"") if uid > 9 else (b"", said)
            self.tell(b"1 FETCH (UID %d%s RFC822 {%d}\r\n%s%s)" % (uid, before, len(text), text, after))
        return "OK done"

    def list(self, *_: bytes) -> str:
        for name in self.server.folders:
            self.tell(f'LIST (\\HasNoChildren {self.server.uses.get(name, "")}) "/" "{name}"')
        return "OK done"

    def uid_store(self, given: bytes, how: bytes, flags: bytes) -> str:
        if how[1:] != b"FLAGS":
            return "BAD labels are Gmail's own"
        for uid in self.uids(given):
            change, now = set(flags.decode().strip("()").split()), self.here[uid][1]
            self.here[uid][1] = now | change if how[:1] == b"+" else now - change
        return "OK done"

    def expunge(self, given: bytes = b"1:*") -> str:
        for uid in self.uids(given):
            if "\\Deleted" in self.here[uid][1]:
                del self.here[uid]
        return "OK done"

    def uid_expunge(self, given: bytes) -> str:
        return self.expunge(given) if "UIDPLUS" in self.server.able else "BAD unknown command"

    def uid_copy(self, given: bytes, folder: bytes) -> str:
        for uid in self.uids(given):
            self.append(folder, b"", self.here[uid][0])
        return "OK done"

    def uid_move(self, given: bytes, folder: bytes) -> str:
        if "MOVE" not in self.server.able:
            return "BAD unknown command"
        self.uid_copy(given, folder)
        for uid in self.uids(given):
            del self.here[uid]
        return "OK done"

    def append(self, folder: bytes, flags: bytes, raw: bytes) -> str:
        there = self.server.folders.get(folder.decode())
        if there is None:
            return "NO [TRYCREATE] no such folder"
        there[max(there, default=0) + 1] = [raw, set(flags.decode().strip("()").split())]
        return "OK done"


class ImapServer(socketserver.ThreadingTCPServer):
    daemon_threads = True

    def __init__(self, tls: ssl.SSLContext, folders: dict[str, dict[int, list[Any]]]) -> None:
        super().__init__(("127.0.0.1", 0), _Talk)
        self.tls, self.folders = tls, folders
        self.able, self.uses = "UIDPLUS MOVE", dict[str, str]()
        self.answers: dict[str, str] = {}
        self.asked: list[str] = []
        self.reached, self.go_on = threading.Event(), threading.Event()
        self.go_on.set()
        threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    def __exit__(self, *args: Any) -> None:
        self.shutdown()
        super().__exit__(*args)
