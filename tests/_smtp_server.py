"""A small mail server on 127.0.0.1 that takes mail over TLS, for tests.

It keeps each mail it took with the addresses it was told to deliver to (the
envelope, which decides who gets a mail). ``answers`` replaces its answer to a
command, ``""`` being a connection it drops; ``MAIL TAKEN`` is its answer
after the whole mail arrived. ``unknown`` holds the addresses it refuses.
"""

from __future__ import annotations

import base64
import socketserver
import ssl
import threading
from typing import Any


class _Talk(socketserver.StreamRequestHandler):
    server: SmtpServer

    def say(self, text: str) -> None:
        self.wfile.write(text.encode() + b"\r\n")

    def secure(self) -> None:
        self.request = self.server.tls.wrap_socket(self.request, server_side=True)
        self.rfile, self.wfile = self.request.makefile("rb"), self.request.makefile("wb", 0)

    def handle(self) -> None:
        try:
            self.talk()
        except OSError:
            pass  # the client hung up

    def talk(self) -> None:
        box, secured, people = self.server, self.server.tls_first, []
        if secured:
            self.secure()
        box.reached.set()
        box.told_to_go_on = box.go_on.wait(5)
        self.say("220 ready")
        while line := self.rfile.readline().decode().strip():
            word = line.split()[0].upper()
            usual = "250 ok"
            if word == "EHLO":
                usual = "250-here\r\n250 AUTH PLAIN" if secured else "250-here\r\n250 STARTTLS"
            elif word == "AUTH":
                given = base64.b64decode(line.split()[-1]).decode().split("\0")[1:]
                box.logins += 1
                usual = "235 welcome" if secured and given == box.login else "535 refused"
            elif word == "RCPT":
                person = line.split("<")[1].split(">")[0]
                usual = "550 nobody here has that name" if person in box.unknown else "250 ok"
                people += [person] if usual.startswith("250") else []
            elif word == "DATA":
                self.say("354 go on")
                mail = b"".join(iter(self.rfile.readline, b".\r\n"))
                box.arrived += 1
                word = "MAIL TAKEN"
                if not box.answers.get(word, "250").startswith(("4", "5")):
                    box.taken.append((list(people), mail))
            elif word in ("STARTTLS", "QUIT"):
                usual = "220 go on" if word == "STARTTLS" else "221 bye"
            said = box.answers.get(word, usual)
            if not said:
                return
            self.say(said)
            if word == "STARTTLS":
                self.secure()
                secured = True


class SmtpServer(socketserver.ThreadingTCPServer):
    daemon_threads = True

    def __init__(self, tls: ssl.SSLContext, login: tuple[str, str], *, tls_first: bool = False) -> None:
        super().__init__(("127.0.0.1", 0), _Talk)
        self.tls, self.login, self.tls_first = tls, list(login), tls_first
        self.answers: dict[str, str] = {}
        self.unknown: set[str] = set()
        self.taken: list[tuple[list[str], bytes]] = []
        self.arrived = self.logins = 0
        self.reached, self.go_on = threading.Event(), threading.Event()
        self.go_on.set()
        self.told_to_go_on = False
        threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    @property
    def port(self) -> int:
        return self.server_address[1]

    def __exit__(self, *args: Any) -> None:
        self.shutdown()
        super().__exit__(*args)
