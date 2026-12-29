"""Where a capture came from.

Owns the validation of submitted source URLs and source evidence, and the
publication identity two captures of the same page share.
"""

from __future__ import annotations

import hashlib
import json
from urllib.parse import urlsplit

from printstash_core.imports import (
    CaptureContractError,
    CaptureSource,
    canonicalize_provider_url,
)
from printstash_core.imports.contracts import MAX_MANIFEST_BYTES

from app.core.provider_redaction import redact_url
from app.modules.ingestion import import_resolvers, importer
from app.schemas.inbox import CaptureSourceDraft


def sanitize_source_url(value: str) -> str:
    """The credential-free form of a submitted source URL.

    Userinfo is never a valid source URL credential. The raw URL is checked before
    redaction, so ``https://user:secret@host`` is refused instead of silently
    becoming a different URL.
    """
    try:
        raw_parts = urlsplit(value.strip())
    except (AttributeError, TypeError, ValueError) as exc:
        raise ValueError("url_invalid") from exc
    if raw_parts.username is not None or raw_parts.password is not None:
        raise ValueError("url_invalid")
    sanitized = redact_url(value)
    if sanitized == "[redacted-url]":
        raise ValueError("url_invalid")
    parts = urlsplit(sanitized)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise ValueError("url_invalid")
    return sanitized


def publication_key(url: str) -> str | None:
    identity = import_resolvers.publication_identity(url)
    if identity is None:
        return None
    return hashlib.sha256(f"{identity[0]}:{identity[1]}".encode()).hexdigest()


def _canonical_capture_source_url(
    provider: str, value: str, source_item_id: str | None
) -> str:
    """Canonicalize submitted and captured page evidence identically."""
    try:
        raw = urlsplit(value)
        if raw.username is not None or raw.password is not None:
            raise ValueError("credentials")
        if raw.query or raw.fragment:
            raise ValueError("query_or_fragment")
        return canonicalize_provider_url(provider, value, source_item_id)
    except (CaptureContractError, TypeError, ValueError) as exc:
        raise importer.ImportError_("capture_source_url_not_canonical") from exc


def capture_source_draft(
    value: CaptureSourceDraft | None, source_url: str
) -> CaptureSource | None:
    if value is None:
        return None
    raw = value.model_dump(mode="json")
    encoded = json.dumps(raw, separators=(",", ":")).encode()
    if len(encoded) > MAX_MANIFEST_BYTES:
        raise importer.ImportError_("capture_source_too_large")
    try:
        submitted = _canonical_capture_source_url(
            value.provider, source_url, value.source_item_id
        )
        captured = _canonical_capture_source_url(
            value.provider, value.canonical_url, value.source_item_id
        )
    except (KeyError, TypeError, ValueError, importer.ImportError_) as exc:
        raise importer.ImportError_("capture_source_url_mismatch") from exc
    if submitted != captured:
        raise importer.ImportError_("capture_source_url_mismatch")
    try:
        source = CaptureSource.from_dict(raw)
    except (ValueError, CaptureContractError) as exc:
        raise importer.ImportError_("capture_source_invalid") from exc
    try:
        submitted = _canonical_capture_source_url(
            source.provider, source_url, source.source_item_id
        )
        captured = _canonical_capture_source_url(
            source.provider, raw["canonical_url"], source.source_item_id
        )
    except (KeyError, TypeError) as exc:
        raise importer.ImportError_("capture_source_url_not_canonical") from exc
    if source.canonical_url not in {submitted, captured} or submitted != captured:
        raise importer.ImportError_("capture_source_url_mismatch")
    return source


def parse_capture_source(value: str | None, source_url: str) -> CaptureSource | None:
    """Validate the extension's bounded source object before staging any bytes.

    Browser-upload payloads that predate structured source tags are read as untagged.
    CaptureSource drops query and fragment data, so a URL that carries them, a signed
    one above all, is refused here instead of being silently shortened.
    """
    if value is None:
        return None
    if len(value.encode("utf-8")) > MAX_MANIFEST_BYTES:
        raise importer.ImportError_("capture_source_too_large")
    try:
        raw = json.loads(value)
        if isinstance(raw, dict) and "tags" not in raw:
            raw = {**raw, "tags": []}
        if isinstance(raw, dict):
            raw_provider = raw.get("provider")
            raw_item_id = raw.get("source_item_id")
            raw_url = raw.get("canonical_url")
            if (
                isinstance(raw_provider, str)
                and isinstance(raw_item_id, str)
                and isinstance(raw_url, str)
            ):
                try:
                    submitted = _canonical_capture_source_url(
                        raw_provider, source_url, raw_item_id
                    )
                    captured = _canonical_capture_source_url(
                        raw_provider, raw_url, raw_item_id
                    )
                except (KeyError, TypeError, ValueError, importer.ImportError_) as exc:
                    raise importer.ImportError_("capture_source_url_mismatch") from exc
                if submitted != captured:
                    raise importer.ImportError_("capture_source_url_mismatch")
        source = CaptureSource.from_dict(raw)
    except importer.ImportError_:
        raise
    except (TypeError, ValueError, CaptureContractError) as exc:
        raise importer.ImportError_("capture_source_invalid") from exc
    if source.provider not in {
        "makerworld",
        "makerworld_cn",
        "printables",
        "thingiverse",
        "myminifactory",
        "cults",
        "thangs",
        "crealitycloud",
        "makeronline",
    }:
        raise importer.ImportError_("capture_source_provider_invalid")
    if not isinstance(raw, dict) or not isinstance(raw.get("canonical_url"), str):
        raise importer.ImportError_("capture_source_url_not_canonical")
    try:
        submitted = _canonical_capture_source_url(
            source.provider, source_url, source.source_item_id
        )
        captured = _canonical_capture_source_url(
            source.provider, raw["canonical_url"], source.source_item_id
        )
    except (KeyError, TypeError) as exc:
        raise importer.ImportError_("capture_source_url_not_canonical") from exc
    if source.canonical_url not in {submitted, captured} or submitted != captured:
        raise importer.ImportError_("capture_source_url_mismatch")
    return source
