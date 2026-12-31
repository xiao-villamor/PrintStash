"""When a listing is enough to leave an indexed file's bytes unread."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace

import pytest

from app.core.time import utcnow
from app.modules.sources.external_library.source_markers import (
    HASH_MAX_AGE,
    SourceMarkers,
    is_current,
)

NOW = utcnow()


def _recorded(**changes):
    values = {
        "size_bytes": 10,
        "source_mtime": 100.0,
        "source_etag": "tag",
        "source_version_id": "v1",
        "source_verified_at": NOW,
    }
    return SimpleNamespace(**{**values, **changes})


class TestIsCurrent:
    @pytest.mark.parametrize(
        "listed",
        [
            pytest.param(SourceMarkers(10, 100.0), id="mounted"),
            pytest.param(SourceMarkers(10, 102.0), id="time-at-the-tolerance"),
            pytest.param(SourceMarkers(10, None, "tag"), id="etag-alone"),
            pytest.param(SourceMarkers(10, None, None, "v1"), id="version-alone"),
            pytest.param(SourceMarkers(10, 100.0, "tag", "v1"), id="every-marker"),
            pytest.param(
                SourceMarkers(10, 100.0, None, "null"), id="time-beside-null-version"
            ),
        ],
    )
    def test_a_matching_listing_skips_the_read(self, listed: SourceMarkers) -> None:
        assert is_current(_recorded(), listed, NOW) is True

    @pytest.mark.parametrize(
        "listed",
        [
            pytest.param(SourceMarkers(11, 100.0, "tag", "v1"), id="size"),
            pytest.param(SourceMarkers(10, 102.1, "tag", "v1"), id="time"),
            pytest.param(SourceMarkers(10, 100.0, "other", "v1"), id="etag"),
            pytest.param(SourceMarkers(10, 100.0, "tag", "v2"), id="version"),
            pytest.param(SourceMarkers(10, None), id="no-marker"),
            pytest.param(SourceMarkers(10, None, "", "null"), id="unusable-markers"),
        ],
    )
    def test_any_difference_reads_the_bytes(self, listed: SourceMarkers) -> None:
        assert is_current(_recorded(), listed, NOW) is False

    def test_a_row_without_a_recorded_time_is_read(self) -> None:
        row = _recorded(source_mtime=None)

        assert is_current(row, SourceMarkers(10, 100.0, "tag"), NOW) is False

    @pytest.mark.parametrize(
        ("verified_at", "current"),
        [
            pytest.param(None, False, id="never"),
            pytest.param(NOW - HASH_MAX_AGE, False, id="at-the-limit"),
            pytest.param(
                NOW - HASH_MAX_AGE + timedelta(seconds=1), True, id="within-the-limit"
            ),
        ],
    )
    def test_matching_markers_are_believed_for_a_week(
        self, verified_at, current: bool
    ) -> None:
        row = _recorded(source_verified_at=verified_at)

        assert is_current(row, SourceMarkers(10, 100.0), NOW) is current
