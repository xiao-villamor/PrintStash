"""Protected native multipart identities shared by upload and Vault activation."""

from __future__ import annotations

import json
from dataclasses import asdict

from app.core.secrets import decrypt_secret, encrypt_secret
from app.db.models import ArtifactUploadSession
from app.modules.storage.storage_backend.contracts import (
    CreationReceipt,
    NativeMultipartHandle,
)


class NativeMultipartError(ValueError):
    pass


def protect_handle(handle: NativeMultipartHandle) -> str:
    protected = encrypt_secret(json.dumps(asdict(handle), separators=(",", ":")))
    if protected is None:
        raise NativeMultipartError("native_upload_protection_failed")
    return protected


class NativeUploadIdentity:
    def __init__(self, upload: ArtifactUploadSession) -> None:
        try:
            value = decrypt_secret(upload.protected_native_id)
            payload = json.loads(value or "")
        except (TypeError, ValueError) as exc:
            raise NativeMultipartError("native_upload_identity_invalid") from exc
        if not isinstance(payload, dict):
            raise NativeMultipartError("native_upload_identity_invalid")
        self._payload = payload

    def handle(self) -> NativeMultipartHandle:
        try:
            return NativeMultipartHandle(
                key=str(self._payload["key"]),
                upload_id=str(self._payload["upload_id"]),
                ownership_token=str(self._payload["ownership_token"]),
            )
        except KeyError as exc:
            raise NativeMultipartError("native_upload_identity_invalid") from exc

    def completion_receipt(self) -> CreationReceipt | None:
        completion = self._payload.get("completion_receipt")
        return CreationReceipt(**completion) if isinstance(completion, dict) else None

    def with_completion(self, receipt: CreationReceipt) -> str | None:
        payload = self._payload | {"completion_receipt": asdict(receipt)}
        return encrypt_secret(json.dumps(payload, separators=(",", ":")))


def completion_receipt(upload: ArtifactUploadSession) -> CreationReceipt | None:
    """Read the protected, positively acknowledged native object identity."""
    if not upload.protected_native_id:
        return None
    return NativeUploadIdentity(upload).completion_receipt()


def relocate_completion(
    upload: ArtifactUploadSession, receipt: CreationReceipt
) -> None:
    """Move an already completed staging object in an atomic Vault activation."""
    upload.protected_native_id = NativeUploadIdentity(upload).with_completion(receipt)
