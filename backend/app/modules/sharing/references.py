"""Opaque names for what a shared Collection shows.

A visitor must not learn database ids: they reveal how large the library is
and which rows exist outside the link. Each link seals its ids under its own
key, derived from the server's secret, so a reference opens in that link only.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
from enum import StrEnum

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESSIV
from pydantic import TypeAdapter, ValidationError

from app.core.config import settings
from app.core.errors import ErrorKind, OperationError

_POSITION = TypeAdapter(tuple[str, int])
_MAX_LENGTH = 4096


class ReferenceKind(StrEnum):
    MODEL = "model"
    FILE = "file"
    PAGE = "page"


def derived_secret(purpose: str, *parts: object) -> bytes:
    """64 bytes only this server can compute, separate for each purpose."""
    label = json.dumps([purpose, *map(str, parts)]).encode()
    return hmac.new(settings.jwt_secret.encode(), label, hashlib.sha512).digest()


class LinkReferences:
    def __init__(self, link_id: int) -> None:
        self._cipher = AESSIV(derived_secret("shared-collection", link_id))

    def seal(self, kind: ReferenceKind, identity: int) -> str:
        return self._seal(kind, identity.to_bytes(8))

    def open(self, kind: ReferenceKind, reference: str) -> int:
        return int.from_bytes(self._open(kind, reference))

    def seal_position(self, name: str, identity: int) -> str:
        return self._seal(ReferenceKind.PAGE, json.dumps([name, identity]).encode())

    def open_position(self, cursor: str) -> tuple[str, int]:
        try:
            return _POSITION.validate_json(self._open(ReferenceKind.PAGE, cursor))
        except ValidationError:
            raise _unknown() from None

    def _seal(self, kind: ReferenceKind, value: bytes) -> str:
        sealed = self._cipher.encrypt(value, [kind.encode()])
        return base64.urlsafe_b64encode(sealed).rstrip(b"=").decode()

    def _open(self, kind: ReferenceKind, reference: str) -> bytes:
        if len(reference) > _MAX_LENGTH:
            raise _unknown()
        try:
            sealed = base64.b64decode(
                reference + "=" * (-len(reference) % 4), altchars=b"-_", validate=True
            )
            return self._cipher.decrypt(sealed, [kind.encode()])
        except binascii.Error, ValueError, InvalidTag:
            raise _unknown() from None


def _unknown() -> OperationError:
    return OperationError("not_found", kind=ErrorKind.NOT_FOUND)
