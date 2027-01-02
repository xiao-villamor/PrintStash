"""Loopback implicit-FTPS server that behaves like a Bambu memory card.

The client under test talks real TLS and real FTP to it, so a listing, a
transfer and a lost answer take the same path they take with a printer. Each
``Quirk`` is one behaviour that owners and other clients describe. None of them
was measured on hardware by PrintStash.
"""

from __future__ import annotations

import socket
import socketserver
import ssl
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import Enum, auto
from ftplib import FTP_TLS
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID


class Quirk(Enum):
    SILENT_GOODBYE = auto()
    LATE_CONFIRMATION = auto()
    CONFIRMATION_LOST = auto()
    FALSE_FAILURE = auto()
    CUT_UPLOAD = auto()
    FULL = auto()
    FULL_HALFWAY = auto()
    NO_DRIVE = auto()
    CUT_DOWNLOAD = auto()
    DELETION_ANSWER_LOST = auto()
    ONLY_RESUMED_SESSIONS = auto()


@dataclass
class FakeCard:
    port: int = 0
    access_code: str = "12345678"
    files: dict[str, bytes] = field(default_factory=dict)
    folders: set[str] = field(default_factory=lambda: {"cache"})
    quirks: set[Quirk] = field(default_factory=set)
    commands: list[str] = field(default_factory=list)

    def reached_by(self, build: Callable[[], FTP_TLS]) -> Callable[[], FTP_TLS]:
        """Build real clients that dial this card instead of port 990."""

        def redirected() -> FTP_TLS:
            client = build()
            dial = client.connect
            client.connect = lambda host, _port: dial(host, self.port)  # type: ignore[method-assign, assignment, misc]
            return client

        return redirected

    def asked(self, verb: str) -> list[str]:
        return [line for line in self.commands if line.split(" ")[0] == verb]

    def listing(self, folder: str) -> str:
        prefix = f"{folder}/" if folder else ""
        lines = [
            f"drwxr-xr-x 1 ftp ftp 0 Nov 10 10:00 {name}"
            for name in sorted(self.folders)
            if not folder
        ]
        lines += [
            f"-rw-r--r-- 1 ftp ftp {len(data)} Nov 10 10:00 {path[len(prefix) :]}"
            for path, data in self.files.items()
            if path.startswith(prefix) and "/" not in path[len(prefix) :]
        ]
        return "".join(f"{line}\r\n" for line in lines)


class _Session(socketserver.StreamRequestHandler):
    server: _Server
    passive: socket.socket | None = None
    renamed: str = ""

    def reply(self, line: str) -> None:
        self.wfile.write(f"{line}\r\n".encode())

    def handle(self) -> None:
        self.reply("220 ready")
        while line := self.rfile.readline():
            text = line.decode().rstrip("\r\n")
            verb, _, argument = text.partition(" ")
            self.server.card.commands.append(text if verb != "PASS" else verb)
            if getattr(self, f"do_{verb.lower()}")(argument) is False:
                return

    def do_user(self, _name: str) -> None:
        self.reply("331 password")

    def do_pass(self, code: str) -> None:
        known = code == self.server.card.access_code
        self.reply("230 welcome" if known else "530 Login incorrect")

    def do_pbsz(self, _size: str) -> None:
        self.reply("200 ok")

    do_prot = do_type = do_pbsz

    def do_quit(self, _none: str) -> bool:
        self.reply("221 bye")
        return False

    def do_pasv(self, _none: str) -> None:
        self.passive = socket.create_server(("127.0.0.1", 0))
        high, low = divmod(self.passive.getsockname()[1], 256)
        self.reply(f"227 passive (127,0,0,1,{high},{low})")

    def data(self) -> ssl.SSLSocket:
        assert self.passive is not None
        self.reply("150 opening")
        with self.passive:
            raw, _ = self.passive.accept()
        return self.server.tls.wrap_socket(raw, server_side=True)

    def do_list(self, folder: str) -> None:
        card = self.server.card
        if folder and folder not in card.folders:
            self.reply("550 no such folder")
            return
        with self.data() as data:
            data.sendall(card.listing(folder).encode())
        self.reply("226 done")

    def do_size(self, path: str) -> None:
        found = self.server.card.files.get(path)
        self.reply("550 no such file" if found is None else f"213 {len(found)}")

    def do_retr(self, path: str) -> bool | None:
        card = self.server.card
        found = card.files.get(path)
        if found is None:
            self.reply("550 no such file")
            return
        if Quirk.CUT_DOWNLOAD in card.quirks:
            found = found[: len(found) // 2]
        with self.data() as data:
            data.sendall(found)
        return self.confirm_transfer()

    def do_stor(self, path: str) -> bool | None:
        card = self.server.card
        received = bytearray()
        if Quirk.NO_DRIVE in card.quirks:
            self.reply("553 could not create file")
            return None
        with self.data() as data:
            if Quirk.ONLY_RESUMED_SESSIONS in card.quirks and not data.session_reused:
                self.reply("522 session reuse required")
                return None
            while block := data.recv(65536):
                received += block
                if Quirk.CUT_UPLOAD in card.quirks:
                    card.files[path] = bytes(received[:1])
                    return False
                if Quirk.FULL_HALFWAY in card.quirks:
                    card.files[path] = bytes(received)
                    self.reply("452 no space left")
                    return None
            card.files[path] = bytes(received)
            if Quirk.SILENT_GOODBYE in card.quirks:
                time.sleep(0.3)
        if Quirk.FULL in card.quirks:
            card.files[path] = bytes(received[: len(received) // 2])
            self.reply("452 no space left")
            return None
        return self.confirm_transfer()

    def confirm_transfer(self) -> bool | None:
        card = self.server.card
        if Quirk.CONFIRMATION_LOST in card.quirks:
            return False
        if Quirk.FALSE_FAILURE in card.quirks:
            self.reply("426 failure reading network stream")
            return None
        if Quirk.LATE_CONFIRMATION in card.quirks:
            time.sleep(0.3)
        self.reply("226 done")
        return None

    def do_rnfr(self, path: str) -> None:
        self.renamed = path
        known = path in self.server.card.files
        self.reply("350 to?" if known else "550 no such file")

    def do_rnto(self, path: str) -> None:
        files = self.server.card.files
        files[path] = files.pop(self.renamed)
        self.reply("250 done")

    def do_dele(self, path: str) -> bool | None:
        removed = self.server.card.files.pop(path, None)
        if Quirk.DELETION_ANSWER_LOST in self.server.card.quirks:
            return False
        self.reply("550 no such file" if removed is None else "250 done")
        return None


class _Server(socketserver.ThreadingTCPServer):
    daemon_threads = True

    def __init__(self, card: FakeCard, tls: ssl.SSLContext) -> None:
        self.card = card
        self.tls = tls
        super().__init__(("127.0.0.1", 0), _Session)

    def get_request(self) -> tuple[ssl.SSLSocket, object]:
        raw, address = super().get_request()
        return self.tls.wrap_socket(raw, server_side=True), address

    def handle_error(self, _request: object, _address: object) -> None:
        """A client that hangs up mid-answer is part of the behaviour under test."""


def _certificate(directory: Path) -> ssl.SSLContext:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "emulated-card")])
    now = datetime.now(timezone.utc)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    pem = directory / "card.pem"
    pem.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        + certificate.public_bytes(serialization.Encoding.PEM)
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(pem)
    context.maximum_version = ssl.TLSVersion.TLSv1_2
    return context


@contextmanager
def bambu_card(directory: Path) -> Iterator[FakeCard]:
    card = FakeCard()
    with _Server(card, _certificate(directory)) as server:
        card.port = server.server_address[1]
        thread = threading.Thread(
            target=server.serve_forever, args=(0.02,), daemon=True
        )
        thread.start()
        try:
            yield card
        finally:
            server.shutdown()
            thread.join()
