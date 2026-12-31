"""Resolve embedded analytics independently of the transactional database."""

from dataclasses import dataclass
from enum import StrEnum
from importlib.util import find_spec
from pathlib import Path

from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

from app.core.config import ProcessRole, settings
from app.modules.analytics.duckdb_build import duckdb_runs_here


class AnalyticsUnavailableReason(StrEnum):
    DISABLED = "disabled"
    REBUILDING = "rebuilding"
    DEPENDENCY_UNAVAILABLE = "dependency_unavailable"
    ENGINE_UNAVAILABLE = "engine_unavailable"
    LEGACY_CONFIGURATION = "legacy_configuration"
    UNSUPPORTED_TOPOLOGY = "unsupported_topology"
    UNSUPPORTED_CPU = "unsupported_cpu"


@dataclass(frozen=True)
class DuckDBConfig:
    path: Path

    @property
    def destination(self) -> str:
        return f"duckdb:{self.path}"

    def may_need_rebuild(self) -> bool:
        return not self.path.is_file()


def analytics_configuration() -> DuckDBConfig | AnalyticsUnavailableReason:
    raw_url = settings.analytics_url.get_secret_value()
    if not raw_url:
        return AnalyticsUnavailableReason.DISABLED
    # Leave existing vaults accessible until the operator exports their old
    # ledger and changes the URL. Never connect to the retired service.
    if raw_url.partition("://")[0] in {"clickhouse", "clickhouses"}:
        return AnalyticsUnavailableReason.LEGACY_CONFIGURATION
    if settings.process_role is not ProcessRole.ALL or not settings.api_runs_jobs:
        return AnalyticsUnavailableReason.UNSUPPORTED_TOPOLOGY
    try:
        url = make_url(raw_url)
    except ArgumentError, ValueError:
        raise RuntimeError("VAULT_ANALYTICS_URL is not a valid analytics URL") from None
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
        raise RuntimeError("VAULT_ANALYTICS_URL must name a local DuckDB file")
    root = Path(settings.data_root).resolve()
    path = (root / url.database).resolve()
    if not path.is_relative_to(root) or path == root:
        raise RuntimeError("The analytics file must be inside VAULT_DATA_ROOT")
    if any(find_spec(module) is None for module in ("duckdb", "ibis", "packaging")):
        return AnalyticsUnavailableReason.DEPENDENCY_UNAVAILABLE
    # Importing a build this CPU cannot execute kills the process (issue #769).
    if not duckdb_runs_here():
        return AnalyticsUnavailableReason.UNSUPPORTED_CPU
    return DuckDBConfig(path)


def configured_analytics() -> DuckDBConfig | None:
    config = analytics_configuration()
    return config if isinstance(config, DuckDBConfig) else None
