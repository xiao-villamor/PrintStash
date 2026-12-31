"""Uploads that break half way still tell why, over a real control connection.

A card that fills up closes the data connection and explains itself on the other one.
Losing that answer would tell a person "connection lost" about a full card. The server
is a loopback socket. Its TLS is left out here, because the backend's card emulator
proves the encrypted transfer.
"""

from __future__ import annotations

import io
import socket
import struct
import threading
from collections.abc import Iterator
from ftplib import error_perm

import pytest

from printstash_core.printers.bambu_storage import ImplicitFTP_TLS

PART = "STOR cache/cube.3mf"
RESET = struct.pack("ii", 1, 0)


class PlainContext:
    """Leaves every socket as it is."""

    def wrap_socket(self, opened: socket.socket, **_options: object) -> socket.socket:
        return opened

    def wrap_bio(self, *_buffers: object) -> None:
        return None


class CardServer:
    """Accepts one upload, keeping it all or cutting it with ``refusal``."""

    def __init__(self, refusal: bytes | None = None) -> None:
        self.refusal = refusal
        self.received = b""
        self._control = socket.create_server(("127.0.0.1", 0))
        self._data = socket.create_server(("127.0.0.1", 0))
        self.port = self._control.getsockname()[1]
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        opened, _ = self._control.accept()
        with opened, opened.makefile("rb") as lines:
            opened.sendall(b"220 ready\r\n")
            for line in lines:
                command = line.split()[0]
                if command == b"PASV":
                    high, low = divmod(self._data.getsockname()[1], 256)
                    opened.sendall(b"227 ok (127,0,0,1,%d,%d)\r\n" % (high, low))
                elif command == b"STOR":
                    opened.sendall(b"150 go\r\n")
                    self._take()
                    if self.refusal == b"":
                        return
                    opened.sendall(self.refusal or b"226 stored\r\n")
                else:
                    opened.sendall(b"200 ok\r\n")

    def _take(self) -> None:
        data, _ = self._data.accept()
        with data:
            if self.refusal is not None:
                data.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, RESET)
                return
            while block := data.recv(65536):
                self.received += block

    def close(self) -> None:
        self._control.close()
        self._data.close()
        self._thread.join(timeout=5)


@pytest.fixture
def servers() -> Iterator[list[CardServer]]:
    started: list[CardServer] = []
    yield started
    for server in started:
        server.close()


def _connected(server: CardServer) -> ImplicitFTP_TLS:
    ftp = ImplicitFTP_TLS(context=PlainContext(), timeout=5)
    assert ftp.connect("127.0.0.1", server.port, timeout=3) == "220 ready"
    return ftp


class Endless(io.RawIOBase):
    """More bytes than any socket buffer holds, so the cut is always noticed."""

    def read(self, size: int = -1) -> bytes:
        return b"\0" * size


class TestStorbinary:
    def test_sends_the_whole_file(self, servers):
        servers.append(server := CardServer())
        ftp = _connected(server)

        answer = ftp.storbinary(PART, io.BytesIO(b"G28\n" * 1000))
        ftp.close()

        assert answer == "226 stored"
        assert server.received == b"G28\n" * 1000

    def test_waits_as_long_as_configured_again_afterwards(self, servers):
        servers.append(server := CardServer())
        ftp = _connected(server)

        ftp.storbinary(PART, io.BytesIO(b"G28\n"))

        assert ftp.sock.gettimeout() == 3
        ftp.close()

    def test_raises_the_refusal_behind_a_broken_transfer(self, servers):
        servers.append(server := CardServer(b"552 no space\r\n"))
        ftp = _connected(server)

        with pytest.raises(error_perm, match="552"):
            ftp.storbinary(PART, Endless())
        ftp.close()

    @pytest.mark.parametrize(
        "answer",
        [
            pytest.param(b"426 connection closed\r\n", id="only-says-it-broke"),
            pytest.param(b"226 stored\r\n", id="claims-success"),
            pytest.param(b"", id="hangs-up"),
        ],
    )
    def test_raises_the_break_when_the_printer_gives_no_reason(self, servers, answer):
        servers.append(server := CardServer(answer))
        ftp = _connected(server)

        with pytest.raises(OSError) as broken:
            ftp.storbinary(PART, Endless())
        ftp.close()

        assert isinstance(broken.value, (ConnectionResetError, BrokenPipeError))
