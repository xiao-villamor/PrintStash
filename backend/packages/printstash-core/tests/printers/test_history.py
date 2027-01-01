"""The provider-neutral record of a finished run.

Every provider translates its own history into these values, so the checks
here are what keep one malformed entry from reaching the importer as a run
with no file, a naive clock, or a negative duration.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from printstash_core.printers import (
    HistoryCursor,
    HistoryPage,
    LastRun,
    ProviderRun,
    RunOutcome,
    RunSpools,
)
from printstash_core.printers.history import MAX_RUN_SPOOLS

START = datetime(2026, 1, 1, 12, tzinfo=UTC)


def _run(**overrides: Any) -> ProviderRun:
    fields: dict[str, Any] = {
        "filename": "cube.gcode",
        "started_at": START,
        "outcome": RunOutcome.COMPLETED,
        "status": "completed",
    }
    fields.update(overrides)
    return ProviderRun(**fields)


class TestProviderRun:
    @pytest.mark.parametrize(
        ("printing", "elapsed", "expected"),
        [
            (0, 100, 0),
            (12.9, 15, 12),
            (None, 42.8, 42),
            (None, 0, 0),
            (None, None, None),
            (None, 2**31, None),
            (2**31, None, None),
        ],
    )
    def test_selects_observed_seconds(self, printing, elapsed, expected) -> None:
        run = _run(print_duration_s=printing, total_duration_s=elapsed)
        assert run.observed_duration_s == expected

    def test_accepts_a_complete_run(self) -> None:
        run = _run(
            run_id="00001A",
            finished_at=START + timedelta(hours=1),
            print_duration_s=3500.0,
            total_duration_s=3600.0,
            filament_used_mm=1234.5,
            energy_kwh=0.12,
        )

        assert run.energy_kwh == 0.12

    @pytest.mark.parametrize(
        ("overrides", "message"),
        [
            ({"filename": "  "}, "filename"),
            ({"started_at": datetime(2026, 1, 1, 12)}, "start must be timezone"),
            ({"finished_at": datetime(2026, 1, 1, 13)}, "end must be timezone"),
            ({"finished_at": START - timedelta(seconds=1)}, "end before it starts"),
            (
                {"corrected_start": datetime(2026, 1, 1, 11)},
                "corrected run start must be timezone",
            ),
            (
                {"corrected_start": START - timedelta(hours=1)},
                "only a run's end can correct its start",
            ),
            (
                {
                    "corrected_start": START + timedelta(hours=2),
                    "finished_at": START + timedelta(hours=1),
                },
                "end before it starts",
            ),
            ({"run_id": ""}, "id must not be blank"),
            ({"print_duration_s": -1.0}, "print duration"),
            ({"total_duration_s": float("inf")}, "total duration"),
            ({"filament_used_mm": float("nan")}, "filament use"),
            ({"energy_kwh": -0.5}, "energy"),
            (
                {
                    "spools": (
                        RunSpools("spoolman", (1,)),
                        RunSpools("spoolman", (2,)),
                    )
                },
                "each spool provider once",
            ),
        ],
    )
    def test_rejects_an_impossible_run(
        self, overrides: dict[str, Any], message: str
    ) -> None:
        with pytest.raises(ValueError, match=message):
            _run(**overrides)

    def test_without_its_end_a_run_keeps_only_what_its_start_settled(self) -> None:
        ended = _run(
            finished_at=START + timedelta(hours=1),
            corrected_start=START + timedelta(minutes=5),
            print_duration_s=3000.0,
            total_duration_s=3300.0,
            filament_used_mm=1234.5,
            energy_kwh=0.12,
            run_id="7",
        )

        assert ended.began_at == START + timedelta(minutes=5)
        assert ended.without_end() == _run(run_id="7")


class TestRunSpools:
    def test_keeps_the_reported_order(self) -> None:
        assert RunSpools("spoolman", [15, 12]).spool_ids == (15, 12)

    @pytest.mark.parametrize(
        ("provider", "spool_ids", "message"),
        [
            ("", (1,), "provider"),
            (" spoolman", (1,), "provider"),
            ("p" * 65, (1,), "provider"),
            ("spoolman", (), "1-64 spools"),
            ("spoolman", tuple(range(1, MAX_RUN_SPOOLS + 2)), "1-64 spools"),
            ("spoolman", (0,), "positive integers"),
            ("spoolman", (True,), "positive integers"),
            ("spoolman", (3, 3), "once per provider"),
        ],
    )
    def test_rejects_an_impossible_report(
        self, provider: str, spool_ids: tuple[int, ...], message: str
    ) -> None:
        with pytest.raises(ValueError, match=message):
            RunSpools(provider, spool_ids)


class TestHistoryPage:
    def test_keeps_runs_oldest_first_as_a_tuple(self) -> None:
        later = _run(started_at=START + timedelta(hours=1))
        page = HistoryPage(runs=[_run(), later], complete=True, total_runs=2)  # type: ignore[arg-type]

        assert page.runs == (_run(), later)

    def test_rejects_runs_out_of_order(self) -> None:
        later = _run(started_at=START + timedelta(hours=1))

        with pytest.raises(ValueError, match="oldest first"):
            HistoryPage(runs=(later, _run()), complete=True)

    def test_rejects_a_negative_total(self) -> None:
        with pytest.raises(ValueError, match="negative"):
            HistoryPage(runs=(), complete=True, total_runs=-1)


class TestLastRun:
    def test_an_empty_history_names_no_run(self) -> None:
        with pytest.raises(ValueError, match="names no run"):
            LastRun("standby", None, run_id="00000A", history_empty=True)

    def test_a_start_must_be_a_real_instant(self) -> None:
        with pytest.raises(ValueError, match="start must be"):
            LastRun("complete", "cube.gcode", started_at=float("nan"))


class TestHistoryCursor:
    def test_remembers_every_tied_run_across_pages(self) -> None:
        a, b, c, late = (_run(run_id=key) for key in ("A", "B", "C", "late"))
        first = HistoryCursor(None).advance((a, b))
        next_page = first.advance((c,))

        assert first.includes(c)
        assert [r for r in (b, late, a, c) if next_page.includes(r)] == [late]

    def test_forgets_ids_at_the_next_timestamp(self) -> None:
        later = START + timedelta(seconds=1)
        prior = _run(run_id="reused")
        next_print = _run(run_id="other", started_at=later)
        cursor = HistoryCursor(None).advance((prior, next_print))

        assert not cursor.includes(prior)
        assert not cursor.includes(next_print)
        assert cursor.includes(_run(run_id="reused", started_at=later))

    def test_advances_a_timestamp_without_a_saved_id(self) -> None:
        observed = _run(run_id="observed")
        cursor = HistoryCursor(START).advance((observed,))

        assert not cursor.includes(observed)
        assert cursor.includes(_run(run_id="late"))

    @pytest.mark.asyncio
    async def test_continues_an_ordered_snapshot_after_advancing(self) -> None:
        a, b, c = (_run(run_id=key) for key in "ABC")

        class History:
            async def print_history(
                self, *, since: datetime | None, limit: int
            ) -> HistoryPage:
                return HistoryPage((a, b, c)[:limit], complete=limit >= 3)

        cursor = HistoryCursor.after(a).advance((b,))
        page = await cursor.read(History(), limit=1)
        assert page == HistoryPage((c,), complete=True)

    @pytest.mark.asyncio
    async def test_reads_unseen_ids_before_a_known_boundary(self) -> None:
        a, b, c = (_run(run_id=key) for key in "ABC")
        later = _run(run_id="B", started_at=START + timedelta(minutes=10))
        runs = (a, b, c, later)

        class History:
            async def print_history(
                self, *, since: datetime | None, limit: int
            ) -> HistoryPage:
                return HistoryPage(runs[:limit], complete=limit >= len(runs))

        cursor = HistoryCursor(START, "B")
        page = await cursor.read(History(), limit=3)

        assert page == HistoryPage((a, c, later), complete=True)

    @pytest.mark.asyncio
    async def test_reads_identified_runs_across_an_anonymous_page_boundary(
        self,
    ) -> None:
        runs = (_run(), _run(run_id="8"), _run(run_id="9"))

        class History:
            async def print_history(
                self, *, since: datetime | None, limit: int
            ) -> HistoryPage:
                return HistoryPage(runs[:limit], complete=limit >= len(runs))

        first = await HistoryCursor(None).read(History(), limit=1)
        second = await HistoryCursor.after(first.runs[-1]).read(History(), limit=1)

        assert first == HistoryPage((runs[1],), complete=False)
        assert second == HistoryPage((runs[2],), complete=True)

    @pytest.mark.parametrize(
        ("timestamp", "identifier"),
        [(START.replace(tzinfo=None), None), (None, "id"), (START, " ")],
    )
    def test_refuses_an_ambiguous_checkpoint(self, timestamp, identifier) -> None:
        with pytest.raises(ValueError, match="history"):
            HistoryCursor(timestamp, identifier)

    @pytest.mark.asyncio
    async def test_refuses_zero_limit_before_reading(self) -> None:
        class History:
            async def print_history(
                self, *, since: datetime | None, limit: int
            ) -> HistoryPage:
                pytest.fail("A zero page size must not reach the provider")

        with pytest.raises(ValueError, match="limit"):
            await HistoryCursor(None).read(History(), limit=0)

    @pytest.mark.asyncio
    async def test_skips_a_repeated_boundary_run(self) -> None:
        anchor = _run(run_id="repeated")
        next_run = _run(run_id="other")
        runs = (anchor, anchor, next_run)

        class History:
            async def print_history(
                self, *, since: datetime | None, limit: int
            ) -> HistoryPage:
                return HistoryPage(runs[:limit], complete=limit >= len(runs))

        page = await HistoryCursor.after(anchor).read(History(), limit=1)
        assert page == HistoryPage((next_run,), complete=True)

    @pytest.mark.asyncio
    async def test_rejects_anonymous_non_advancing_pages(self) -> None:
        class History:
            async def print_history(
                self, *, since: datetime | None, limit: int
            ) -> HistoryPage:
                return HistoryPage((_run(),), complete=False)

        with pytest.raises(ValueError, match="history"):
            await HistoryCursor.after(_run()).read(History(), limit=1)

    @pytest.mark.asyncio
    async def test_resumes_inside_a_group_of_tied_starts(self) -> None:
        runs = tuple(_run(run_id=str(i)) for i in range(7))
        requests: list[tuple[datetime | None, int]] = []

        class History:
            async def print_history(
                self, *, since: datetime | None, limit: int
            ) -> HistoryPage:
                requests.append((since, limit))
                return HistoryPage(
                    runs[:limit], complete=limit >= len(runs), total_runs=20
                )

        cursor = HistoryCursor.after(runs[4])
        page = await cursor.read(History(), limit=1)

        assert page == HistoryPage((runs[5],), complete=False, total_runs=20)
        assert all(start == START - timedelta(microseconds=1) for start, _ in requests)
        assert requests[-1][1] > 5

    @pytest.mark.asyncio
    async def test_replays_the_boundary_if_the_anchor_was_deleted(self) -> None:
        same = _run(run_id="replacement")
        reused = _run(run_id="old", started_at=START + timedelta(seconds=1))
        earlier = _run(run_id="earlier", started_at=START - timedelta(microseconds=1))

        class History:
            async def print_history(
                self, *, since: datetime | None, limit: int
            ) -> HistoryPage:
                return HistoryPage((earlier, same, reused), complete=True)

        cursor = HistoryCursor.after(_run(run_id="old"))
        page = await cursor.read(History(), limit=3)

        assert page.runs == (same, reused)
        assert page.complete

    @pytest.mark.asyncio
    async def test_bounds_an_unresponsive_history_window(self) -> None:
        tied = _run(run_id="one")
        requested: list[int] = []

        class History:
            async def print_history(
                self, *, since: datetime | None, limit: int
            ) -> HistoryPage:
                requested.append(limit)
                return HistoryPage((tied,), complete=False)

        cursor = HistoryCursor.after(tied)
        with pytest.raises(ValueError, match="history"):
            await cursor.read(History(), limit=1)
        assert len(requested) <= 12

    @pytest.mark.asyncio
    async def test_preserves_a_timestamp_only_cursor(self) -> None:
        class History:
            async def print_history(
                self, *, since: datetime | None, limit: int
            ) -> HistoryPage:
                assert since == START
                assert limit == 50
                return HistoryPage((), complete=True)

        assert (await HistoryCursor.after(_run()).read(History(), limit=50)).complete
