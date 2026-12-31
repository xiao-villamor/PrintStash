"""Provider metadata cache."""

from __future__ import annotations

from collections import OrderedDict
from datetime import datetime, timedelta
from threading import Lock
from weakref import WeakValueDictionary

from app.core.time import utcnow
from app.modules.ingestion.capture_provider_connections import ProviderModelMetadata

_PROVIDER_CACHE_MAX = 256
_PROVIDER_CACHE_TTL = timedelta(minutes=5)


class _Generation:
    """Shared only by live lookups for the same provider connection."""

    rotated_at: datetime | None = None


_lock = Lock()
_generations: WeakValueDictionary[tuple[int, str], _Generation] = WeakValueDictionary()
_provider_metadata_cache: OrderedDict[
    tuple[int, str, str], tuple[ProviderModelMetadata, datetime]
] = OrderedDict()


class ProviderMetadataLookup:
    def __init__(self, owner_user_id: int, provider: str, item: str) -> None:
        self._scope = (owner_user_id, provider)
        self._key = (owner_user_id, provider, item)
        with _lock:
            self._generation = _generations.setdefault(self._scope, _Generation())
            entry = _provider_metadata_cache.get(self._key)
            if entry is not None and entry[1] <= utcnow():
                del _provider_metadata_cache[self._key]
                entry = None
            self._entry = entry
            if entry is not None:
                _provider_metadata_cache.move_to_end(self._key)

    @property
    def cached(self) -> ProviderModelMetadata | None:
        return self._entry[0] if self._entry is not None else None

    def discard(self) -> None:
        with _lock:
            if (
                self._entry is not None
                and _provider_metadata_cache.get(self._key) is self._entry
            ):
                del _provider_metadata_cache[self._key]

    def publish(self, metadata: ProviderModelMetadata) -> None:
        with _lock:
            if _generations.get(self._scope) is not self._generation:
                return
            rotated_at = self._generation.rotated_at
            if rotated_at is not None and rotated_at != metadata.connection_updated_at:
                return
            _provider_metadata_cache[self._key] = (
                metadata,
                utcnow() + _PROVIDER_CACHE_TTL,
            )
            _provider_metadata_cache.move_to_end(self._key)
            while len(_provider_metadata_cache) > _PROVIDER_CACHE_MAX:
                _provider_metadata_cache.popitem(last=False)


def invalidate_provider_metadata_cache(
    owner_user_id: int, provider: str, *, rotated_at: datetime | None = None
) -> None:
    """Drop all cached metadata for one user's provider connection."""
    scope = (owner_user_id, provider)
    with _lock:
        if rotated_at is None:
            _generations.pop(scope, None)
        elif generation := _generations.get(scope):
            generation.rotated_at = rotated_at
        for key in tuple(_provider_metadata_cache):
            if key[:2] == scope:
                del _provider_metadata_cache[key]
