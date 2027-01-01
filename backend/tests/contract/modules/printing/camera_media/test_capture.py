"""The chamber camera names an identity it cannot verify and never signs in to it."""

import asyncio
import ssl
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from printstash_core.networking.url_safety import PinnedTarget

from app.db.models.cameras import CameraKind
from app.modules.printing.camera_media import sources
from app.modules.printing.camera_media.capture import CameraCapture, CaptureTarget
from app.modules.printing.camera_media.network import CameraUnavailable

SERIAL = "01P00A000000001"


@dataclass
class Peer:
    port: int = 0
    received: bytearray = field(default_factory=bytearray)


def _server_context(directory: Path) -> ssl.SSLContext:
    """A certificate that names the right printer but that Bambu never signed."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, SERIAL)])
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
    pem = directory / "camera.pem"
    pem.write_bytes(
        certificate.public_bytes(serialization.Encoding.PEM)
        + key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(pem)
    return context


@asynccontextmanager
async def _impostor(directory: Path) -> AsyncGenerator[Peer]:
    peer = Peer()

    async def answer(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        peer.received.extend(await reader.read(1024))
        writer.close()

    server = await asyncio.start_server(
        answer, "127.0.0.1", 0, ssl=_server_context(directory)
    )
    peer.port = server.sockets[0].getsockname()[1]
    try:
        yield peer
    finally:
        server.close()


class TestChamberIdentity:
    @pytest.mark.asyncio
    async def test_an_untrusted_certificate_never_receives_the_access_code(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with _impostor(tmp_path) as peer:

            async def pinned(url: str, _networks: str) -> PinnedTarget:
                return PinnedTarget(url, "printer.local", peer.port, "127.0.0.1")

            monkeypatch.setattr(sources, "camera_target", pinned)
            source = sources.CameraSource(
                CameraKind.BAMBU_CHAMBER,
                url="https://printer.local:6000",
                credential="abcdef12",
                serial=SERIAL,
            )
            target = CaptureTarget(1, uuid4(), uuid4(), 0, source, "", "")

            with pytest.raises(CameraUnavailable, match="^camera_untrusted$"):
                await CameraCapture().frame(target)

            assert peer.received == b""
