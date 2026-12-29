"""One-time photos the detector downloads by address.

The detector takes an address, not an upload. Each photo waits under an
unguessable token for ``PHOTO_SECONDS`` and is served once. It lives in the
staging directory because the process that takes the photo may be a worker
while the API serves it; a photo is normally gone before it reaches the disk.
"""

import os
import secrets
from dataclasses import dataclass
from pathlib import Path
from time import time

from app.core.config import settings
from app.core.opaque_tokens import token_digest
from app.core.private_directory import open_private_directory

PHOTO_SECONDS = 30
_DIRECTORY = "_failure_photos"
_MEDIA_TYPES = {"image/jpeg": ".jpg", "image/png": ".png"}


@dataclass(frozen=True)
class DetectorPhoto:
    data: bytes
    media_type: str


def _directory() -> Path:
    path = Path(settings.staging_dir) / _DIRECTORY
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.close(open_private_directory(path))
    return path


def _expired(path: Path) -> bool:
    return time() - path.stat().st_mtime > PHOTO_SECONDS


def _discard_abandoned(directory: Path) -> None:
    for path in directory.iterdir():
        try:
            if _expired(path):
                path.unlink()
        except FileNotFoundError:
            continue


def publish(photo: DetectorPhoto) -> str:
    """Offer ``photo`` once and return the token that takes it."""
    directory = _directory()
    _discard_abandoned(directory)
    token = secrets.token_urlsafe(32)
    path = directory / f"{token_digest(token)}{_MEDIA_TYPES[photo.media_type]}"
    path.touch(mode=0o600, exist_ok=False)
    path.write_bytes(photo.data)
    return token


def _claim(path: Path) -> bytes | None:
    """The bytes, for the one caller that removes the file."""
    try:
        expired = _expired(path)
        data = path.read_bytes()
        path.unlink()
    except FileNotFoundError:
        return None
    return None if expired else data


def take(token: str) -> DetectorPhoto | None:
    directory = Path(settings.staging_dir) / _DIRECTORY
    digest = token_digest(token)
    for media_type, extension in _MEDIA_TYPES.items():
        data = _claim(directory / f"{digest}{extension}")
        if data is not None:
            return DetectorPhoto(data, media_type)
    return None


def withdraw(token: str) -> bool:
    """Stop offering a photo. ``True`` when nobody had taken it."""
    return take(token) is not None
