"""Links back to PrintStash in what it sends out."""

from urllib.parse import urlsplit

from app.core.config import settings


def public_link(path: str) -> str | None:
    """``path`` under the configured public address, or ``None`` without a safe one.

    Use only an explicit safe operator URL; never infer a host from requests.
    """
    base = settings.public_url.strip().rstrip("/")
    try:
        parts = urlsplit(base)
        if (
            parts.scheme in {"http", "https"}
            and parts.hostname
            and not (
                parts.username
                or parts.password
                or parts.query
                or parts.fragment
                or any(ord(char) < 32 for char in base)
            )
        ):
            return base + path
    except ValueError:
        pass
    return None


def maintenance_link() -> str:
    path = "/settings?section=maintenance"
    return public_link(path) or path
