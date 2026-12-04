"""Embedded analytics requires a private file and a supported runtime."""

import pytest
from pydantic import SecretStr

from app.core.config import ProcessRole, _overlay
from app.modules.analytics.configuration import DuckDBConfig, configured_analytics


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

    def test_rejects_a_worker_topology(self, monkeypatch):
        monkeypatch.setitem(
            _overlay, "analytics_url", SecretStr("duckdb:///analytics/local.duckdb")
        )
        monkeypatch.setitem(_overlay, "process_role", ProcessRole.WORKER)

        with pytest.raises(RuntimeError, match="requires a unified PrintStash process"):
            configured_analytics()

    def test_is_unavailable_without_the_optional_engine(self, monkeypatch, tmp_path):
        monkeypatch.setitem(
            _overlay, "analytics_url", SecretStr("duckdb:///analytics/local.duckdb")
        )
        monkeypatch.setitem(_overlay, "data_root", tmp_path)
        monkeypatch.setattr(
            "app.modules.analytics.configuration.find_spec", lambda _: None
        )

        assert configured_analytics() is None


class TestClickHouseReadAccount:
    @pytest.mark.parametrize(
        "url",
        [
            "clickhouse://writer:secret@clickhouse:8123/printstash",
            "clickhouse://reader:secret@other:8123/printstash",
        ],
    )
    def test_rejects_a_reader_with_the_wrong_destination_or_identity(
        self, monkeypatch, url
    ):
        monkeypatch.setitem(
            _overlay,
            "analytics_url",
            SecretStr("clickhouse://writer:secret@clickhouse:8123/printstash"),
        )
        monkeypatch.setitem(_overlay, "analytics_read_url", SecretStr(url))

        with pytest.raises(
            RuntimeError, match="separate user on the same ClickHouse database"
        ):
            configured_analytics()

    @pytest.mark.parametrize("writer", ["", "duckdb:///analytics.duckdb"])
    def test_requires_a_clickhouse_writer_for_a_reader(self, monkeypatch, writer):
        monkeypatch.setitem(_overlay, "analytics_url", SecretStr(writer))
        monkeypatch.setitem(
            _overlay,
            "analytics_read_url",
            SecretStr("clickhouse://reader@clickhouse/db"),
        )

        with pytest.raises(RuntimeError, match="VAULT_ANALYTICS_READ_URL requires"):
            configured_analytics()
