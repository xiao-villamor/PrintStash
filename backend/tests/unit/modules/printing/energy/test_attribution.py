"""Attribution must conserve observed deltas and keep ambiguous time open.

Source selection must resolve alternatives without double-counting an attempt.
"""

from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from app.modules.printing.energy.attribution import (
    AttemptWindow,
    Binding,
    Correction,
    Destination,
    Interval,
    Issue,
    ProviderTotal,
    Quantity,
    Reading,
    Source,
    attribute_energy,
    select_energy,
)
from app.modules.printing.energy.providers import SourceUnit, normalize_reading

START = datetime(2026, 1, 1)
BINDING = Binding(
    id=1,
    connection_id=1,
    connection_version=1,
    printer_id=1,
    physical_id="outlet",
    started_at=START,
    energy_entity="energy",
    power_entity="power",
)


def window(start: int, end: int) -> Interval:
    return Interval(START + timedelta(seconds=start), START + timedelta(seconds=end))


def attempt(start: int = 0, end: int = 60, id: int = 1) -> AttemptWindow:
    return AttemptWindow(id, 1, window(start, end))


def reading(
    second: int, value: int, quantity: Quantity = Quantity.ENERGY, **changes
) -> Reading:
    at = START + timedelta(seconds=second)
    base = Reading(
        id=second + 1,
        binding_id=1,
        quantity=quantity,
        observed_at=at,
        received_at=at,
        source_key=str(second),
        epoch=0,
        value=value,
        unit="Wh" if quantity is Quantity.ENERGY else "W",
    )
    return replace(base, **changes)


def analyze(
    readings,
    attempts=(attempt(),),
    idle=(),
    bindings=(BINDING,),
    *,
    allow_query_windows=False,
):
    return attribute_energy(
        bindings,
        readings,
        attempts,
        idle_by_printer={1: idle},
        allow_query_windows=allow_query_windows,
    )


def query(start: int, end: int, value: int, quantity: Quantity) -> Reading:
    return reading(
        (start + end) // 2,
        value,
        quantity,
        requested_at=window(start, end).start,
        received_at=window(start, end).end,
        verified_time=False,
    )


def moonraker(value: int, field: str = "job_kwh") -> ProviderTotal:
    return ProviderTotal(1, "moonraker", field, "kWh", value, per_job=True)


class TestAttributeEnergy:
    def test_equates_kwh_with_wh_after_normalization(self):
        start = reading(0, normalize_reading("400", SourceUnit.WATT_HOUR))
        end = reading(
            60, normalize_reading("0.4", SourceUnit.KILOWATT_HOUR), unit="kWh"
        )
        result = analyze([start, end]).attempts[1].counter
        assert result.energy_mwh == 0
        assert result.coverage == 1

    @pytest.mark.parametrize(
        ("previous", "changed"),
        [
            (reading(0, 5000), reading(30, 200)),
            (reading(0, 100), reading(30, 200, epoch=1)),
            (reading(0, 100, unit="unknown"), reading(30, 200)),
            (reading(0, 100), reading(30, 4_000_000)),
        ],
    )
    def test_starts_fresh_after_a_counter_discontinuity(self, previous, changed):
        following = replace(reading(60, changed.value + 100), epoch=changed.epoch)
        result = analyze([previous, changed, following])
        assert result.balances[1].valid_mwh == 100
        assert result.attempts[1].counter.gaps == (window(0, 30),)

    def test_preserves_both_sides_of_an_explicit_epoch_boundary(self):
        points = [
            reading(0, 100),
            reading(30, 200),
            reading(30, 0, id=99, epoch=1),
            reading(60, 300, epoch=1),
        ]
        result = analyze(reversed(points))
        assert result.balances[1].valid_mwh == 400
        assert result.attempts[1].counter.coverage == 1

    def test_deduplicates_replayed_observations(self):
        start, end = reading(0, 100), reading(30, 500)
        replay = replace(end, id=99, received_at=START + timedelta(seconds=60))
        assert analyze([replay, end, start]) == analyze([start, end])

    def test_integrates_a_fresh_power_pair(self):
        result = analyze(
            [reading(0, 100_000, Quantity.POWER), reading(60, 140_000, Quantity.POWER)]
        )
        selected = select_energy(result.attempts[1]).selected
        assert selected is not None
        assert (selected.source, selected.energy_mwh) == (Source.POWER, 2000)

    def test_leaves_a_delta_spanning_two_attempts_unassigned(self):
        result = analyze(
            [reading(0, 0), reading(360, 500)], (attempt(0, 180), attempt(180, 360, 2))
        )
        assert result.balances[1].unassigned_mwh == 500
        assert result.attempts[1].counter.gaps == (window(0, 180),)
        assert result.attempts[2].counter.gaps == (window(180, 360),)

    def test_conserves_a_short_counter_split(self):
        result = analyze(
            [reading(0, 0), reading(60, 5)],
            (attempt(15, 45),),
            (window(0, 15), window(45, 60)),
        )
        balance = result.balances[1]
        assert (balance.valid_mwh, balance.printing_mwh, balance.idle_mwh) == (5, 3, 2)
        assert result.attempts[1].counter.segments[0].method is Source.ESTIMATED_COUNTER

    @pytest.mark.parametrize(
        ("end", "idle"), [(121, (window(0, 15), window(45, 121))), (60, ())]
    )
    def test_refuses_a_counter_split_without_sufficient_evidence(self, end, idle):
        result = analyze([reading(0, 0), reading(end, 500)], (attempt(15, 45),), idle)
        assert result.balances[1].unassigned_mwh == 500
        assert result.attempts[1].counter.energy_mwh is None

    def test_accounts_for_energy_outside_printing_without_claiming_idle(self):
        result = analyze([reading(0, 0), reading(60, 500)], ())
        balance = result.balances[1]
        assert (balance.other_mwh, balance.idle_mwh) == (500, 0)
        assert balance.segments[0].destination is Destination.OTHER

    @pytest.mark.parametrize(
        ("additions", "issue"),
        [
            ([reading(30, 150), reading(30, 151)], Issue.CONFLICT),
            ([reading(30, 150), reading(30, 151, source_key="other")], Issue.CONFLICT),
            ([reading(30, 150, verified_time=False)], Issue.UNVERIFIED_TIME),
            ([reading(31, 150, received_at=START)], Issue.FUTURE_TIME),
        ],
    )
    def test_isolates_uncertain_reports(self, additions, issue):
        result = analyze([reading(0, 10), *additions, reading(60, 500)])
        assert result.balances[1].valid_mwh == 0
        assert result.attempts[1].counter.gaps == (window(0, 60),)
        assert issue in {problem.issue for problem in result.diagnostics}

    @pytest.mark.parametrize("seconds", [(0,), (0, 61), (0, 181)])
    def test_reports_a_gap_outside_admissible_power_pairs(self, seconds):
        binding = replace(BINDING, publication_s=120) if seconds[-1] == 181 else BINDING
        result = analyze(
            [reading(second, 100_000, Quantity.POWER) for second in seconds],
            bindings=[binding],
        )
        assert result.attempts[1].power.energy_mwh is None
        assert result.attempts[1].power.gaps == (window(0, 60),)

    def test_clips_a_linear_power_pair_at_physical_boundaries(self):
        result = analyze(
            [reading(0, 100_000, Quantity.POWER), reading(60, 140_000, Quantity.POWER)],
            (attempt(30, 60),),
        )
        assert result.attempts[1].power.energy_mwh == 1083

    def test_combines_disjoint_replacement_bindings(self):
        at = window(0, 30).end
        old = replace(BINDING, ended_at=at)
        new = replace(BINDING, id=2, physical_id="new outlet", started_at=at)
        readings = [
            reading(0, 900),
            reading(30, 1000),
            reading(30, 10, id=99, binding_id=2),
            reading(60, 210, binding_id=2),
        ]
        result = analyze(readings, bindings=[new, old])
        assert result.attempts[1].counter.coverage == 1
        assert result.attempts[1].counter.energy_mwh == 300
        assert [result.balances[key].valid_mwh for key in (1, 2)] == [100, 200]

    def test_refuses_attribution_across_overlapping_attempt_claims(self):
        result = analyze(
            [reading(0, 0), reading(60, 500)], (attempt(), attempt(15, 45, 2))
        )
        assert result.balances[1].unassigned_mwh == 500
        assert result.attempts[1].counter.gaps == (window(0, 60),)
        assert result.attempts[2].counter.gaps == (window(15, 45),)

    @pytest.mark.parametrize(
        "duplicate",
        [
            replace(BINDING, id=2, physical_id="another outlet"),
            replace(BINDING, id=2, printer_id=2),
        ],
    )
    def test_refuses_overlapping_physical_bindings(self, duplicate):
        with pytest.raises(ValueError, match="overlapping bindings"):
            analyze([], bindings=[BINDING, duplicate])


class TestSelectEnergy:
    @pytest.mark.parametrize(
        ("counter", "derived", "provider", "expected"),
        [
            (True, False, True, Source.MEASURED_COUNTER),
            (True, True, True, Source.PROVIDER),
            (True, True, False, Source.ESTIMATED_COUNTER),
            (False, False, False, Source.POWER),
        ],
    )
    def test_selects_one_complete_source(self, counter, derived, provider, expected):
        readings = [
            reading(0, 100_000, Quantity.POWER),
            reading(60, 100_000, Quantity.POWER),
        ]
        if counter:
            readings.extend((reading(0, 0), reading(60, 1000)))
        result = analyze(readings, bindings=[replace(BINDING, derived=derived)])
        decision = select_energy(
            result.attempts[1], provider_totals=[moonraker(3000)] if provider else []
        )
        assert decision.selected is not None
        assert decision.selected.source is expected
        assert (
            decision.selected.energy_mwh
            == {
                Source.MEASURED_COUNTER: 1000,
                Source.ESTIMATED_COUNTER: 1000,
                Source.PROVIDER: 3000,
                Source.POWER: 1667,
            }[expected]
        )
        if provider and expected is not Source.PROVIDER:
            assert moonraker(3000) in decision.provider_totals

    @pytest.mark.parametrize("nominal", [None, 120_000])
    def test_keeps_partial_measurements_available_as_evidence(self, nominal):
        attribution = analyze([reading(0, 0), reading(30, 500)]).attempts[1]
        decision = select_energy(attribution, nominal_mw=nominal)
        assert attribution.counter.energy_mwh == 500
        assert attribution.counter.coverage == 0.5
        if nominal is None:
            assert decision.selected is None
        else:
            assert decision.selected is not None
            assert (decision.selected.source, decision.selected.energy_mwh) == (
                Source.NOMINAL,
                2000,
            )

    def test_requires_a_selector_for_ambiguous_provider_totals(self):
        attribution = analyze([]).attempts[1]
        totals = [moonraker(1000), moonraker(2000, "sensor_kwh")]
        assert select_energy(
            attribution, provider_totals=totals
        ).provider_choice_required
        selection = select_energy(
            attribution,
            provider_totals=totals,
            provider_selector=("moonraker", "sensor_kwh"),
        )
        assert selection.selected is not None
        assert selection.selected.energy_mwh == 2000

    @pytest.mark.parametrize(
        "changes", [{"per_job": False}, {"unit": "unknown"}, {"unit": None}]
    )
    def test_excludes_unqualified_provider_totals(self, changes):
        attribution = analyze([]).attempts[1]
        total = replace(moonraker(1000), **changes)
        decision = select_energy(attribution, provider_totals=[total])
        assert decision.selected is None
        assert decision.provider_totals == (total,)

    def test_retains_automatic_evidence_under_correction(self):
        attribution = analyze([]).attempts[1]
        original = select_energy(
            attribution, provider_totals=[moonraker(1000)]
        ).selected
        assert original is not None
        decision = select_energy(
            attribution,
            provider_totals=[moonraker(2000)],
            correction=Correction(7, 500, "Meter reviewed", original),
        )
        assert decision.selected is not None
        assert (decision.selected.source, decision.selected.energy_mwh) == (
            Source.MANUAL,
            500,
        )
        assert decision.original_automatic == original

    @pytest.mark.parametrize(
        ("measured", "resolution", "alternative", "alert"),
        [
            (20_000, 1, 40_000, False),
            (20_000, 1, 40_001, True),
            (300_000, 1, 330_000, False),
            (300_000, 1, 330_001, True),
            (100_000, 20_000, 140_000, False),
            (100_000, 20_000, 140_001, True),
        ],
    )
    def test_flags_discrepancies_above_the_largest_tolerance(
        self, measured, resolution, alternative, alert
    ):
        attribution = analyze(
            [reading(0, 0), reading(600, measured, resolution=resolution)],
            (attempt(0, 600),),
        ).attempts[1]
        decision = select_energy(attribution, provider_totals=[moonraker(alternative)])
        assert bool(decision.discrepancies) is alert

    def test_preserves_provider_evidence_with_unknown_physical_bounds(self):
        attribution = analyze([], (AttemptWindow(1, None, None),)).attempts[1]
        decision = select_energy(attribution, provider_totals=[moonraker(400_000)])
        assert attribution.counter.coverage is None
        assert decision.selected is not None
        assert (decision.selected.source, decision.selected.energy_mwh) == (
            Source.PROVIDER,
            400_000,
        )
        assert decision.selected.segments == ()

    @pytest.mark.parametrize("corrected", [False, True])
    def test_requires_review_for_conflicting_physical_claims(self, corrected):
        result = analyze(
            [reading(0, 0), reading(60, 500)], (attempt(), attempt(15, 45, 2))
        )
        correction = Correction(7, 500, "Meter reviewed", None) if corrected else None
        decision = select_energy(
            result.attempts[1], nominal_mw=120_000, correction=correction
        )
        assert decision.physical_conflicts == (window(15, 45),)
        assert decision.requires_review

    def test_keeps_provisional_windows_from_qualifying_as_complete_evidence(self):
        open_attempt = replace(attempt(), provisional=True)
        attribution = analyze(
            [reading(0, 0), reading(60, 1000)], (open_attempt,)
        ).attempts[1]
        assert attribution.counter.coverage == 1
        assert select_energy(attribution, nominal_mw=120_000).selected is None


class TestAttribution:
    @pytest.mark.parametrize("quantity", [Quantity.ENERGY, Quantity.POWER])
    def test_query_windows_require_explicit_estimation(self, quantity: Quantity):
        results = attribute_energy(
            [BINDING],
            [query(5, 7, 100, quantity), query(28, 30, 200, quantity)],
            [attempt()],
        )
        assert results.balances[1].segments == ()
        assert results.attempts[1].power.energy_mwh is None
        assert {diagnostic.issue for diagnostic in results.diagnostics} == {
            Issue.UNVERIFIED_TIME
        }

    def test_query_pair_cannot_cross_binding_boundary(
        self,
    ):
        boundary = window(0, 30).end
        old = replace(BINDING, ended_at=boundary)
        new = replace(BINDING, id=2, started_at=boundary)
        points = [
            query(5, 7, 100, Quantity.ENERGY),
            query(27, 31, 200, Quantity.ENERGY),
            replace(query(31, 33, 300, Quantity.ENERGY), binding_id=2),
        ]
        result = analyze(points, bindings=(old, new), allow_query_windows=True)
        assert result.attempts[1].counter.energy_mwh is None
        assert [entry.issue.value for entry in result.diagnostics].count(
            "query_window_boundary"
        ) == 1

    @pytest.mark.parametrize(
        ("start", "end", "issue"),
        [(2, 6, "query_window_overlap"), (60, 62, "power_gap")],
    )
    def test_power_pair_rejects_uncertain_or_excessive_gap(
        self, start: int, end: int, issue: str
    ):
        results = analyze(
            [
                query(0, 4, 120_000, Quantity.POWER),
                query(start, end, 120_000, Quantity.POWER),
            ],
            attempts=(attempt(4, 59),),
            allow_query_windows=True,
        )
        assert results.attempts[1].power.energy_mwh is None
        assert issue in {diagnostic.issue.value for diagnostic in results.diagnostics}
