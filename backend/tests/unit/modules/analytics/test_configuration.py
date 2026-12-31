"""Embedded analytics requires a private file and a supported runtime."""

import pytest
from pydantic import SecretStr

from app.core.config import ProcessRole, _overlay
from app.modules.analytics.configuration import (
    AnalyticsUnavailableReason,
    DuckDBConfig,
    analytics_configuration,
    configured_analytics,
)


class TestConfiguredDuckDBPath:
    def test_is_disabled_without_a_url(self, monkeypatch):
        monkeypatch.setitem(_overlay, "analytics_url", SecretStr(""))

        assert configured_analytics() is None

    def test_resolves_under_the_vault_root(self, monkeypatch, tmp_path):
        monkeypatch.setitem(
            _overlay, "analytics_url", SecretStr("duckdb:///analytics/local.duckdb")
        )
        monkeypatch.setitem(_overlay, "data_root", tmp_path)

        assert configured_analytics() == DuckDBConfig(
            tmp_path / "analytics" / "local.duckdb"
        )

    @pytest.mark.parametrize(
        ("url", "message"),
        [
            ("not a url", "not a valid analytics URL"),
            ("duckdb:///:memory:", "must name a local DuckDB file"),
            ("duckdb:///../outside.duckdb", "must be inside VAULT_DATA_ROOT"),
        ],
    )
    def test_rejects_an_unsupported_location(self, monkeypatch, tmp_path, url, message):
        monkeypatch.setitem(_overlay, "analytics_url", SecretStr(url))
        monkeypatch.setitem(_overlay, "data_root", tmp_path)

        with pytest.raises(RuntimeError, match=message):
            configured_analytics()

    @pytest.mark.parametrize(
        ("role", "runs_jobs"),
        [
            (ProcessRole.API, False),
            (ProcessRole.WORKER, True),
            (ProcessRole.ALL, False),
        ],
    )
    def test_disables_analytics_outside_the_unified_process(
        self, monkeypatch, tmp_path, role, runs_jobs
    ):
        monkeypatch.setitem(
            _overlay, "analytics_url", SecretStr("duckdb:///analytics/local.duckdb")
        )
        monkeypatch.setitem(_overlay, "data_root", tmp_path)
        monkeypatch.setitem(_overlay, "process_role", role)
        monkeypatch.setitem(_overlay, "api_runs_jobs", runs_jobs)

        assert configured_analytics() is None

    def test_is_unavailable_without_the_optional_engine(self, monkeypatch, tmp_path):
        monkeypatch.setitem(
            _overlay, "analytics_url", SecretStr("duckdb:///analytics/local.duckdb")
        )
        monkeypatch.setitem(_overlay, "data_root", tmp_path)
        monkeypatch.setattr(
            "app.modules.analytics.configuration.find_spec", lambda _: None
        )

        assert configured_analytics() is None

    def test_pauses_on_a_cpu_the_importable_build_cannot_run(
        self, monkeypatch, tmp_path
    ):
        """Importing DuckDB's x86-64-v3 wheel on an older CPU is SIGILL (#769)."""
        monkeypatch.setitem(
            _overlay, "analytics_url", SecretStr("duckdb:///analytics/local.duckdb")
        )
        monkeypatch.setitem(_overlay, "data_root", tmp_path)
        monkeypatch.setattr(
            "app.modules.analytics.configuration.duckdb_runs_here", lambda: False
        )

        assert analytics_configuration() is AnalyticsUnavailableReason.UNSUPPORTED_CPU

    def test_warns_at_startup_when_the_cpu_pauses_analytics(
        self, monkeypatch, caplog, tmp_path
    ):
        from app.bootstrap.work import validate_topology

        monkeypatch.setitem(
            _overlay, "analytics_url", SecretStr("duckdb:///analytics/local.duckdb")
        )
        monkeypatch.setitem(_overlay, "data_root", tmp_path)
        monkeypatch.setattr(
            "app.modules.analytics.configuration.duckdb_runs_here", lambda: False
        )

        validate_topology()

        assert "x86-64-v3" in caplog.text


class TestLegacyAnalyticsConfiguration:
    @pytest.mark.parametrize("scheme", ["clickhouse", "clickhouses"])
    def test_disables_a_retired_url_without_echoing_credentials(
        self, monkeypatch, caplog, scheme
    ):
        from app.bootstrap.work import validate_topology

        monkeypatch.setitem(
            _overlay, "analytics_url", SecretStr(f"{scheme}://writer:secret@legacy/db")
        )

        validate_topology()

        assert configured_analytics() is None
        assert "UPGRADE.md" in caplog.text
        assert "writer:secret" not in caplog.text
