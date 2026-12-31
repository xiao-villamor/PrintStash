"""Shared test fixtures: in-memory SQLite, FastAPI TestClient, DB session."""

from __future__ import annotations

import atexit
import logging
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path
from types import ModuleType
from typing import Any, Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.pool import NullPool, StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from tests._storage_root import isolate_settings, owned_storage_root

_COLLECTION_OUTPUT = sys.stdout

# Settings() (app.core.config) reads VAULT_* env vars once at import time, so
# the suite's data root must land before that import. Every app path derives
# from it, so the suite owns its whole layout: a developer shell's own root or
# per-directory override would otherwise point tests at real data. Without it
# the frozen default is the container path /data, which a non-root process
# can't create. `_data/` is gitignored, so this needs no cleanup.
_TEST_STORAGE_ROOT = owned_storage_root(Path(__file__).parent / "_data", os.environ)
isolate_settings(os.environ, _TEST_STORAGE_ROOT)
for _directory in ("files", "thumbs", "staging", "backups", "db"):
    (_TEST_STORAGE_ROOT / _directory).mkdir(parents=True, exist_ok=True)

from app.core.config import _overlay, settings  # noqa: E402
from app.db.session import (  # noqa: E402
    SQLiteSessionFactory,
    _set_sqlite_pragmas,
    get_session_factory,
    override_session_factory,
)
from app.modules.printing.printer_hub import PrinterHub  # noqa: E402
from tests import (  # noqa: E402
    _column_lengths,
    _password_cost,
    _sqlite_durability,
    containers,
)
from tests._bounds import (  # noqa: E402
    bounded_websocket_receive as bounded_websocket_receive,
)
from tests._bounds import (  # noqa: E402
    pytest_runtest_teardown as pytest_runtest_teardown,
)
from tests._scratch_capacity import preflight_scratch  # noqa: E402
from tests._statements import StatementLog  # noqa: E402
from tests._workers import (  # noqa: E402
    pytest_xdist_auto_num_workers as pytest_xdist_auto_num_workers,
)
from tests._writer_collisions import COLLISIONS  # noqa: E402
from tests.fixtures.native_extension import (  # noqa: E402
    native_extension_dir as native_extension_dir,
)

pytest_plugins = ("tests._critical",)

_TIER_MARKERS = {"contract": "contract", "e2e": "e2e"}
_RESOURCE_DIRS = {"postgres": "postgres"}
# Each resource marker names the service it needs. Containers are the only path
# and their absence is an error rather than a skip — see `tests/containers.py`.
_RESOURCES = {
    "bgcode": "official libbgcode build",
    "postgres": containers.POSTGRES_RESOURCE,
    "remote_storage": "Nextcloud WebDAV and OpenSSH/SFTP",
    "s3": containers.S3_RESOURCE,
}


def restore_inline_foreign_key_rendering() -> None:
    """Clear dialect-specific DDL state from the shared model metadata."""
    for table in SQLModel.metadata.tables.values():
        for constraint in table.foreign_key_constraints:
            constraint._create_rule = None  # noqa: SLF001 - see fixture docstring


@pytest.fixture(autouse=True)
def _isolate_inline_foreign_key_rendering() -> Iterator[None]:
    """Keep dialect-specific DDL compilation from leaking between test bodies.

    PostgreSQL ``create_all`` marks the foreign keys involved in the
    files/models cycle for separate ALTER emission by mutating the shared
    ``SQLModel.metadata``. SQLite cannot emit those ALTER statements, so a
    later test would otherwise create a database without the eight affected
    foreign keys. This must be suite-wide because mock PostgreSQL engines and
    future DDL tests can trigger the same SQLAlchemy mutation outside the
    container-backed PostgreSQL directory. Restore both before and after the
    body: a module-scoped fixture can mutate metadata in its finalizer, after
    the previous function-scoped cleanup has already run.
    """
    restore_inline_foreign_key_rendering()
    yield
    restore_inline_foreign_key_rendering()


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Mark the tiers that have their own lane.

    The tier of a test is the directory it lives in, so the marker is derived from the
    path — never from the filename. ``unit`` and ``integration`` get no marker at all:
    the ``fast`` lane selects them by path, which is exact, whereas a name-shaped
    heuristic (``*_integration.py``, ``"migration" in name``) silently mis-tiered any
    file that did not happen to match.

    This runs before pytest's own ``-m``/``-k``/``--deselect`` handling, which is
    what lets ``-m postgres`` select a test that gets its marker from the
    ``postgres`` directory rather than a ``pytestmark``.
    """
    for item in items:
        parts = Path(str(item.path)).parts
        for directory, marker in {**_TIER_MARKERS, **_RESOURCE_DIRS}.items():
            if directory in parts:
                item.add_marker(getattr(pytest.mark, marker))


def pytest_collection_finish(session: pytest.Session) -> None:
    """Refuse to run without a service that a selected test needs.

    ``postgres``, ``s3``, ``remote_storage`` and ``bgcode`` are *resource* markers,
    not tiers: they gate a subset inside a tier and get their service from a
    container. If a selected test carries one and Docker is not running, the
    **session stops here** rather than skipping — a green run with those tests
    quietly absent verified none of what it claimed. Checking at collection means
    the failure arrives before any test runs, naming the prerequisite once instead
    of twenty-one times.

    Two details decide what "selected" means. This hook runs after every
    ``pytest_collection_modifyitems``, so ``session.items`` no longer holds what
    ``-m``, ``-k`` or ``--deselect`` removed. And it asks for real markers:
    ``item.keywords`` also holds parameter ids, so an unmarked case with the id
    ``[postgres]`` used to demand a daemon from the ``fast`` lane.

    Nothing runs under ``--collect-only``, and a collection error or an earlier stop
    is the failure to report, so none of those is replaced by this one. Under
    xdist every worker stops on its own and only ``shouldstop`` reaches the
    controller; without it the reason is lost behind an error of the controller's
    own ("Unexpectedly no active workers available", or an INTERNALERROR for the
    test it had handed to a worker that was already leaving).
    """
    if session.config.option.collectonly or session.testsfailed or session.shouldstop:
        return
    for marker, resource in sorted(_RESOURCES.items()):
        if any(item.get_closest_marker(marker) is not None for item in session.items):
            try:
                containers.require_docker(resource)
            except pytest.exit.Exception as stop:
                session.shouldstop = stop.msg
                raise


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """Stop any container this session started, once."""
    containers.shutdown_containers()


def pytest_unconfigure() -> None:
    """Keep shutdown diagnostics on the live stream when pytest retires capture."""
    for handler in logging.getLogger().handlers:
        if (
            isinstance(handler, logging.StreamHandler)
            and handler.stream is _COLLECTION_OUTPUT
        ):
            handler.stream = sys.stdout


# The dev shell exports a short VAULT_JWT_SECRET (e.g. "dev-jwt-secret", 14 bytes),
# which PyJWT flags with InsecureKeyLengthWarning on every token encode/decode —
# hundreds of them across the auth-heavy suite. Force a >=32-byte secret for the
# whole run at the frozen layer (the effective fallback when no overlay is set),
# so the suite runs clean regardless of the ambient value. Individual JWT tests
# still monkeypatch this per-case; they revert to this compliant baseline.
settings._frozen.jwt_secret = "printstash-test-jwt-secret-0123456789abcdef"  # 43 bytes

TEST_DATA_DIR = Path(__file__).parent / "fixtures"
TEST_DATA_DIR.mkdir(exist_ok=True)

# SQLite ignores VARCHAR lengths and PostgreSQL enforces them (#633). Every
# SQLite engine in the run refuses a write PostgreSQL would reject.
_column_lengths.install()
_sqlite_durability.install()
_password_cost.install()
COLLISIONS.install()

TEST_DB_URL = "sqlite:///:memory:"
_test_engine = create_engine(
    TEST_DB_URL,
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)

# Same per-connection pragmas the app installs (notably foreign_keys=ON), so a
# delete path that violates a constraint fails here rather than in production.
event.listen(_test_engine, "connect", _set_sqlite_pragmas)

_test_factory = SQLiteSessionFactory(_test_engine)

# A handful of contract tests (contract/modules/printing/test_prusalink.py,
# test_octoprint.py, test_printer_hub.py) run the *real*
# PrinterHub polling loop against a real mock HTTP server: it does its DB
# writes via asyncio.to_thread worker threads, genuinely concurrently with
# the test's own main-thread session reads. StaticPool hands every session
# the *same* one DBAPI connection (the only way sessions can share data on a
# bare ``:memory:`` DB), but SQLite allows only one transaction per
# connection — two truly concurrent threads fighting over it can interleave/
# abort each other's transactions, which surfaced as those tests occasionally
# reading a stale, pre-terminal job state after the terminal write had
# already committed. A private SQLite file in WAL mode lets every session open
# its *own* real connection (safe, standard concurrent SQLite, as in
# production), and a writer that finds the database busy waits out
# ``busy_timeout``. An in-memory ``cache=shared`` database was used before: its
# table locks do not honour ``busy_timeout``, so a hub thread writing while the
# test read failed at once with "database table is locked" whenever the suite
# ran under load. Those files opt into it (see their local
# ``_use_threaded_db`` autouse fixture) instead of it being the suite-wide
# default, since NullPool's real per-checkout connections add contention
# under the full suite's much higher, non-threaded concurrency.
_threaded_db_dir = Path(tempfile.mkdtemp(prefix="printstash-threaded-test-"))
atexit.register(shutil.rmtree, _threaded_db_dir, ignore_errors=True)
THREADED_DB_URL = f"sqlite:///{_threaded_db_dir / 'printstash_threaded_test'}.sqlite"
_threaded_engine = create_engine(
    THREADED_DB_URL,
    connect_args={"check_same_thread": False},
    poolclass=NullPool,
)
event.listen(_threaded_engine, "connect", _set_sqlite_pragmas)
_threaded_factory = SQLiteSessionFactory(_threaded_engine)


def _init_test_db(engine: Engine) -> None:
    import app.db.models  # noqa: F401 — register all tables

    SQLModel.metadata.create_all(engine)


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config: pytest.Config) -> None:
    preflight_scratch(config)
    _init_test_db(_test_engine)
    _init_test_db(_threaded_engine)


def _all_table_names() -> list[str]:
    """Every mapped table, so a new model cannot silently escape the wipe.

    This used to be a hand-maintained list. ``audit_logs`` was missing from it, and
    because ``AuditLog.user_id`` is a plain (non-cascading) FK, audit rows survived the
    wipe and pinned recycled user ids: the next test that hard-deleted a user got
    ``sqlite3.IntegrityError: FOREIGN KEY constraint failed``, from a row it never
    created. Deriving the list from the metadata makes that class of leak impossible.
    """
    import app.db.models  # noqa: F401 — registers every table on SQLModel.metadata

    # Insertion order, not `sorted_tables`: the `files` <-> `models` cycle makes a
    # topological sort impossible, and SQLAlchemy responds by warning and giving up
    # on the ordering as a whole rather than only on those two. So there is no
    # dependency order to delete in, which is why `_truncate_all` suspends
    # enforcement for the wipe instead of trying to order around it.
    return list(SQLModel.metadata.tables)


def _tables_with_rows(connection: Connection) -> list[str]:
    """The tables a test left something in: a handful, out of almost two hundred.

    One question costs less than one ``DELETE`` per table, and every test asks it.
    The reset repeats it: a deleted row fires the same triggers as a real purge, and
    some of them write to a table already emptied.
    """
    probes = " UNION ALL ".join(
        f"SELECT '{table}' WHERE EXISTS (SELECT 1 FROM {table})"
        for table in _all_table_names()
    )
    return list(connection.exec_driver_sql(probes).scalars())


def _truncate_all(engine: Engine = _test_engine) -> None:
    """Wipe every table between tests, leaving foreign keys enforced afterwards.

    Constraints are suspended for the wipe and restored immediately after, which is
    the ordinary shape of a bulk teardown — the same thing `TRUNCATE ... CASCADE`
    does on PostgreSQL and Django's `flush` does everywhere. There is no dependency
    order to delete in instead: the `files` <-> `models` cycle makes a topological
    sort impossible, and one does not exist to be gotten right.

    What matters is that enforcement is live for every *test body*, and for a long
    time it was not. This helper used to issue both pragmas inside `engine.begin()`,
    and SQLite ignores `PRAGMA foreign_keys` while a transaction is open: the `OFF`
    did nothing the author intended and the `ON` restored nothing. Enforcement was
    off from the first test of the session onward, so the suite could not fail on a
    foreign-key violation at all — and `DELETE /api/v1/libraries/{id}`, which returns
    500 on a real installation, passed here. `AUTOCOMMIT` is what makes the pragmas
    take effect; `tests/repo/test_db_parity.py` is what stops this regressing again.
    """
    from app.db.derived_objects import managed_names

    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
        try:
            # Drop owned native roots while their generation rows still identify
            # them. Dropping a virtual table also removes its SQLite shadow tables.
            for name in managed_names(conn):
                if re.fullmatch(r"(?:vec|code)_gen_[1-9][0-9]*", name):
                    conn.exec_driver_sql(f"DROP TABLE {name}")
            while used := _tables_with_rows(conn):
                for table in used:
                    conn.exec_driver_sql(f"DELETE FROM {table}")
        finally:
            conn.exec_driver_sql("PRAGMA foreign_keys=ON")
    # Re-create sentinel rows.
    _ensure_test_sentinels(engine)


def _ensure_test_sentinels(engine: Engine = _test_engine) -> None:
    """Create sentinel rows needed for external print job tests."""
    from app.db.models import (
        SENTINEL_FILE_HASH,
        SENTINEL_MODEL_HASH,
        File,
        FileType,
        Model,
    )
    from app.db.session import ensure_sentinel_version

    with Session(engine) as session:
        sm = session.exec(
            select(Model).where(Model.hash == SENTINEL_MODEL_HASH)
        ).first()
        if sm is None:
            sm = Model(
                name="__external__", slug="__external__", hash=SENTINEL_MODEL_HASH
            )
            session.add(sm)
            session.flush()
        sf = session.exec(select(File).where(File.sha256 == SENTINEL_FILE_HASH)).first()
        if sf is None:
            sf = File(
                model_id=sm.id,
                design_version_id=ensure_sentinel_version(session, sm),
                path="/dev/null",
                original_filename="__external__",
                file_type=FileType.GCODE,
                version=1,
                size_bytes=0,
                sha256=SENTINEL_FILE_HASH,
            )
            session.add(sf)
        session.commit()


def _reset_test_storage() -> None:
    """Keep the shared default test roots isolated between test cases."""
    for root in (
        _TEST_STORAGE_ROOT / "files",
        _TEST_STORAGE_ROOT / "thumbs",
        _TEST_STORAGE_ROOT / "staging",
        _TEST_STORAGE_ROOT / "backups",
    ):
        root.mkdir(parents=True, exist_ok=True)
        for child in root.iterdir():
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child)
            else:
                child.unlink(missing_ok=True)


@pytest.fixture(autouse=True)
def _patch_engine(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """Override the session factory ContextVar to use the in-memory test engine.

    Single override point — replaces the previous double-monkeypatch of
    ``app.db.session.engine`` and ``app.modules.printing.printer_hub.engine``.
    See ADR-0001.
    """
    from app.runtime.compute.discovery import _process_identity

    _process_identity.cache_clear()
    monkeypatch.delenv("PRINTSTASH_COMPUTE_ROOT", raising=False)
    override_session_factory(_test_factory)
    # Query templates contain no rows, but keep their construction lifetime
    # inside each case when a test changes mapper or database configuration.
    from app.modules.library.collection_tree import (
        _label_ancestry,
        _subtree_counts_template,
    )
    from app.modules.library.model_views.projections import _list_related_queries
    from app.modules.library.outliner import (
        _administrator_restore_counts,
        _page_descendants,
    )
    from app.modules.media.three_mf_bounds import forget_bounds
    from app.modules.search.lexical_index import canonical_passage
    from app.modules.similarity.candidates import _endpoint_queries, _evidence_predicate

    canonical_passage.cache_clear()
    _administrator_restore_counts.cache_clear()
    _page_descendants.cache_clear()
    _subtree_counts_template.cache_clear()
    _list_related_queries.cache_clear()
    _label_ancestry.cache_clear()
    _endpoint_queries.cache_clear()
    _evidence_predicate.cache_clear()
    # Bounds are remembered per file identity; a test's tmp_path can reuse one.
    forget_bounds()
    _overlay.clear()
    # The tables are emptied between tests; so is what this process believes
    # it still holds against them.
    from app.modules.storage.capacity import forget_transient_claims

    forget_transient_claims()
    # Held progress belongs to attempts of the test that reported it. Its
    # flusher writes from another thread, and here every thread shares one
    # in-memory connection: a late write would land inside the next test.
    from app.modules.work.runner import forget_held_progress

    forget_held_progress()
    _overlay["db_url"] = TEST_DB_URL
    _overlay["secrets_key"] = "printstash-test-secrets-key"
    _overlay["storage_identity"] = "a" * 64
    _reset_test_storage()
    _truncate_all()
    # Production binds storage during lifespan. Unit tests exercise services
    # directly, so bind the local adapter explicitly after every reset instead
    # of letting get_backend() construct infrastructure on first access.
    from app.modules.storage.storage_backend.local import LocalStorageBackend
    from app.modules.storage.storage_backend.runtime import bind_backend

    for role, root in (("data", settings.data_dir), ("thumb", settings.thumb_dir)):
        (Path(root) / ".printstash-storage-root.json").write_text(
            '{"format":1,"installation":"%s","role":"%s"}' % ("a" * 64, role),
            encoding="utf-8",
        )

    bind_backend(LocalStorageBackend())
    from app.runtime.native_admission import LocalResourcePool
    from app.runtime.native_runtime import bind_pool

    bind_pool(LocalResourcePool(tmp_path_factory.mktemp("native-admission")))
    from app.runtime.inference_resources import bind_pool as bind_inference_pool

    bind_inference_pool(LocalResourcePool(tmp_path_factory.mktemp("inference-models")))
    from app.runtime.preparation_runtime import bind_pools, make_pools

    bind_pools(
        make_pools(
            tmp_path_factory.mktemp("source-preparation"),
            tmp_path_factory.mktemp("source-io"),
        )
    )
    # Drop the process-wide httpx client so a test that drives async egress in
    # its own asyncio.run() loop doesn't inherit one bound to a prior (closed)
    # loop — the cache only rebinds on is_closed, which a closed loop doesn't
    # flip. Dropping the ref (not aclose) avoids touching the dead loop.
    import app.core.http_client as _http_client_mod

    _http_client_mod.reset_for_tests()

    from app.modules.printing import local_names, moonraker

    moonraker.reset_for_tests()
    local_names.forget()

    # Provider clients and host semaphores are process-wide too. A test owns
    # fresh caches; it must not close a previous test's client after that
    # client's event loop has ended. Production shutdown stays unchanged.
    from app.modules.ingestion import capture_provider_transport

    monkeypatch.setattr(capture_provider_transport, "_pooled_clients", {})
    monkeypatch.setattr(capture_provider_transport, "_host_limiters", {})

    from app.runtime import maintenance

    maintenance.reset_for_tests()

    from app.modules.printing.discovery import network as discovery_network

    discovery_network.bind(None)


@pytest.fixture(scope="session")
def work_catalog():
    """Every job definition, built once: the catalog is immutable per process."""
    from app.bootstrap.work import definitions
    from app.modules.work.catalog import WorkCatalog

    return WorkCatalog(definitions())


@pytest.fixture(autouse=True)
def work_engine(work_catalog, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """Bind a fresh deterministic engine for every test, and unbind it after.

    Production code only records intent and nudges; nothing runs until a test
    calls ``work_engine.drain()``. That keeps "a route accepted the work" and
    "the work happened" separate assertions, and makes every run of a job an
    explicit step of the test rather than a race with it. The engine is the
    same port the durable engine implements (``tests/contract/modules/work/test_contracts.py``
    holds both to one contract), so what drains here is what DBOS runs.

    A test that boots the real lifespan gets this engine too: composition asks
    ``build_engine`` for the process's engine. Real DBOS runs in the engine
    contract suite and in the e2e tests that boot the app in a subprocess.
    """
    import app.bootstrap.work as work_bootstrap
    from app.modules.work import catalog as catalog_module
    from app.modules.work import events
    from app.modules.work.executors import reset_executor_id
    from app.modules.work.jobs import jobs
    from app.runtime.engine.inline import InlineJobEngine

    # The catalog is built once, but a lane override replaces its lanes: each
    # test gets its own copy so one test's override never reaches the next.
    monkeypatch.setattr(work_catalog, "lanes", dict(work_catalog.lanes))
    engine = InlineJobEngine(work_catalog)
    engine.launch(listen_lanes=None)
    monkeypatch.setattr(work_bootstrap, "build_engine", lambda _catalog: engine)
    jobs.clear_listeners()
    events.bind(None)
    reset_executor_id()
    catalog_module.bind(engine, work_catalog)
    try:
        yield engine
    finally:
        # A lifespan the test left running (it raised inside the client block)
        # must not leave its heartbeat thread or binding to the next test.
        if work_bootstrap.current() is not None:
            work_bootstrap.stop()
        catalog_module.bind(None, None)
        jobs.clear_listeners()
        events.bind(None)


@pytest.fixture(autouse=True)
def _refuse_writer_collisions() -> Iterator[None]:
    """Fail a test whose application code would lock itself out of SQLite.

    See ``tests/_writer_collisions.py`` for what counts and for the calls still
    known to collide.
    """
    with COLLISIONS.refused():
        yield


@pytest.fixture(autouse=True)
def _isolate_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Run each test from a throwaway dir.

    A few storage tests write bare relative keys (e.g. "already.stl") straight
    through ``LocalStorageBackend``, which resolves them against cwd — without
    this they land in the repo root instead of pytest's tmp dir.
    """
    monkeypatch.chdir(tmp_path)


@pytest.fixture
def local_storage(tmp_path: Path) -> Iterator[Path]:
    """Point every storage directory at a throwaway tree for this test.

    Prefer this over calling `use_local_storage` in a test body: it tears the
    configuration down as well as setting it up. Available in every tier —
    contract and e2e tests need it too.
    """
    from tests._env import clear_local_storage, use_local_storage

    yield use_local_storage(tmp_path)
    clear_local_storage()


@pytest.fixture(params=["unknown", "network"])
def storage_without_file_identity(
    request: pytest.FixtureRequest,
    local_storage: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """Bind local storage the way a volume without stable file identity probes.

    FUSE volumes (Unraid user shares, mergerfs, Docker Desktop's virtiofs)
    probe as `unknown`, NFS and SMB as `network`. On both the adapter reports
    `ObjectIdentity.NONE`, so a creation receipt never matches again and only
    the stored bytes can prove what PrintStash wrote. Real files and SQLite
    stay underneath; only the mount classification is substituted.
    """
    from app.modules.storage.storage_backend import probes
    from app.modules.storage.storage_backend.contracts import ObjectIdentity
    from app.modules.storage.storage_backend.local import LocalStorageBackend
    from app.modules.storage.storage_backend.runtime import (
        bind_backend,
        get_bound_backend,
    )

    previous = get_bound_backend()
    monkeypatch.setattr(probes, "detect_fs_kind", lambda _root: request.param)
    backend = LocalStorageBackend()
    backend.ensure_setup()
    assert backend.capabilities.object_identity is ObjectIdentity.NONE
    bind_backend(backend)
    try:
        yield backend
    finally:
        bind_backend(previous)


@pytest.fixture
def inherited_group_access(monkeypatch: pytest.MonkeyPatch) -> None:
    """Create every new directory the way an inheriting NFSv4 ACL does.

    On a TrueNAS dataset with `aclmode=passthrough`, an inheritable `group@`
    entry on the parent makes `mkdir(path, 0o700)` produce mode 0770: the
    requested mode cannot remove what the ACL grants (#836). `chmod` still
    applies, which is the behavior PrintStash relies on to make it private.
    """
    real_mkdir = os.mkdir

    def mkdir(path, mode=0o777, *, dir_fd=None):
        real_mkdir(path, mode, dir_fd=dir_fd)
        os.chmod(path, 0o770, dir_fd=dir_fd)

    monkeypatch.setattr(os, "mkdir", mkdir)


@pytest.fixture
def backup_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A file-based vault the backup service can read and rewrite as real files.

    In the root conftest rather than `integration/` because the unit backup tests
    need it too — that is why `unit/modules/backups/test_backup.py` was importing the
    fixture out of `integration/modules/backups/backup/test_core.py`, a coupling that made a
    unit test fail to collect whenever the integration file was edited.
    """
    from tests.integration._backup_harness import build_backup_env

    yield from build_backup_env(tmp_path, monkeypatch)


@pytest.fixture
def environment_admin(monkeypatch: pytest.MonkeyPatch):
    """Set ``VAULT_SETUP_ADMIN_*`` the way an install form or environment would.

    In the root conftest because module, startup and e2e tests all need it. It
    patches the environment-time settings rather than the overlay: startup clears
    the overlay before it provisions, exactly as a real restart would.
    """
    from pydantic import SecretStr

    def configure(
        username: str, password: str, email: str = "", mode: str = "environment"
    ) -> None:
        frozen = settings.frozen
        monkeypatch.setattr(frozen, "setup_mode", mode)
        # The overlay wins over frozen settings; clear a mode another fixture set.
        monkeypatch.delitem(_overlay, "setup_mode", raising=False)
        monkeypatch.setattr(frozen, "setup_admin_username", username)
        monkeypatch.setattr(frozen, "setup_admin_password", SecretStr(password))
        monkeypatch.setattr(frozen, "setup_admin_email", email)

    return configure


@pytest.fixture(autouse=True)
def _reset_factory_counters() -> None:
    """Rewind the `tests.factories` sequence counters between tests.

    The builders derive unique slugs, hashes and names from these, and the
    database is wiped per test, so rewinding them makes a generated value depend
    only on the test that asked for it. Without this, `model-1` alone becomes
    `model-97` in a full run, and a failure message stops being reproducible.
    """
    from tests.factories import reset_counters

    reset_counters()


@pytest.fixture
def db_session() -> Iterator[Session]:
    """Yield a fresh session with rollback after each test.

    Goes through the active session factory (not a hardcoded engine) so it
    tracks whatever ``threaded_hub_db`` or similar has swapped in.
    """
    session = get_session_factory().session()
    try:
        yield session
    finally:
        session.rollback()
        session.close()


@pytest.fixture
def db_factory() -> None:
    """Override the session factory ContextVar (alias — set by _patch_engine autouse)."""
    override_session_factory(_test_factory)


@pytest.fixture(autouse=True)
def _keep_held_progress_off_the_shared_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Leave held progress to the attempt's own thread where all share a connection.

    The flusher writes from another thread once an attempt has run for a second. On
    a slow machine that commit ended the savepoint the attempt had open, and the
    result it was settling was lost.
    """
    from app.modules.work import runner

    watch = runner._flusher.watch

    def watch_own_connections(context: runner.ExecutionContext, due: float) -> None:
        if get_session_factory() is not _test_factory:
            watch(context, due)

    monkeypatch.setattr(runner._flusher, "watch", watch_own_connections)


@pytest.fixture
def threaded_hub_db() -> Iterator[None]:
    """Switch the active DB to the shared-cache engine for real cross-thread access.

    For the e2e tests that run PrinterHub's actual polling loop (genuine
    asyncio.to_thread DB writes racing the test's own main-thread reads) —
    see the module docstring above ``_threaded_engine``. Runs *after*
    ``_patch_engine`` (both function-scoped autouse-before-explicit, so
    ``_patch_engine`` wins the ordering) and restores the default factory on
    teardown so later tests are unaffected.
    """
    _truncate_all(_threaded_engine)
    override_session_factory(_threaded_factory)
    try:
        yield
    finally:
        override_session_factory(_test_factory)


@pytest.fixture
def app() -> FastAPI:
    """Return the FastAPI app with in-memory DB, printer hub attached."""
    from app.bootstrap.telegram import build_reader
    from app.main import app as _app
    from app.modules.printing.printer_hub import PrinterHub
    from app.modules.printing.printer_provider import (
        build_provider_registry,
        get_provider_client,
    )
    from app.runtime.realtime import InProcessBus

    registry = build_provider_registry()
    _app.state.printer_provider_registry = registry
    bus = InProcessBus()
    _app.state.event_bus = bus
    hub = PrinterHub(
        bus,
        session_factory=get_session_factory(),
        provider_builder=lambda printer: get_provider_client(
            printer, registry=registry
        ),
    )
    _app.state.printer_hub = hub
    _app.state.telegram_reader = build_reader(_app)
    return _app


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    return TestClient(app)


@pytest.fixture
def hub() -> PrinterHub:
    from tests.fakes.printer_hub import build_hub

    return build_hub()


@pytest.fixture
def auth_headers(db_session: Session) -> dict[str, str]:
    from app.db.models import User
    from app.modules.identity.auth import create_access_token, hash_password

    user = User(
        username="test-writer",
        hashed_password=hash_password("Password123"),
        is_active=True,
        is_superuser=True,
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    token = create_access_token(user.id, user.username, scope="admin")
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def sql_statements() -> StatementLog:
    """What SQL a block executes: ``with sql_statements.recording(): ...``.

    For scaling assertions that hold on any machine: the statement count and
    the largest bound-parameter count must not grow with the data.
    """
    return StatementLog()


@pytest.fixture
def native_3mf(
    native_extension_dir: Path, monkeypatch, without_native_viewer_mesh: None
) -> Iterator[ModuleType]:
    """The native 3MF entry points, for this test and the workers it starts.

    Keep the viewer encoder disabled here. Draining 3MF work probes it and
    would cache the temporary module beyond this fixture's lifetime.

    The canonical and arranged 3MF writers and the slicer project converter load
    from the module built here. Only these tests see it: it leaves ``sys.modules``,
    ``sys.path`` and the workers' ``PYTHONPATH`` with the test, so every other
    test keeps running without it, as the PR lanes' environment does.
    """
    import importlib

    from app.modules.media import arranged_3mf, canonical_3mf, project_conversion
    from tests.fixtures.native_extension import importable

    with importable(monkeypatch, native_extension_dir):
        module = importlib.import_module("printstash_native")
        for entry in (
            arranged_3mf.WRITER,
            canonical_3mf.WRITER,
            project_conversion.CONVERTER,
        ):
            monkeypatch.setattr(entry, "_module", module)
        yield module


@pytest.fixture
def native_viewer_mesh(native_extension_dir: Path, monkeypatch) -> Iterator[ModuleType]:
    """The native viewer mesh encoder, for this test and the workers it starts.

    Like ``native_3mf``, only this test sees the module; every other test runs
    without it, as the PR lanes' environment does, so the viewer mesh group
    applies to no Artifact there.
    """
    import importlib

    from app.modules.media import viewer_mesh
    from tests.fixtures.native_extension import importable

    with importable(monkeypatch, native_extension_dir):
        module = importlib.import_module("printstash_native")
        monkeypatch.setattr(viewer_mesh.ENCODER, "_module", module)
        yield module


@pytest.fixture
def without_native_viewer_mesh(monkeypatch) -> None:
    """This test's process runs without the native viewer mesh encoder."""
    from app.modules.media import viewer_mesh

    monkeypatch.setattr(viewer_mesh.ENCODER, "_module", None)


@pytest.fixture
def without_native_3mf(monkeypatch) -> None:
    """This test's process runs without a compatible native module."""
    from app.modules.media import canonical_3mf, project_conversion

    for entry in (canonical_3mf.WRITER, project_conversion.CONVERTER):
        monkeypatch.setattr(entry, "_module", None)


@pytest.fixture(scope="session")
def bgcode_binary(tmp_path_factory):
    """The exact CLI distributed by Dockerfile, built once for this test session."""
    from tests.bgcode_support import build_converter

    return build_converter(tmp_path_factory.mktemp("official-bgcode"))
