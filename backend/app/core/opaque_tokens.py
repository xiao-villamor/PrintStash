"""Stable lookup digests for issued tokens and pairing credentials."""

import hashlib
import hmac


def token_digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def credential_matches(value: str, credential_hash: str) -> bool:
    """Constant-time comparison used by the browser-device authentication seam."""
    return hmac.compare_digest(token_digest(value), credential_hash)
