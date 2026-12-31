from __future__ import annotations

from contextlib import AbstractContextManager, contextmanager
from contextvars import ContextVar
from importlib.util import find_spec
from typing import AsyncGenerator, Generator, Iterator, Protocol, runtime_checkable

from sqlalchemy import event, inspect
from sqlalchemy.engine import Engine
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlmodel import Session, SQLModel, create_engine, select

from app.core.config import settings
from app.core.logging import get_logger
from app.db.admission import require as require_database_connection_admission
from app.db.integer_range import refuse_unstorable_integers
from app.db.sqlite_writers import coordinate_sqlite_writers
from app.db.text_search import register_sqlite_text_functions
from app.db.url import normalize_async_database_url, normalize_database_url

logger = get_logger(__name__)

# `check_same_thread=False` is required for SQLite + FastAPI (multiple threads).
_normalized_db_url = normalize_database_url(settings.db_url)
_connect_args = (
    {"check_same_thread": False} if _normalized_db_url.startswith("sqlite") else {}
)


def _set_sqlite_pragmas(dbapi_conn, _record) -> None:
    """Per-connection SQLite tuning.

    WAL lets readers proceed while one writer commits (ingestion background
    tasks vs. browse requests); busy_timeout makes concurrent writers queue
    instead of failing immediately with 'database is locked'.
    """
    cursor = dbapi_conn.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    synchronous = str(settings.sqlite_synchronous).upper()
    if synchronous not in {"NORMAL", "FULL"}:
        synchronous = "NORMAL"
    cursor.execute(f"PRAGMA synchronous={synchronous}")
    cursor.execute(f"PRAGMA busy_timeout={int(settings.sqlite_busy_timeout_ms)}")
    cursor.execute("PRAGMA temp_store=MEMORY")
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()
    register_sqlite_text_functions(dbapi_conn)
    if settings.search_native_vectors_enabled:
        from app.db.vector_extensions import load_sqlite_vector_extension

        load_sqlite_vector_extension(dbapi_conn)


def _pool_options(url: str) -> dict[str, int]:
    """Keep SQLite connections instead of rebuilding them under concurrency.

    A new SQLite connection re-reads and parses the whole schema before its
    first statement: about 5 ms of CPU here, against microseconds for a kept
    one. SQLAlchemy's default pool keeps five and discards every connection
    above that on return, so a burst of Job, reconciler and request threads
    (each often holding a nested session) paid that cost on most transactions.
    PostgreSQL keeps the library default: its connections are a server limit.
    """
    if not url.startswith("sqlite"):
        return {}
    return {"pool_size": settings.sqlite_pool_size, "max_overflow": 16}


_engine: Engine = create_engine(
    _normalized_db_url,
    echo=False,
    connect_args=_connect_args,
    **_pool_options(_normalized_db_url),
)

if _normalized_db_url.startswith("sqlite"):
    event.listen(_engine, "connect", _set_sqlite_pragmas)
    coordinate_sqlite_writers(_engine, settings.sqlite_busy_timeout_ms)


class AsyncDatabaseCapabilityError(RuntimeError):
    """Raised when an optional async database capability is not installed."""


def create_async_engine_for_db(db_url: str) -> AsyncEngine:
    async_url = normalize_async_database_url(db_url)
    if async_url.startswith("sqlite+aiosqlite"):
        if find_spec("aiosqlite") is None:
            raise AsyncDatabaseCapabilityError(
                "SQLite async support is optional; install PrintStash with "
                "the 'async-db' extra"
            )
        engine = create_async_engine(
            async_url,
            echo=False,
            connect_args={"check_same_thread": False},
        )
        event.listen(engine.sync_engine, "connect", _set_sqlite_pragmas)
        return engine
    return create_async_engine(async_url, echo=False, pool_pre_ping=True)


@runtime_checkable
class AsyncSessionFactory(Protocol):
    """Optional extension for code paths that genuinely need async sessions."""

    def async_session(self) -> AsyncSession: ...
    async def dispose(self) -> None: ...


class SQLAlchemyAsyncSessionFactory:
    def __init__(self, engine: AsyncEngine) -> None:
        refuse_unstorable_integers(engine.sync_engine)
        self._engine = engine
        self._session_maker = async_sessionmaker(
            bind=engine,
            class_=AsyncSession,
            expire_on_commit=False,
            autoflush=False,
        )

    def async_session(self) -> AsyncSession:
        require_database_connection_admission()
        return self._session_maker()

    async def dispose(self) -> None:
        await self._engine.dispose()


def create_async_session_factory(db_url: str) -> SQLAlchemyAsyncSessionFactory:
    return SQLAlchemyAsyncSessionFactory(create_async_engine_for_db(db_url))


_default_async_factory: SQLAlchemyAsyncSessionFactory | None = None


def get_async_session_factory() -> AsyncSessionFactory:
    global _default_async_factory
    if _default_async_factory is None:
        _default_async_factory = create_async_session_factory(settings.db_url)
    return _default_async_factory


# ---------------------------------------------------------------------------
# SessionFactory Protocol & ContextVar — single seam for all session access
# See ADR-0001.
# ---------------------------------------------------------------------------


@runtime_checkable
class SessionFactory(Protocol):
    """Protocol for session factories — the single seam for DB session access.

    Two lifecycle patterns:
    - ``session()`` returns a raw Session — caller owns commit/close (background tasks).
    - ``scoped_session()`` returns a context manager — auto-closes on exit (FastAPI deps, ingestion).

    Async access is deliberately excluded; use ``AsyncSessionFactory`` only in
    optional code paths that require it.
    """

    def session(self) -> Session: ...
    def scoped_session(self) -> AbstractContextManager[Session]: ...
    def dispose(self) -> None: ...


class SQLiteSessionFactory:
    """Default production adapter: SQLModel sessions from the module-level engine."""

    def __init__(self, engine: Engine) -> None:
        refuse_unstorable_integers(engine)
        self._engine = engine

    def session(self) -> Session:
        require_database_connection_admission()
        return Session(self._engine)

    def dispose(self) -> None:
        """Close idle pooled connections before/after a database restore."""
        self._engine.dispose()

    @contextmanager
    def scoped_session(self) -> Generator[Session, None, None]:
        session = self.session()
        try:
            yield session
        finally:
            session.close()


_default_factory: SessionFactory = SQLiteSessionFactory(_engine)
_factory_ctx: ContextVar[SessionFactory] = ContextVar(
    "session_factory",
    default=_default_factory,  # noqa: B039
)


def get_session_factory() -> SessionFactory:
    """Return the active SessionFactory from the context.

    Used by FastAPI dependencies and callers that need to create sessions
    without coupling to the module-level engine.  Tests override via
    ``override_session_factory()``, not monkeypatching.
    """
    return _factory_ctx.get()


def override_session_factory(factory: SessionFactory) -> None:
    """Override the ContextVar for testing. Restore after test teardown."""
    _factory_ctx.set(factory)


def get_engine() -> Engine:
    """Return the module-level engine. Only for low-level operations (backup restore, disposal)."""
    return _engine


def _is_alembic_managed(engine: Engine) -> bool:
    """True when the DB's schema is owned by Alembic (an ``alembic_version`` table
    exists) — i.e. migrations have run against it.

    In that case ``create_all()`` must NOT also build tables: it can't reproduce
    the data backfills/ALTERs the migrations carry, and on a fresh DB it would
    leave an un-stamped, divergent schema. See ``app/db/migrate.py``.
    """
    try:
        return "alembic_version" in inspect(engine).get_table_names()
    except Exception:  # pragma: no cover - defensive; treat unreadable as unmanaged
        return False


def init_db(engine: Engine | None = None) -> None:
    """Bootstrap a database that Alembic has not already built.

    Production runs migrations *before* the app starts (see ``app/db/migrate.py``
    and the container entrypoint), so the schema is Alembic-owned and this is a
    no-op. The direct ``create_all()`` path remains only for the test suite and a
    brand-new local dev database that hasn't been migrated yet — never on top of
    an Alembic-managed database, which is what used to produce a divergent,
    un-stamped schema (issue #29).
    """
    eng = engine if engine is not None else _engine
    from app.db import models  # noqa: F401

    if _is_alembic_managed(eng):
        return
    SQLModel.metadata.create_all(eng)


def ensure_sentinel_version(session: Session, model) -> int:
    """The Design Version holding the external-print sentinel File.

    The sentinel Model is never shown in the library; its one version exists
    only because every File belongs to a Design Version.
    """
    from app.db.models import DesignVersion, DesignVersionOrigin

    assert model.id is not None
    if model.active_design_version_id is not None:
        return model.active_design_version_id
    version = DesignVersion(
        model_id=model.id, number=1, origin=DesignVersionOrigin.MIGRATED
    )
    session.add(version)
    session.flush()
    model.active_design_version_id = version.id
    model.next_design_version_number = 2
    session.add(model)
    session.flush()
    assert version.id is not None
    return version.id


def _ensure_sentinel_rows() -> None:
    """Create sentinel Model + File rows used by external (non-vault) print jobs."""
    from app.db.models import (
        SENTINEL_FILE_HASH,
        SENTINEL_MODEL_HASH,
        File,
        FileType,
        Model,
    )

    with Session(_engine) as session:
        sentinel_model = session.exec(
            select(Model).where(Model.hash == SENTINEL_MODEL_HASH)
        ).first()
        if sentinel_model is None:
            sentinel_model = Model(
                name="__external__",
                slug="__external__",
                hash=SENTINEL_MODEL_HASH,
            )
            session.add(sentinel_model)
            session.commit()
            session.refresh(sentinel_model)
        assert sentinel_model.id is not None

        sentinel_file = session.exec(
            select(File).where(File.sha256 == SENTINEL_FILE_HASH)
        ).first()
        if sentinel_file is None:
            sentinel_file = File(
                model_id=sentinel_model.id,
                design_version_id=ensure_sentinel_version(session, sentinel_model),
                path="/dev/null",
                original_filename="__external__",
                file_type=FileType.GCODE,
                version=1,
                size_bytes=0,
                sha256=SENTINEL_FILE_HASH,
            )
            session.add(sentinel_file)
            session.commit()


def get_session() -> Iterator[Session]:
    """FastAPI dependency: yields a scoped Session and ensures cleanup."""
    factory = _factory_ctx.get()
    with factory.scoped_session() as session:
        yield session


async def get_async_session() -> AsyncGenerator[AsyncSession, None]:
    factory = get_async_session_factory()
    session = factory.async_session()
    try:
        yield session
    finally:
        await session.close()
