"""Read one chamber frame only from the authenticated printer named by its serial."""

import asyncio
import ssl
import struct
from typing import Any

import pytest

from printstash_core.cameras import bambu_chamber
from printstash_core.cameras.bambu_chamber import read_frame
from printstash_core.networking.url_safety import PinnedTarget

SERIAL = "01S00C123456789"
TARGET = PinnedTarget(
    url="https://printer.local", host="printer.local", port=6000, ip="192.0.2.10"
)


class _Peer(ssl.SSLObject):
    """A real SSLObject whose verified certificate the test chooses."""

    certificate: dict[str, Any] | None = None

    def getpeercert(self, binary_form: bool = False) -> Any:  # noqa: FBT001, FBT002
        return self.certificate


def _tls(certificate: dict[str, Any] | None) -> ssl.SSLObject:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    context.sslobject_class = _Peer
    tls = context.wrap_bio(ssl.MemoryBIO(), ssl.MemoryBIO())
    assert isinstance(tls, _Peer)
    tls.certificate = certificate
    return tls


def _certificate(common_name: str) -> dict[str, Any]:
    return {"subject": ((("countryName", "CN"),), (("commonName", common_name),))}


class _Transport:
    def __init__(self) -> None:
        self.aborted = False

    def abort(self) -> None:
        self.aborted = True


class _Writer:
    def __init__(self, tls: object) -> None:
        self.tls = tls
        self.sent = b""
        self.transport = _Transport()

    def get_extra_info(self, name: str) -> object:
        assert name == "ssl_object"
        return self.tls

    def write(self, data: bytes) -> None:
        self.sent += data

    async def drain(self) -> None:
        return None


class _Printer:
    """The dialled endpoint: records how it was reached and replies with `reply`."""

    def __init__(
        self, monkeypatch: pytest.MonkeyPatch, *, tls: object, reply: bytes
    ) -> None:
        self.writer = _Writer(tls)
        self.dialled: dict[str, Any] = {}
        reader = asyncio.StreamReader()
        reader.feed_data(reply)
        reader.feed_eof()

        async def open_connection(
            host: str, port: int, **options: Any
        ) -> tuple[asyncio.StreamReader, _Writer]:
            self.dialled = {"host": host, "port": port, **options}
            return reader, self.writer

        monkeypatch.setattr(bambu_chamber.asyncio, "open_connection", open_connection)


def _frame(payload: bytes, *, length: int | None = None) -> bytes:
    return (
        struct.pack("<IIII", len(payload) if length is None else length, 0, 0, 0)
        + payload
    )


class TestAccessCode:
    @pytest.mark.parametrize("code", ["", "x" * 33], ids=["empty", "too-long"])
    @pytest.mark.asyncio
    async def test_rejects_an_unusable_access_code_before_dialling(
        self, monkeypatch: pytest.MonkeyPatch, code: str
    ) -> None:
        printer = _Printer(monkeypatch, tls=_tls(_certificate(SERIAL)), reply=b"")
        with pytest.raises(ValueError, match="invalid_chamber_access_code"):
            await read_frame(TARGET, SERIAL, code, max_bytes=1024)
        assert printer.dialled == {}


class TestPrinterIdentity:
    @pytest.mark.asyncio
    async def test_dials_the_pinned_address_with_the_serial_as_tls_name(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        printer = _Printer(
            monkeypatch, tls=_tls(_certificate(SERIAL)), reply=_frame(b"jpeg")
        )
        await read_frame(TARGET, SERIAL, "12345678", max_bytes=1024)
        assert (printer.dialled["host"], printer.dialled["port"]) == (
            "192.0.2.10",
            6000,
        )
        assert printer.dialled["server_hostname"] == SERIAL
        assert printer.dialled["ssl"] is bambu_chamber._tls_context()  # pyright: ignore[reportPrivateUsage]

    @pytest.mark.asyncio
    async def test_refuses_a_connection_without_tls(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        printer = _Printer(monkeypatch, tls=None, reply=_frame(b"jpeg"))
        with pytest.raises(OSError, match="chamber_tls_required"):
            await read_frame(TARGET, SERIAL, "12345678", max_bytes=1024)
        assert printer.writer.sent == b""
        assert printer.writer.transport.aborted

    @pytest.mark.asyncio
    async def test_refuses_a_peer_without_a_verified_certificate(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        printer = _Printer(monkeypatch, tls=_tls(None), reply=_frame(b"jpeg"))
        with pytest.raises(OSError, match="chamber_tls_required"):
            await read_frame(TARGET, SERIAL, "12345678", max_bytes=1024)
        assert printer.writer.sent == b""

    @pytest.mark.parametrize(
        "certificate",
        [_certificate("01S00C000000000"), {}],
        ids=["other-serial", "no-subject"],
    )
    @pytest.mark.asyncio
    async def test_refuses_a_certificate_for_another_printer(
        self, monkeypatch: pytest.MonkeyPatch, certificate: dict[str, Any]
    ) -> None:
        printer = _Printer(monkeypatch, tls=_tls(certificate), reply=_frame(b"jpeg"))
        with pytest.raises(OSError, match="chamber_identity_mismatch"):
            await read_frame(TARGET, SERIAL, "12345678", max_bytes=1024)
        assert printer.writer.sent == b""
        assert printer.writer.transport.aborted


class TestFrame:
    @pytest.mark.asyncio
    async def test_returns_the_frame_after_the_documented_login(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        printer = _Printer(
            monkeypatch, tls=_tls(_certificate(SERIAL)), reply=_frame(b"\xff\xd8jpeg")
        )
        assert (
            await read_frame(TARGET, SERIAL, "12345678", max_bytes=1024)
            == b"\xff\xd8jpeg"
        )
        login = struct.pack("<IIII", 64, 0x3000, 0, 0) + b"bblp".ljust(32, b"\0")
        assert printer.writer.sent == login + b"12345678".ljust(32, b"\0")
        assert printer.writer.transport.aborted

    @pytest.mark.parametrize("length", [0, 1025], ids=["empty", "over-limit"])
    @pytest.mark.asyncio
    async def test_rejects_a_frame_size_outside_the_limit(
        self, monkeypatch: pytest.MonkeyPatch, length: int
    ) -> None:
        printer = _Printer(
            monkeypatch,
            tls=_tls(_certificate(SERIAL)),
            reply=_frame(b"", length=length),
        )
        with pytest.raises(ValueError, match="invalid_chamber_frame_size"):
            await read_frame(TARGET, SERIAL, "12345678", max_bytes=1024)
        assert printer.writer.transport.aborted

    @pytest.mark.asyncio
    async def test_reports_a_frame_cut_short(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _Printer(
            monkeypatch, tls=_tls(_certificate(SERIAL)), reply=_frame(b"jp", length=4)
        )
        with pytest.raises(asyncio.IncompleteReadError):
            await read_frame(TARGET, SERIAL, "12345678", max_bytes=1024)


class TestTrust:
    def test_verifies_the_manufacturer_chain_without_hostname_matching(self) -> None:
        context = bambu_chamber._tls_context()  # pyright: ignore[reportPrivateUsage]
        assert context.verify_mode is ssl.VerifyMode.CERT_REQUIRED
        assert not context.check_hostname
        assert not context.verify_flags & ssl.VERIFY_X509_STRICT
        assert context.get_ca_certs()
