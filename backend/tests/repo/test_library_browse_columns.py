"""Every column of the tables with column-aware browse triggers is classified.

Browse contract v2 advances the revision when a watched column changes and
ignores the ignored ones. A column added later that is in neither list would
silently count as "changes no listing"; this fails until someone decides.
"""

import pytest
from sqlmodel import SQLModel

import app.db.models  # noqa: F401  (registers every table)
from app.db import library_browse_v2

# Production estimates have their own file endpoint and conditional edit contract.
# Canonical 3MF and project conversion demand is written by a download
# request and changes no listing.
POST_V2_IGNORED_FIELDS = {
    "files": {
        "production_estimate",
        "canonical_3mf_requested_at",
        "project_conversion_requested_at",
        "design_version_id",
        "manual_promotion_only",
    },
    "models": {
        "active_design_version_id",
        "next_design_version_number",
    },
}

# Columns added after the released v6 contract that no library listing reads.
# v6's UPDATE triggers compare an explicit column list, so these never advance
# the browse revision. Feed holds and spool selection provenance belong to
# fleet and printing. The command timestamps record dispatch evidence.
POST_V6_TELEMETRY_FIELDS = {
    "printers": {
        "photo_on_finish",
        "creality_url",
        "duet_url",
        "duet_password",
        "ultimaker_url",
        "raise3d_url",
        "raise3d_password",
        "flashforge_url",
        "flashforge_serial",
        "flashforge_check_code",
    },
    "print_jobs": {
        "hold_reason",
        "hold_reason_before_restore",
        "spool_selection_target",
        "last_run_before_start",
        "latest_start_at",
        "printer_file_filament_mm",
        "printer_file_seconds",
        "printer_file_size",
        "scheduled_start_at",
        "start_confirmed_at",
        "start_mode",
        "start_requested_at",
        "start_time_known",
        "finish_time_known",
    },
}


class TestBrowseColumns:
    @pytest.mark.parametrize("table", sorted(library_browse_v2.WATCHED_FIELDS))
    def test_every_column_is_watched_or_deliberately_ignored(self, table: str) -> None:
        columns = {column.name for column in SQLModel.metadata.tables[table].columns}
        watched = set(library_browse_v2.WATCHED_FIELDS[table])
        ignored = set(
            library_browse_v2.IGNORED_FIELDS[table]
        ) | POST_V2_IGNORED_FIELDS.get(table, set())

        assert not watched & ignored
        assert columns == watched | ignored, (
            f"{table}: classify new columns in library_browse_v2 (a new contract version "
            "if v2 is released) — unclassified "
            f"{sorted(columns - watched - ignored)}, gone {sorted((watched | ignored) - columns)}"
        )


class TestMetadataColumns:
    def test_every_column_is_watched_or_a_measurement(self) -> None:
        from app.db import library_browse_v5

        columns = {
            column.name for column in SQLModel.metadata.tables["metadata"].columns
        }
        watched = set(library_browse_v5.WATCHED_FIELDS)
        geometry = set(library_browse_v5.GEOMETRY_FIELDS)

        assert not watched & geometry
        assert columns == watched | geometry, (
            "metadata: classify new columns in library_browse_v5 (a new contract "
            "version if v5 is released) — unclassified "
            f"{sorted(columns - watched - geometry)}, gone {sorted((watched | geometry) - columns)}"
        )


class TestPrintingAndIdentityColumns:
    @pytest.mark.parametrize(
        "table", ["printers", "printer_files", "print_jobs", "users"]
    )
    def test_every_column_is_watched_or_telemetry(self, table: str) -> None:
        from app.db import library_browse_v6

        columns = {column.name for column in SQLModel.metadata.tables[table].columns}
        watched = set(library_browse_v6.WATCHED_FIELDS[table])
        telemetry = set(
            library_browse_v6.TELEMETRY_FIELDS[table]
        ) | POST_V6_TELEMETRY_FIELDS.get(table, set())

        assert not watched & telemetry
        assert columns == watched | telemetry, (
            f"{table}: classify new columns in library_browse_v6 (a new contract "
            "version if v6 is released) — unclassified "
            f"{sorted(columns - watched - telemetry)}, gone {sorted((watched | telemetry) - columns)}"
        )
