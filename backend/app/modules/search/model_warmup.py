"""Warm active local exports without extending interactive query deadlines."""

import json
import threading
from collections import OrderedDict

from printstash_core.inference import EmbeddingError, EmbeddingSpace, InferenceContext
from sqlmodel import col, select

from app.core.config import settings
from app.db.models import EmbeddingSpace as StoredSpace
from app.db.models import IndexGeneration
from app.modules.inference import model_cache
from app.modules.inference.local import LocalEmbeddingProvider
from app.modules.inference.warmup import requests
from app.modules.search.configuration import settings as search_settings


class ModelWarmup:
    def __init__(self, sessions, *, provider_factory=LocalEmbeddingProvider):
        self.sessions, self.provider_factory = sessions, provider_factory
        self.stopped = threading.Event()
        self._attempted: OrderedDict[str, None] = OrderedDict()

    def enabled(self) -> bool:
        if self.stopped.is_set():
            return False
        with self.sessions.scoped_session() as session:
            config = search_settings(session)
            return config.enabled and config.local_models_enabled

    def stop(self):
        self.stopped.set()
        requests.clear()
        requests.wake()

    def work_one(self) -> bool:
        if not self.enabled():
            requests.clear()
            return False
        with self.sessions.scoped_session() as session:
            rows = session.exec(
                select(StoredSpace)
                .join(
                    IndexGeneration,
                    col(IndexGeneration.space_id) == col(StoredSpace.id),
                )
                .where(
                    IndexGeneration.state == "active",
                    StoredSpace.provider == "onnx_cpu",
                    col(StoredSpace.profile).in_(
                        ("semantic_text", "thumbnail", "multiview", "point_cloud")
                    ),
                )
                .order_by(
                    col(StoredSpace.profile) != "semantic_text", col(IndexGeneration.id)
                )
                .limit(4)
            ).all()
            models = {}
            for row in rows:
                try:
                    model = model_cache.for_space(
                        EmbeddingSpace(**json.loads(row.config_json))
                    )
                except EmbeddingError, ValueError, TypeError:
                    continue
                models.setdefault(model.id, model)
        requested = requests.take()
        # The resident pool holds two exports. Preload the default text model
        # first, then one other; additional profiles warm on actual demand.
        identity = (
            requested
            if requested in models
            else next(
                (
                    identity
                    for identity in list(models)[:2]
                    if identity not in self._attempted
                ),
                None,
            )
        )
        if identity is None:
            return False
        self._attempted[identity] = None
        self._attempted.move_to_end(identity)
        while len(self._attempted) > 64:
            self._attempted.popitem(last=False)
        model = models[identity]
        try:
            provider = self.provider_factory(
                self.sessions,
                model.directory,
                model.manifest.model_key,
                settings.embedding_onnx_threads,
            )
            if not provider.is_warm:
                provider.validate(
                    context=InferenceContext.bounded(
                        120, priority="background", cancelled=lambda: not self.enabled()
                    )
                )
        except EmbeddingError:
            # Queries remain lexical; a later demand can retry the local cache.
            pass
        return True


class WarmupSupervisor:
    """Keeps this process's query models warm; stops with the process.

    Not background work: a warm model is memory in *this* process's worker
    pool, so a Job running wherever the engine placed it would warm the wrong
    process. It honours restore admission like a mutation, and yields on stop.
    """

    def __init__(
        self,
        sessions,
        *,
        idle_seconds: float = 1.0,
        max_idle_seconds: float = 60.0,
    ):
        self.warmup = ModelWarmup(sessions)
        self.idle_seconds = idle_seconds
        self.max_idle_seconds = max_idle_seconds
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        import contextvars

        self._thread = threading.Thread(
            target=contextvars.copy_context().run,
            args=(self._run,),
            name="model-warmup",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self.warmup.stop()
        if self._thread is not None:
            self._thread.join(timeout=10)
            self._thread = None

    def _unit(self) -> bool:
        from app.runtime.maintenance import (
            begin_mutating_operation,
            end_mutating_operation,
        )

        if not begin_mutating_operation():
            return False
        try:
            return self.warmup.work_one()
        finally:
            end_mutating_operation()

    def _run(self) -> None:
        from app.core.logging import get_logger

        logger = get_logger(__name__)
        # Each idle look reads the search settings. With nothing to warm the
        # look backs off, and a query asking for its model wakes it at once.
        idle = self.idle_seconds
        while not self.warmup.stopped.is_set():
            worked = False
            try:
                worked = self._unit()
            except Exception:  # noqa: BLE001 - warm-up is best effort
                logger.warning("Local model warm-up deferred")
            if worked:
                idle = self.idle_seconds
            elif requests.wait(idle):
                idle = self.idle_seconds
            else:
                idle = min(idle * 2, self.max_idle_seconds)
