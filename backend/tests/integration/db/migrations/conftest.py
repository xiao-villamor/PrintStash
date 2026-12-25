"""SQLite prefixes shared by the migration tests of one run.

Almost every test here brings a new database to the revision it starts from, and each of
those runs repeats the same two hundred migrations. ``shared_sqlite_prefix`` runs each
stretch of the chain once and gives every test its own copy of the result.
"""

import os
from collections.abc import Callable, Iterator
from functools import cache
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from alembic.util import CommandError
from sqlalchemy.engine import make_url

from alembic import command
from app.db.migrate import _alembic_config

UPGRADE = command.upgrade


class SqlitePrefixes:
    """Unseeded databases, one per starting revision, built from the nearest earlier one."""

    def __init__(self, directory: Path) -> None:
        self._directory = directory
        directory.mkdir(exist_ok=True)
        script = ScriptDirectory.from_config(_alembic_config("sqlite://"))
        self._script = script
        self._parents = {
            revision.revision: revision.down_revision
            for revision in script.walk_revisions()
        }

    def path(self, revision: str) -> Path:
        """The database at one revision, built on its first use."""
        ready = self._directory / f"{revision}.sqlite"
        if ready.exists():
            return ready
        building = self._directory / f"{revision}.{os.getpid()}.building"
        building.unlink(missing_ok=True)
        earlier = self._earlier(revision)
        if earlier is not None:
            building.write_bytes(earlier.read_bytes())
        UPGRADE(_alembic_config(f"sqlite:///{building}"), revision)
        building.replace(ready)
        return ready

    def _earlier(self, revision: str) -> Path | None:
        """The nearest ancestor already built, looking no further back than a merge.

        A symbolic revision such as "head" has none, so it runs the whole chain.
        """
        parent = self._parents.get(revision)
        while isinstance(parent, str):
            ready = self._directory / f"{parent}.sqlite"
            if ready.exists():
                return ready
            parent = self._parents[parent]
        return None

    def start(self, config: Config, revision: str) -> None:
        """Place the prefix under a database that does not exist yet.

        "head" and offline SQL keep the whole run: that is how an installation migrates.
        """
        target = self._new_database(config)
        if target is None:
            return
        try:
            known = self._script.get_revision(revision)
        except CommandError:
            return
        if known is not None and revision == known.revision:
            target.write_bytes(self.path(revision).read_bytes())

    @staticmethod
    def _new_database(config: Config) -> Path | None:
        option = config.get_main_option("sqlalchemy.url")
        if option is None or not option.startswith("sqlite"):
            return None
        database = make_url(option).database
        if not database or database == ":memory:":
            return None
        path = Path(database)
        if not path.parent.is_dir() or (path.exists() and path.stat().st_size > 0):
            return None
        return path


@pytest.fixture(scope="session")
def sqlite_prefixes(tmp_path_factory: pytest.TempPathFactory) -> SqlitePrefixes:
    """One directory for every worker of the run, and for no other run."""
    root = tmp_path_factory.getbasetemp()
    if "PYTEST_XDIST_WORKER" in os.environ:
        root = root.parent
    return SqlitePrefixes(root / "sqlite-prefixes")


@pytest.fixture(scope="module", autouse=True)
def shared_sqlite_prefix(sqlite_prefixes: SqlitePrefixes) -> Iterator[None]:
    """Start an explicit upgrade of a new SQLite database from the shared prefix."""

    def upgrade(
        config: Config, revision: str, sql: bool = False, tag: str | None = None
    ) -> None:
        if not sql:
            sqlite_prefixes.start(config, revision)
        UPGRADE(config, revision, sql=sql, tag=tag)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(command, "upgrade", upgrade)
        yield


@pytest.fixture(scope="module")
def sqlite_at_revision(
    sqlite_prefixes: SqlitePrefixes, tmp_path_factory: pytest.TempPathFactory
) -> Callable[[str], str]:
    """A private copy of the closed, unseeded database at one revision."""

    @cache
    def snapshot(revision: str) -> bytes:
        return sqlite_prefixes.path(revision).read_bytes()

    def copy(revision: str) -> str:
        path = tmp_path_factory.mktemp("migration") / "vault.sqlite"
        path.write_bytes(snapshot(revision))
        return f"sqlite:///{path}"

    return copy


@pytest.fixture
def sqlite_at_head(sqlite_at_revision: Callable[[str], str]) -> str:
    """A private copy of an unseeded database that ran the whole chain.

    For a test whose subject is what comes after: the chain is only its arrange step.
    """
    return sqlite_at_revision("head")
