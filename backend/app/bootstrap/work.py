"""Compose background work for this process: catalog, engine, heartbeat.

Every process (the API, a worker, the unified image) builds the same catalog,
binds one engine, and heartbeats. What differs by role is which lanes it
listens to:

- ``all`` (unified image) and ``api`` with ``VAULT_API_RUNS_JOBS=true``
  listen to every lane;
- ``api`` with ``VAULT_API_RUNS_JOBS=false`` listens to none: it only records
  intent and nudges, and a worker executes;
- ``worker`` listens to every lane.

Every role can *submit* (nudge) work. The reconciler tick is a DBOS scheduled
workflow; its firing is unique across processes, so no role is special.
"""

from __future__ import annotations

import contextvars
import os
import threading
from collections.abc import Callable
from dataclasses import dataclass

from app.core.config import ProcessRole, settings
from app.core.logging import get_logger
from app.db.models import LaneName
from app.modules.work import catalog as catalog_module
from app.modules.work import executors, fences
from app.modules.work.catalog import WorkCatalog
from app.modules.work.contracts import JobDefinition, JobEngine

logger = get_logger(__name__)

_HEARTBEAT_STOP_SECONDS = 5.0


def definitions() -> list[JobDefinition]:
    """Every job definition, collected from the module that owns its work."""
    from app.bootstrap.optional_features import (
        inference_available,
        similarity_available,
    )
    from app.bootstrap.telegram import photograph
    from app.modules.administration import audit_jobs
    from app.modules.analytics import insight_jobs, telemetry_jobs, thermal_jobs
    from app.modules.analytics import jobs as analytics_jobs
    from app.modules.backups import gc_jobs
    from app.modules.backups import jobs as backup_jobs
    from app.modules.derivatives import jobs as derivative_jobs
    from app.modules.identity import jobs as identity_jobs
    from app.modules.ingestion import jobs as ingest_jobs
    from app.modules.ingestion.artifact_uploads import handoff
    from app.modules.ingestion.inbox import jobs as inbox_jobs
    from app.modules.ingestion.library_transfer import jobs as library_transfer_jobs
    from app.modules.library.multipart_export import jobs as export_jobs
    from app.modules.notifications import notifications
    from app.modules.printing import (
        attempt_backfill,
        estimated_consumption,
        finish_photos,
        print_photos,
        slicer_queue,
        timelapses,
    )
    from app.modules.printing import jobs as printing_jobs
    from app.modules.printing.discovery import jobs as discovery_jobs
    from app.modules.printing.energy import jobs as energy_jobs
    from app.modules.printing.expenses import jobs as settlement_jobs
    from app.modules.printing.failure_alerts import jobs as failure_alert_jobs
    from app.modules.sharing import jobs as sharing_jobs
    from app.modules.slicing import jobs as slicing_jobs
    from app.modules.sources import external_library
    from app.modules.storage import jobs as storage_jobs
    from app.modules.telegram import messages
    from app.modules.work import housekeeping

    optional: list[JobDefinition] = []
    if similarity_available():
        # An installation may ship without the similarity package at all, so
        # it is imported only once it is known to be present.
        from app.modules.similarity import jobs as similarity_jobs

        optional.extend(similarity_jobs.definitions())
    if inference_available():
        # AI Search: projection, indexing, captions, expansion, model downloads.
        from app.modules.inference import jobs as inference_jobs
        from app.modules.search import jobs as search_jobs

        optional.extend(search_jobs.definitions())
        optional.extend(inference_jobs.definitions())
    return [
        housekeeping.definition(),
        *ingest_jobs.definitions(),
        *handoff.definitions(),
        *library_transfer_jobs.definitions(),
        *inbox_jobs.definitions(),
        *derivative_jobs.definitions(),
        *optional,
        *external_library.definitions(),
        *backup_jobs.definitions(),
        *gc_jobs.definitions(),
        *audit_jobs.definitions(),
        analytics_jobs.definition(),
        insight_jobs.definition(),
        telemetry_jobs.definition(),
        thermal_jobs.definition(),
        *storage_jobs.definitions(),
        *export_jobs.definitions(),
        *notifications.definitions(
            print_photos.read_original, photograph, messages.notice
        ),
        *printing_jobs.definitions(),
        slicer_queue.definition(),
        settlement_jobs.definition(),
        *energy_jobs.definitions(),
        *discovery_jobs.definitions(),
        *failure_alert_jobs.definitions(),
        attempt_backfill.definition(),
        finish_photos.definition(),
        timelapses.definition(),
        estimated_consumption.definition(),
        *identity_jobs.definitions(),
        *sharing_jobs.definitions(),
        *slicing_jobs.definitions(),
    ]


def build_catalog() -> WorkCatalog:
    from app.db.session import get_session_factory

    catalog = WorkCatalog(definitions())
    with get_session_factory().scoped_session() as session:
        catalog.apply_overrides(session)
    return catalog


def listen_lanes() -> list[LaneName] | None:
    """The lanes this process executes; ``None`` means every lane."""
    if settings.process_role is ProcessRole.API and not settings.api_runs_jobs:
        return []
    return None


def validate_topology() -> None:
    """Refuse a split topology the configured stores cannot support.

    A worker, or an API that does not run jobs, shares work with another
    process. That needs a database every process can reach concurrently
    (PostgreSQL) and disk every process can reach, declared with
    ``VAULT_SHARED_STORAGE=true``: uploads are staged on local disk whatever
    the storage backend, and the worker that commits one reads the bytes the
    API staged. With local storage the same volume also holds the vault and
    thumbnails.
    """
    from sqlalchemy.engine import make_url

    from app.modules.analytics.configuration import (
        AnalyticsUnavailableReason,
        analytics_configuration,
    )

    config = analytics_configuration()
    if config is AnalyticsUnavailableReason.LEGACY_CONFIGURATION:
        logger.warning(
            "Analytics paused because VAULT_ANALYTICS_URL names a retired engine. "
            "See UPGRADE.md for preserving telemetry before switching to DuckDB."
        )
    elif config is AnalyticsUnavailableReason.UNSUPPORTED_TOPOLOGY:
        logger.warning(
            "Embedded DuckDB analytics requires one unified PrintStash process. "
            "This process will run with analytics disabled."
        )
    elif config is AnalyticsUnavailableReason.UNSUPPORTED_CPU:
        logger.warning(
            "Analytics paused because this CPU lacks x86-64-v3 (AVX2, BMI2, FMA) "
            "and no baseline DuckDB build is installed. The PrintStash amd64 "
            "image selects its baseline build automatically."
        )

    role = settings.process_role
    split = listen_lanes() == [] or role is ProcessRole.WORKER
    if not split:
        return
    backend = make_url(settings.db_url).get_backend_name()
    if backend != "postgresql":
        raise RuntimeError(
            f"VAULT_PROCESS_ROLE={role} splits work across processes and requires "
            "PostgreSQL (VAULT_DB_URL); SQLite supports the unified and api roles"
        )
    if not settings.shared_storage:
        local_storage = str(settings.storage_backend) in {"", "local"}
        mounted = "vault, thumbnails and staging" if local_storage else "staging"
        raise RuntimeError(
            f"a split topology requires the {mounted} directories on one volume "
            "mounted by every process; declare it with VAULT_SHARED_STORAGE=true"
        )


def build_engine(catalog: WorkCatalog) -> JobEngine:
    from app.runtime.engine.dbos_engine import DbosJobEngine, system_database_url

    url, schema = system_database_url(settings.db_url)
    return DbosJobEngine(
        catalog,
        system_database_url=url,
        schema=schema,
        executor_id=executors.executor_id(),
    )


@dataclass
class WorkRuntime:
    engine: JobEngine
    catalog: WorkCatalog
    stop: threading.Event
    heartbeat: threading.Thread | None = None


_runtime: WorkRuntime | None = None
# How ``start`` was called by a process that held its work at startup,
# because an interrupted restore's maintenance still governed.
_held: dict | None = None
_held_lock = threading.Lock()


def _heartbeat_loop(
    stop: threading.Event,
    lanes: list[LaneName],
    on_heartbeat: Callable[[], None] | None = None,
) -> None:
    """Renew this executor's row and fences until the process stops."""
    from app.db.session import get_session_factory
    from app.modules.storage.capacity import CapacityManager
    from app.runtime.maintenance import active_mutations

    interval = max(1, settings.fence_heartbeat_seconds)
    while not stop.wait(interval):
        try:
            renewed = executors.heartbeat(active_mutations=active_mutations())
            if not renewed and not stop.is_set():
                # A restore can replace the table with a snapshot that never
                # held this process. Other processes rerun the work of an
                # executor with no row, so a live one registers again.
                executors.register(role=settings.process_role, lanes=lanes)
            fences.heartbeat(executors.executor_id())
            # The burst that raised this process's capacity lease has passed
            # by the next beat: hand back what it no longer holds.
            CapacityManager(get_session_factory()).trim_lease()
            if on_heartbeat is not None:
                on_heartbeat()
        except Exception:  # noqa: BLE001 - the next beat retries
            logger.warning("work heartbeat failed")


def start(
    *,
    engine: JobEngine | None = None,
    catalog: WorkCatalog | None = None,
    publisher=None,
    sole_api: bool = False,
    on_heartbeat: Callable[[], None] | None = None,
) -> WorkRuntime:
    """Bind and launch this process's engine, then reconcile everything once.

    ``publisher`` is where Job and derivative notices go (the API's event
    bus, or a worker's NOTIFY publisher); ``None`` publishes nothing.
    ``sole_api`` says this process holds the exclusive API lock, so any earlier
    API process is dead and its work is rerun now rather than after the
    stale window.
    """
    global _runtime
    from app.modules.printing.history_wait import mark_all_unread
    from app.modules.work import events
    from app.modules.work.jobs import jobs

    validate_topology()
    catalog = catalog or build_catalog()
    engine = engine or build_engine(catalog)
    lanes = listen_lanes()
    events.bind(publisher)
    jobs.clear_listeners()
    jobs.subscribe(events.job_changed)
    catalog_module.bind(engine, catalog)
    # Registered before launching: other processes treat an execution whose
    # executor has no live row as stranded, and the engine dequeues at launch.
    executors.register(
        role=settings.process_role,
        lanes=list(catalog.lanes) if lanes is None else lanes,
    )
    mark_all_unread()
    engine.launch(listen_lanes=lanes)
    if sole_api:
        retired = executors.retire_predecessors()
        if retired:
            logger.warning("rerunning the work of %d previous API process(es)", retired)
    from app.modules.work.reconciler import (
        sweep_foreign_versions,
        sweep_lost_work,
    )
    from app.modules.work.submission import forget_queued_passes, nudge_all

    swept = sweep_foreign_versions()
    if swept:
        logger.warning(
            "cancelled %d execution(s) of another application version", swept
        )
    # Passes a dead process was running hold the global reconcile lane; the
    # startup reconcile below could not start without freeing them.
    sweep_lost_work()
    # Queued-pass marks may belong to passes a dead process (or the sweep
    # above) will never run; without this the startup reconcile below would
    # be suppressed until their grace expires.
    forget_queued_passes()
    nudge_all()
    stop = threading.Event()
    # In this process's context, so it heartbeats through the same session
    # factory the rest of startup used.
    heartbeat = threading.Thread(
        target=contextvars.copy_context().run,
        args=(
            _heartbeat_loop,
            stop,
            list(catalog.lanes) if lanes is None else lanes,
            on_heartbeat,
        ),
        name="work-heartbeat",
        daemon=True,
    )
    heartbeat.start()
    _runtime = WorkRuntime(
        engine=engine, catalog=catalog, stop=stop, heartbeat=heartbeat
    )
    logger.info(
        "background work started role=%s executor=%s lanes=%s pid=%s",
        settings.process_role,
        executors.executor_id(),
        "all" if lanes is None else ",".join(lanes) or "none",
        os.getpid(),
    )
    return _runtime


def hold(**start_kwargs) -> None:
    """Defer ``start`` until an interrupted restore no longer governs.

    Nothing restarts the process when recovery resolves the restore, so
    whatever resolves it calls ``release_held``.
    """
    global _held
    with _held_lock:
        _held = start_kwargs


def release_held() -> bool:
    """Start the work this process held, once no restore governs it.

    Returns whether it started now. Harmless when nothing is held, when the
    work already runs, or while a restore still holds maintenance.
    """
    global _held
    from app.runtime.maintenance import restore_in_progress

    with _held_lock:
        if _held is None or _runtime is not None or restore_in_progress():
            return False
        start_kwargs, _held = _held, None
        try:
            start(**start_kwargs)
        except Exception:  # noqa: BLE001 - the resolved restore stands; retry later
            _held = start_kwargs
            logger.exception("held background work failed to start")
            return False
    logger.info("background work started after restore recovery")
    return True


def stop() -> None:
    """Stop heartbeating, shut the engine down, and forget this executor."""
    global _runtime, _held
    runtime = _runtime
    _runtime = None
    with _held_lock:
        _held = None
    if runtime is None:
        return
    runtime.stop.set()
    if runtime.heartbeat is not None:
        runtime.heartbeat.join(timeout=_HEARTBEAT_STOP_SECONDS)
    try:
        runtime.engine.shutdown()
    finally:
        from app.modules.work import events
        from app.modules.work.jobs import jobs

        catalog_module.bind(None, None)
        events.bind(None)
        jobs.clear_listeners()
        from app.modules.work import async_steps

        async_steps.stop()
        try:
            for name in fences.held_by(executors.executor_id()):
                fences.release(name, holder=executors.executor_id())
            executors.deregister()
        except Exception:  # noqa: BLE001 - expiry settles what shutdown could not
            logger.warning("executor cleanup failed at shutdown")


def after_restore() -> None:
    """The database was replaced: discard engine state and reconcile afresh.

    The engine's executions described Jobs of the database that no longer
    exists. Its state is discarded, the engine relaunched, and every
    definition reconciled, which resubmits whatever the restored database
    says is still owed. Jobs a restore supersedes are settled first, whether
    or not this process runs an engine: that is a fact about the database.
    A process that held its work behind an interrupted restore starts it
    now, on the restored database.
    """
    from app.modules.printing.history_wait import mark_all_unread
    from app.modules.work.service import supersede_restored
    from app.modules.work.submission import forget_queued_passes, nudge_all

    superseded = supersede_restored()
    if superseded:
        logger.info("cancelled %d Job(s) a restore superseded", superseded)
    runtime = _runtime
    if runtime is None:
        release_held()
        return
    runtime.engine.reset()
    catalog_module.bind(runtime.engine, runtime.catalog)
    lanes = listen_lanes()
    # The restored database may not hold this executor's row; register it
    # before the relaunched engine dequeues anything.
    executors.register(
        role=settings.process_role,
        lanes=list(runtime.catalog.lanes) if lanes is None else lanes,
    )
    mark_all_unread()
    runtime.engine.launch(listen_lanes=lanes)
    # The snapshot's "a pass is already queued" marks belong to the engine of
    # the process that took it; the reset engine will never run those passes.
    forget_queued_passes()
    nudge_all()


def current() -> WorkRuntime | None:
    return _runtime
