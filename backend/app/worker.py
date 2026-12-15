"""``python -m app.worker``: a process that executes background Jobs and nothing else.

A worker serves no HTTP and supervises no printer or folder connections; it
binds the vault's configuration and storage, launches the job engine on every
lane, heartbeats, and exits cleanly on SIGTERM/SIGINT. The API owns the schema
and first-run setup: a worker waits until the database is migrated to the
version it was built for, then until setup has given the vault its storage and
identity, so workers can start before or alongside the API. After initial
binding the worker checks the vault revision before mutations. Waiting for
setup keeps the first Job from running with unconfigured defaults (#633).

Split topologies need PostgreSQL and storage every process can reach; see
``docs/deployment.md``.
"""

from __future__ import annotations

import signal
import threading
import time

from app.core.config import ProcessRole, settings
from app.core.logging import get_logger

logger = get_logger("app.worker")

_SCHEMA_WAIT_S = 2.0
_SCHEMA_WAIT_MAX_S = 600.0


def _schema_current() -> bool:
    from app.db.migrate import schema_is_current

    return schema_is_current(settings.db_url)


def wait_for_schema(*, timeout: float = _SCHEMA_WAIT_MAX_S) -> None:
    deadline = time.monotonic() + timeout
    while True:
        try:
            if _schema_current():
                return
        except Exception:  # noqa: BLE001 - the database may still be starting
            logger.info("waiting for the database")
        if time.monotonic() >= deadline:
            raise RuntimeError("database schema not at this build's migration head")
        time.sleep(_SCHEMA_WAIT_S)


def _vault_set_up() -> bool:
    from app.db.models import SystemConfig
    from app.db.session import get_session_factory
    from app.modules.administration.config_repository import is_configured

    with get_session_factory().scoped_session() as session:
        if not is_configured(session):
            return False
        config = session.get(SystemConfig, 1)
        return config is not None and bool(config.storage_identity)


def wait_for_setup(stop: threading.Event) -> bool:
    """Wait until first-run setup finished; False when stopped first.

    Setup waits on a person, so there is no deadline. The schema is current
    by now, so a failure to read is a real error, not a database starting up.
    """
    logged = False
    while not _vault_set_up():
        if not logged:
            logger.info("waiting for first-run setup to finish in the API")
            logged = True
        if stop.wait(_SCHEMA_WAIT_S):
            return False
    return True


def main() -> int:
    if settings.process_role is not ProcessRole.WORKER:
        raise SystemExit("python -m app.worker requires VAULT_PROCESS_ROLE=worker")
    from app.bootstrap import work
    from app.bootstrap.lifecycle import (
        bind_search,
        close_inference,
        prepare_process,
        restore_search,
    )
    from app.runtime.realtime import build_event_bus

    work.validate_topology()
    stop = threading.Event()

    def _signal(signum, _frame) -> None:
        logger.info("worker stopping on signal %s", signum)
        stop.set()

    signal.signal(signal.SIGTERM, _signal)
    signal.signal(signal.SIGINT, _signal)
    wait_for_schema()
    if not wait_for_setup(stop):
        return 0
    prepare_process(owner=False)
    # A worker changes the library too (ingest commits), so what search must
    # re-project is recorded here as well.
    previous_search = bind_search()
    work.start(publisher=build_event_bus(listen=False))
    try:
        stop.wait()
    finally:
        try:
            work.stop()
        finally:
            close_inference()
            restore_search(previous_search)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
