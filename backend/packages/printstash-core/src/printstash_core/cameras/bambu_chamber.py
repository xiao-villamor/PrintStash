"""Bambu LAN chamber JPEG protocol for A1 and P1 printers."""

import asyncio
import ssl
import struct
from functools import lru_cache

from printstash_core.networking.url_safety import PinnedTarget
from printstash_core.printers.bambu_certificates import BAMBU_CA_CERTIFICATES


class ChamberIdentityError(OSError):
    """The peer did not prove that it is the configured printer."""


@lru_cache(maxsize=1)
def _tls_context() -> ssl.SSLContext:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_flags &= ~ssl.VERIFY_X509_STRICT
    context.load_verify_locations(cadata=BAMBU_CA_CERTIFICATES)
    return context


async def read_frame(
    target: PinnedTarget, serial: str, access_code: str, *, max_bytes: int
) -> bytes:
    """Authenticate and read a single length-prefixed frame from the pinned printer."""
    password = access_code.encode("ascii")
    if not password or len(password) > 32:
        raise ValueError("invalid_chamber_access_code")

    reader, writer = await asyncio.open_connection(
        target.ip, target.port, ssl=_tls_context(), server_hostname=serial
    )
    try:
        tls = writer.get_extra_info("ssl_object")
        if not isinstance(tls, ssl.SSLObject):
            raise ChamberIdentityError("chamber_tls_required")
        certificate = tls.getpeercert()
        if certificate is None:
            raise ChamberIdentityError("chamber_tls_required")
        subjects = certificate.get("subject", ())
        if ("commonName", serial) not in [
            entry for group in subjects for entry in group
        ]:
            raise ChamberIdentityError("chamber_identity_mismatch")

        # Open Bambu Networking describes the 0x3000 login and frame layout.
        # The 64-byte payload consists of two fixed-width, NUL-padded fields.
        login_header = struct.pack("<IIII", 64, 0x3000, 0, 0)
        writer.write(
            login_header + b"bblp".ljust(32, b"\0") + password.ljust(32, b"\0")
        )
        await writer.drain()

        header = await reader.readexactly(16)
        length = int.from_bytes(header[:4], "little")
        if not 0 < length <= max_bytes:
            raise ValueError("invalid_chamber_frame_size")
        return await reader.readexactly(length)
    finally:
        # A printer ignoring the TLS shutdown must not hold its camera slot.
        writer.transport.abort()
