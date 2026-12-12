"""Validation contracts for environment-backed settings: numbers and paths."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError
from sqlalchemy.exc import ArgumentError

from app.core import host_cpus
from app.core.config import (
    DATA_ROOT_LAYOUT,
    ConfigResolver,
    FrozenSettings,
    _overlay,
    _sqlite_db_path,
)
from app.modules.derivatives.policy import SETTINGS

DATA_ROOT = Path("/srv/printstash")
POSTGRES_URL = "postgresql+psycopg://printstash:secret@postgres:5432/printstash"


class TestSettings:
    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("max_upload_mb", 0),
            ("mesh_memory_budget_fraction", -0.01),
            ("mesh_memory_budget_fraction", 1.01),
            ("mesh_render_face_chunk_size", 0),
            ("mesh_step_timeout_seconds", 0),
            ("mesh_worker_timeout_seconds", 9),
            ("mesh_worker_timeout_seconds", 3601),
            ("mesh_stream_timeout_seconds", 0),
            ("mesh_stream_timeout_seconds", 46),
            ("max_archive_entries", 0),
            ("max_archive_layers", 0),
            ("max_archive_layers", 9),
            ("max_archive_compression_ratio", 0),
            ("backup_retention_days", -1),
            ("trash_retention_days", -1),
            ("slow_request_ms", 0),
        ],
    )
    def test_numeric_settings_reject_impossible_values(
        self, field: str, value: int | float
    ) -> None:
        with pytest.raises(ValidationError):
            FrozenSettings(_env_file=None, **{field: value})

    def test_never_renders_the_provider_client_credentials(self) -> None:
        configured = FrozenSettings(
            _env_file=None, mmf_client_id="client-id", mmf_client_secret="client-secret"
        )

        rendered = repr(configured)

        # A settings object is repr'd into logs, error pages and crash reports.
        # Both halves of an OAuth client credential are secret: the id alone
        # identifies the deployment's app registration.
        assert "client-id" not in rendered
        assert "client-secret" not in rendered

    def test_slow_request_threshold_defaults_to_one_second(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("VAULT_SLOW_REQUEST_MS", raising=False)

        assert FrozenSettings(_env_file=None).slow_request_ms == 1000

    def test_slow_request_threshold_reads_the_environment(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("VAULT_SLOW_REQUEST_MS", "250")

        assert FrozenSettings(_env_file=None).slow_request_ms == 250

    @pytest.mark.parametrize(
        ("cpus", "memory_gib", "jobs"),
        [
            pytest.param(2, 4, 2, id="two-cpus-four-gib"),
            pytest.param(4, 8, 4, id="four-cpus-eight-gib"),
            pytest.param(12, 8, 6, id="twelve-cpus-eight-gib"),
        ],
    )
    def test_render_jobs_default_follows_the_host(
        self, monkeypatch: pytest.MonkeyPatch, cpus: int, memory_gib: int, jobs: int
    ) -> None:
        from app.core import host_memory

        monkeypatch.delenv("VAULT_MAX_RENDER_JOBS", raising=False)
        monkeypatch.delenv("VAULT_MESH_MEMORY_BUDGET_FRACTION", raising=False)
        monkeypatch.setattr(host_cpus, "usable_cpus", lambda: cpus)
        monkeypatch.setattr(
            host_memory, "memory_limit_bytes", lambda: memory_gib * 1024**3
        )

        assert FrozenSettings(_env_file=None).max_render_jobs == jobs

    def test_render_jobs_default_follows_the_configured_mesh_fraction(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.core import host_memory

        monkeypatch.delenv("VAULT_MAX_RENDER_JOBS", raising=False)
        monkeypatch.setenv("VAULT_MESH_MEMORY_BUDGET_FRACTION", "0.25")
        monkeypatch.setattr(host_cpus, "usable_cpus", lambda: 4)
        monkeypatch.setattr(host_memory, "memory_limit_bytes", lambda: 4 * 1024**3)

        assert FrozenSettings(_env_file=None).max_render_jobs == 1

    def test_an_empty_render_jobs_override_uses_the_automatic_default(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.core import host_memory

        monkeypatch.setenv("VAULT_MAX_RENDER_JOBS", "")
        monkeypatch.delenv("VAULT_MESH_MEMORY_BUDGET_FRACTION", raising=False)
        monkeypatch.setattr(host_cpus, "usable_cpus", lambda: 2)
        monkeypatch.setattr(host_memory, "memory_limit_bytes", lambda: 4 * 1024**3)

        assert FrozenSettings(_env_file=None).max_render_jobs == 2

    def test_an_explicit_render_jobs_value_wins(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("VAULT_MAX_RENDER_JOBS", "1")
        monkeypatch.setattr(host_cpus, "usable_cpus", lambda: 12)

        assert FrozenSettings(_env_file=None).max_render_jobs == 1

    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("mesh_memory_budget_fraction", 0),
            ("mesh_max_load_mb", 0),
            ("max_render_jobs", 0),
            ("bambu_external_capture_max_mb", 0),
            ("backup_retention_days", 0),
            ("trash_retention_days", 0),
        ],
    )
    def test_documented_zero_sentinels_remain_valid(
        self, field: str, value: int | float
    ) -> None:
        configured = FrozenSettings(_env_file=None, **{field: value})
        assert getattr(configured, field) == value

    def test_opens_three_archive_layers_by_default(self) -> None:
        assert FrozenSettings(_env_file=None).max_archive_layers == 3

    @pytest.mark.parametrize("layers", ["1", "2", "4", "8"])
    def test_reads_the_archive_layer_limit_from_the_environment(
        self, monkeypatch: pytest.MonkeyPatch, layers: str
    ) -> None:
        monkeypatch.setenv("VAULT_MAX_ARCHIVE_LAYERS", layers)

        assert FrozenSettings(_env_file=None).max_archive_layers == int(layers)

    def test_reads_the_compression_ratio_from_the_environment(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("VAULT_MAX_ARCHIVE_COMPRESSION_RATIO", "50")

        assert FrozenSettings(_env_file=None).max_archive_compression_ratio == 50

    def test_archive_entry_limit_cannot_exceed_total_limit(self) -> None:
        with pytest.raises(ValidationError, match="max_archive_entry_mb"):
            FrozenSettings(
                _env_file=None,
                max_archive_entry_mb=100,
                max_archive_uncompressed_mb=99,
            )


class TestDefaultUnderDataRoot:
    """One volume holds every app path, so one variable must place them all.

    A path that silently kept its own default would land outside the mounted
    volume and vanish with the container, and staging outside the library's
    mount turns every hard-linked import back into a full copy.
    """

    def test_defaults_the_data_root_to_the_container_volume(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("VAULT_DATA_ROOT")

        configured = FrozenSettings(_env_file=None)

        assert configured.data_root == Path("/data")

    @pytest.mark.parametrize(
        ("field", "child"),
        sorted(DATA_ROOT_LAYOUT.items()),
        ids=sorted(DATA_ROOT_LAYOUT),
    )
    def test_derives_each_app_path_under_the_data_root(
        self, field: str, child: str
    ) -> None:
        configured = FrozenSettings(_env_file=None, data_root=DATA_ROOT)

        assert getattr(configured, field) == DATA_ROOT / child

    def test_derives_the_sqlite_database_under_the_data_root(self) -> None:
        configured = FrozenSettings(_env_file=None, data_root=DATA_ROOT)

        assert configured.db_url == "sqlite:////srv/printstash/db/printstash.sqlite"

    def test_derives_a_relative_database_from_a_relative_root(self) -> None:
        configured = FrozenSettings(_env_file=None, data_root=Path("_data"))

        assert configured.db_url == "sqlite:///_data/db/printstash.sqlite"

    @pytest.mark.parametrize("field", sorted(DATA_ROOT_LAYOUT))
    def test_keeps_an_explicit_directory_override(
        self, monkeypatch: pytest.MonkeyPatch, field: str
    ) -> None:
        monkeypatch.setenv(f"VAULT_{field.upper()}", "/mnt/hdd/moved")

        configured = FrozenSettings(_env_file=None, data_root=DATA_ROOT)

        assert getattr(configured, field) == Path("/mnt/hdd/moved")

    def test_moves_only_the_overridden_directory(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("VAULT_DATA_DIR", "/mnt/hdd/files")

        configured = FrozenSettings(_env_file=None, data_root=DATA_ROOT)

        assert configured.staging_dir == DATA_ROOT / "staging"

    @pytest.mark.parametrize("field", sorted(DATA_ROOT_LAYOUT))
    def test_treats_an_empty_override_as_the_layout_default(
        self, monkeypatch: pytest.MonkeyPatch, field: str
    ) -> None:
        # An unset `${VAR:-}` in Compose renders as an empty string. Taken
        # literally it would be Path(""), the process's working directory.
        monkeypatch.setenv(f"VAULT_{field.upper()}", "")

        configured = FrozenSettings(_env_file=None, data_root=DATA_ROOT)

        assert getattr(configured, field) == DATA_ROOT / DATA_ROOT_LAYOUT[field]

    def test_keeps_an_explicit_database_url(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("VAULT_DB_URL", POSTGRES_URL)

        configured = FrozenSettings(_env_file=None, data_root=DATA_ROOT)

        assert configured.db_url == POSTGRES_URL

    def test_treats_an_empty_database_url_as_the_layout_default(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("VAULT_DB_URL", "")

        configured = FrozenSettings(_env_file=None, data_root=DATA_ROOT)

        assert configured.db_url == "sqlite:////srv/printstash/db/printstash.sqlite"


class TestConfigResolver:
    def test_frozen_ignores_a_runtime_override(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        resolver = ConfigResolver(FrozenSettings(_env_file=None, data_root=DATA_ROOT))
        monkeypatch.setitem(_overlay, "data_dir", Path("/mnt/runtime/files"))

        assert resolver.frozen.data_dir == DATA_ROOT / "files"


class TestDerivativeDefaults:
    def test_only_optional_multiangle_generation_defaults_to_disabled(
        self, monkeypatch
    ):
        for name in SETTINGS.values():
            monkeypatch.delenv(f"VAULT_{name.upper()}", raising=False)
        configured = FrozenSettings(_env_file=None)
        for name in SETTINGS.values():
            assert getattr(configured, name) is (name != "derivatives_previews_enabled")
        assert configured.derivatives_previews_include_poles is False

    @pytest.mark.parametrize("name", sorted(set(SETTINGS.values())))
    def test_environment_overrides_the_derivative_default(self, monkeypatch, name):
        enabled = name == "derivatives_previews_enabled"
        monkeypatch.setenv(f"VAULT_{name.upper()}", str(enabled).lower())
        assert getattr(FrozenSettings(_env_file=None), name) is enabled


class TestInferenceResidencySettings:
    def test_defaults_to_a_bounded_model_partition(self, monkeypatch):
        for name in (
            "EMBEDDING_MEMORY_BUDGET_FRACTION",
            "EMBEDDING_RESIDENT_WORKERS",
            "EMBEDDING_WORKER_MEMORY_MB",
        ):
            monkeypatch.delenv(f"VAULT_{name}", raising=False)
        configured = FrozenSettings(_env_file=None)
        assert configured.embedding_memory_budget_fraction == 0.25
        assert configured.embedding_resident_workers == 1
        assert configured.embedding_worker_memory_mb == 4096

    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("embedding_memory_budget_fraction", 0),
            ("embedding_memory_budget_fraction", 1),
            ("embedding_memory_budget_fraction", float("nan")),
            ("embedding_resident_workers", 0),
            ("embedding_resident_workers", 3),
            ("embedding_worker_memory_mb", 511),
        ],
    )
    def test_rejects_an_invalid_model_partition(self, field, value):
        with pytest.raises(ValidationError):
            FrozenSettings(_env_file=None, **{field: value})

    def test_reads_the_model_partition_from_the_environment(self, monkeypatch):
        monkeypatch.setenv("VAULT_EMBEDDING_MEMORY_BUDGET_FRACTION", "0.2")
        monkeypatch.setenv("VAULT_EMBEDDING_RESIDENT_WORKERS", "2")
        monkeypatch.setenv("VAULT_EMBEDDING_WORKER_MEMORY_MB", "768")
        configured = FrozenSettings(_env_file=None)
        assert configured.embedding_memory_budget_fraction == 0.2
        assert configured.embedding_resident_workers == 2
        assert configured.embedding_worker_memory_mb == 768


class TestBatchWindowSettings:
    @pytest.mark.parametrize(
        "field", ["ingestion_batch_max_files", "ingestion_batch_max_mb"]
    )
    @pytest.mark.parametrize("value", [0, -1])
    def test_refuses_nonpositive_window_limits(self, field, value):
        with pytest.raises(ValidationError):
            FrozenSettings(_env_file=None, **{field: value})

    def test_has_bounded_window_defaults(self, monkeypatch):
        monkeypatch.delenv("VAULT_INGESTION_BATCH_MAX_FILES", raising=False)
        monkeypatch.delenv("VAULT_INGESTION_BATCH_MAX_MB", raising=False)
        configured = FrozenSettings(_env_file=None)
        assert configured.ingestion_batch_max_files == 4
        assert configured.ingestion_batch_max_mb == 512

    def test_reads_explicit_window_limits(self, monkeypatch):
        monkeypatch.setenv("VAULT_INGESTION_BATCH_MAX_FILES", "2")
        monkeypatch.setenv("VAULT_INGESTION_BATCH_MAX_MB", "8")
        configured = FrozenSettings(_env_file=None)
        assert configured.ingestion_batch_max_files == 2
        assert configured.ingestion_batch_max_mb == 8


class TestSqliteDbPath:
    @pytest.mark.parametrize(
        "url,expected",
        [
            ("sqlite:///library.sqlite?timeout=10", Path("library.sqlite")),
            ("sqlite+pysqlite:////srv/library.sqlite", Path("/srv/library.sqlite")),
            ("sqlite:///folder/library.sqlite", Path("folder/library.sqlite")),
        ],
        ids=["relative-query", "absolute-driver", "nested"],
    )
    def test_returns_the_file_path(self, url: str, expected: Path) -> None:
        assert _sqlite_db_path(url) == expected

    @pytest.mark.parametrize(
        "url",
        [
            "sqlite://",
            "sqlite:///:memory:",
            "postgresql+psycopg://example/db",
        ],
        ids=["empty", "memory", "postgres"],
    )
    def test_omits_non_file_database_paths(self, url: str) -> None:
        assert _sqlite_db_path(url) is None

    def test_refuses_a_malformed_sqlite_url(self) -> None:
        with pytest.raises(ArgumentError, match="Could not parse"):
            _sqlite_db_path("sqlite-invalid")
