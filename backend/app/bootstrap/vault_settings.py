"""Rebuild disposable runtime bindings from the current vault revision."""

from collections.abc import Callable
from threading import Lock

from sqlalchemy import text

from app.core.config import settings
from app.db.session import get_session_factory
from app.modules.administration.runtime_config import apply_overlay, ensure_jwt_secret
from app.modules.storage.storage_backend import generations
from app.modules.storage.storage_backend.contracts import StorageBackend

# xmin changes on every UPDATE, including independently versioned feature edits.
# The two epochs distinguish a replaced database and a storage cutover.
_REVISION = text("""
    SELECT c.xmin::text, (SELECT epoch FROM library_revision WHERE id=1),
           COALESCE((SELECT epoch FROM vault_generations WHERE id=1), '0')
    FROM system_config c WHERE c.id=1
""")


def _storage_key() -> tuple:
    return (
        settings.storage_identity,
        settings.storage_backend,
        settings.storage_provider_config,
        settings.data_dir,
        settings.thumb_dir,
        settings.s3_bucket,
        settings.s3_endpoint_url,
        settings.s3_region,
        settings.s3_root,
        settings.s3_access_key,
        settings.s3_secret_key,
        settings.storage_provider_error,
    )


class VaultSettings:
    """One cache per process. Only composed for shared PostgreSQL deployments."""

    def __init__(self, compose: Callable[[], StorageBackend]):
        self._compose = compose
        self._lock = Lock()
        self._revision: tuple | None = None
        self._storage = _storage_key()

    def refresh(self) -> None:
        factory = get_session_factory()
        with factory.scoped_session() as session:
            if tuple(session.execute(_REVISION).one()) == self._revision:
                return

        # No connection should sit idle while waiting for another refresh or
        # probing remote storage. Other requests may need it to finish draining.
        with self._lock:
            with factory.scoped_session() as session:
                # A request queued behind a newer edit must not undo it.
                revision = tuple(session.execute(_REVISION).one())
                if revision == self._revision:
                    return
                apply_overlay(session)
                ensure_jwt_secret(session, allow_create=False)
            storage = _storage_key()
            epoch = revision[2]
            if storage != self._storage or epoch != generations.current_epoch():
                with generations.activation():
                    generations.publish(self._compose(), epoch)
                self._storage = storage
            self._revision = revision
