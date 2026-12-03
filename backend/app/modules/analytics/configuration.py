"""Resolve the analytics backend independently of the transactional database."""

from dataclasses import dataclass
from importlib.util import find_spec
from pathlib import Path

from pydantic import SecretStr
from sqlalchemy.engine import make_url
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
class ClickHouseConfig:
    host: str
    port: int
    database: str
    username: str
    password: SecretStr
    secure: bool

    @property
    def destination(self) -> str:
        return f"clickhouse:{self.secure}:{self.host}:{self.port}/{self.database}"

    def may_need_rebuild(self) -> bool:
        # Discovery reads the transactional DB. The worker checks the server.
        return False


AnalyticsConfig = DuckDBConfig | ClickHouseConfig


def configured_analytics() -> AnalyticsConfig | None:
    raw_url = settings.analytics_url.get_secret_value()
    if not raw_url:
        return None
    try:
        url = make_url(raw_url)
    except ArgumentError:
        raise RuntimeError("VAULT_ANALYTICS_URL is not a valid analytics URL") from None
    if url.drivername in {"clickhouse", "clickhouses"}:
        if not url.host or not url.database or url.query:
            raise RuntimeError(
                "VAULT_ANALYTICS_URL must name a ClickHouse host and database"
            )
        if find_spec("clickhouse_connect") is None:
            return None
        secure = url.drivername == "clickhouses"
        return ClickHouseConfig(
            host=url.host,
            port=url.port or (8443 if secure else 8123),
            database=url.database,
            username=url.username or "default",
            password=SecretStr(url.password or ""),
            secure=secure,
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
    if find_spec("duckdb") is None:
        return None
    return DuckDBConfig(path)
