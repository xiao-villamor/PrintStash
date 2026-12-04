"""Resolve the analytics backend independently of the transactional database."""

from dataclasses import dataclass, replace
from importlib.util import find_spec
from pathlib import Path

from pydantic import SecretStr
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError

from app.core.config import ProcessRole, settings


@dataclass(frozen=True)
class DuckDBConfig:
    path: Path

    @property
    def destination(self) -> str:
        return f"duckdb:{self.path}"

    def may_need_rebuild(self) -> bool:
        return not self.path.is_file()


@dataclass(frozen=True)
class ClickHouseCredentials:
    username: str
    password: SecretStr


@dataclass(frozen=True)
class ClickHouseConfig:
    host: str
    port: int
    database: str
    username: str
    password: SecretStr
    secure: bool
    reader: ClickHouseCredentials | None = None

    @property
    def destination(self) -> str:
        return f"clickhouse:{self.secure}:{self.host}:{self.port}/{self.database}"

    def may_need_rebuild(self) -> bool:
        # Discovery reads the transactional DB. The worker checks the server.
        return False


AnalyticsConfig = DuckDBConfig | ClickHouseConfig


def _parse_analytics_url(raw: str, variable: str) -> URL:
    try:
        return make_url(raw)
    except ArgumentError, ValueError:
        raise RuntimeError(f"{variable} is not a valid analytics URL") from None


def _clickhouse_url(url: URL, variable: str) -> ClickHouseConfig:
    if (
        url.drivername not in {"clickhouse", "clickhouses"}
        or not url.host
        or not url.database
        or url.query
    ):
        raise RuntimeError(f"{variable} must name a ClickHouse host and database")
    secure = url.drivername == "clickhouses"
    return ClickHouseConfig(
        host=url.host,
        port=url.port or (8443 if secure else 8123),
        database=url.database,
        username=url.username or "default",
        password=SecretStr(url.password or ""),
        secure=secure,
    )


def configured_analytics() -> AnalyticsConfig | None:
    raw_url = settings.analytics_url.get_secret_value()
    raw_reader = settings.analytics_read_url.get_secret_value()
    if not raw_url:
        if raw_reader:
            raise RuntimeError("VAULT_ANALYTICS_READ_URL requires VAULT_ANALYTICS_URL")
        return None
    url = _parse_analytics_url(raw_url, "VAULT_ANALYTICS_URL")
    if url.drivername in {"clickhouse", "clickhouses"}:
        config = _clickhouse_url(url, "VAULT_ANALYTICS_URL")
        if raw_reader:
            read_url = _parse_analytics_url(raw_reader, "VAULT_ANALYTICS_READ_URL")
            read = _clickhouse_url(read_url, "VAULT_ANALYTICS_READ_URL")
            if (
                read.destination != config.destination
                or read.username == config.username
            ):
                raise RuntimeError(
                    "VAULT_ANALYTICS_READ_URL must use a separate user on the same ClickHouse database"
                )
            config = replace(
                config, reader=ClickHouseCredentials(read.username, read.password)
            )
        if any(
            find_spec(module) is None
            for module in ("clickhouse_connect", "ibis", "packaging")
        ):
            return None
        return config
    if raw_reader:
        raise RuntimeError(
            "VAULT_ANALYTICS_READ_URL requires a ClickHouse analytics URL"
        )
    if (
        url.drivername != "duckdb"
        or not url.database
        or url.database == ":memory:"
        or url.host is not None
        or url.port is not None
        or url.username is not None
        or url.password is not None
        or url.query
    ):
        raise RuntimeError(
            "VAULT_ANALYTICS_URL must name a local DuckDB file or a ClickHouse database"
        )
    if settings.process_role is not ProcessRole.ALL or not settings.api_runs_jobs:
        raise RuntimeError(
            "Embedded DuckDB analytics requires a unified PrintStash process"
        )
    root = Path(settings.data_root).resolve()
    path = (root / url.database).resolve()
    if not path.is_relative_to(root) or path == root:
        raise RuntimeError("The analytics file must be inside VAULT_DATA_ROOT")
    if any(find_spec(module) is None for module in ("duckdb", "ibis", "packaging")):
        return None
    return DuckDBConfig(path)
