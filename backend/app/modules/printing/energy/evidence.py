"""Resolve a physical attempt's electricity evidence without writing a receipt."""

from collections import Counter, defaultdict
from collections.abc import Iterable
from datetime import datetime
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from zoneinfo import ZoneInfoNotFoundError

from sqlalchemy import func, or_, union_all
from sqlmodel import Session, col, select

from app.core.time import ensure_utc
from app.db.models.energy import EnergyBinding, EnergyReading
from app.db.models.energy import Quantity as StoredQuantity
from app.db.models.energy_tariffs import EnergyTariff, TariffKind
from app.db.models.production_attempts import (
    ACTIVE,
    AttemptEnergySource,
    ProductionAttempt,
)
from app.modules.printing.energy import attribution as engine
from app.modules.printing.energy.observations import binding_from_row, reading_from_row
from app.modules.printing.energy.tariff_revisions import calendar_for, revision_at
from app.modules.printing.energy.tariffs import CalendarTariff, price_energy
from app.modules.printing.energy.units import MAX_VALUE, round_units
from app.modules.printing.print_durations import PrintTime, attempt_print_time
from app.schemas.attempt_receipts import EnergySummary
from app.schemas.energy_tariffs import TariffCalendar

_BINDING_LIMIT = 32
_READING_LIMIT = 50_000
_ATTEMPT_LIMIT = 512


def _instant(at: datetime) -> str:
    return ensure_utc(at).isoformat()


def _span(window: engine.Interval) -> dict[str, str]:
    return {"start": _instant(window.start), "end": _instant(window.end)}


def _window(start: datetime | None, end: datetime | None) -> engine.Interval | None:
    if start is None or end is None:
        return None
    start, end = (ensure_utc(at).replace(tzinfo=None) for at in (start, end))
    return engine.Interval(start, end) if start < end else None


def _nominal_seconds(
    attempt: ProductionAttempt, time: PrintTime, window: engine.Interval | None
) -> Decimal | None:
    """How long the printer drew its nominal power.

    Only a window that nobody watched can be shorter than the print.
    """
    if attempt.elapsed_known is False:
        return time.seconds
    if window is None or time.seconds is None:
        return None
    return min(time.seconds, Decimal(window.microseconds) / 1_000_000)


def _only_price(tariff: CalendarTariff) -> Decimal | None:
    """The price of every hour of every day, when there is just one."""
    days = [*tariff.weekdays, *(exception.bands for exception in tariff.exceptions)]
    prices = {band.rate_per_kwh for bands in days for band in bands}
    return prices.pop() if len(prices) == 1 else None


def _bindings(
    session: Session, printer_id: int, window: engine.Interval
) -> list[EnergyBinding]:
    start, end = col(EnergyBinding.started_at), col(EnergyBinding.ended_at)
    return list(
        session.exec(
            select(EnergyBinding)
            .where(
                col(EnergyBinding.printer_id) == printer_id,
                start < window.end,
                or_(end.is_(None), (end > window.start) & (end > start)),
            )
            .order_by(start, col(EnergyBinding.id))
            .limit(_BINDING_LIMIT + 1)
        )
    )


def _readings(
    session: Session, bindings: list[EnergyBinding], window: engine.Interval
) -> list[EnergyReading]:
    reading_id, observed = col(EnergyReading.id), col(EnergyReading.observed_at)
    queries = []
    for binding in bindings:
        for quantity, entity in (
            (StoredQuantity.ENERGY, binding.energy_entity),
            (StoredQuantity.POWER, binding.power_entity),
        ):
            if entity is None:
                continue
            start = max(binding.started_at, window.start)
            end = min(binding.ended_at or window.end, window.end)
            scope = [
                col(EnergyReading.binding_id) == binding.id,
                col(EnergyReading.quantity) == quantity,
                observed >= binding.started_at,
            ]
            if binding.ended_at is not None:
                scope.append(observed <= binding.ended_at)
            # Fetch the enclosing timestamps per quantity, including all
            # readings tied at an epoch transition. Long counter pairs can be
            # valid evidence, so a cadence-sized lookbehind would lose them.
            before = (
                select(observed)
                .where(*scope, observed <= start)
                .order_by(observed.desc())
                .limit(1)
                .scalar_subquery()
            )
            after = (
                select(observed)
                .where(*scope, observed >= end)
                .order_by(observed)
                .limit(1)
                .scalar_subquery()
            )
            queries.append(
                select(reading_id).where(
                    *scope,
                    observed.between(
                        func.coalesce(before, start), func.coalesce(after, end)
                    ),
                )
            )
    if not queries:
        return []
    # Each UNION branch is an indexed channel/time range. The extra row is
    # only a truncation flag and an incomplete input is never reconciled.
    ids = union_all(*queries).limit(_READING_LIMIT + 1).subquery()
    return list(session.exec(select(EnergyReading).join(ids, reading_id == ids.c.id)))


def _other_attempts(
    session: Session, target: engine.AttemptWindow, envelope: engine.Interval
) -> list[ProductionAttempt]:
    start, end = col(ProductionAttempt.started_at), col(ProductionAttempt.finished_at)
    return list(
        session.exec(
            select(ProductionAttempt)
            .where(
                col(ProductionAttempt.printer_id) == target.printer_id,
                col(ProductionAttempt.id) != target.attempt_id,
                start < envelope.end,
                or_(
                    end > envelope.start,
                    end.is_(None) & col(ProductionAttempt.state).in_(ACTIVE),
                ),
            )
            .order_by(start, col(ProductionAttempt.id))
            .limit(_ATTEMPT_LIMIT + 1)
        )
    )


def _neighbor(
    row: ProductionAttempt, envelope: engine.Interval
) -> engine.AttemptWindow:
    assert row.id is not None
    window = _window(row.started_at, row.finished_at)
    if row.finished_at is None and row.started_at is not None:
        # A known start with an unknown end can block exclusive attribution.
        # This provisional claim is never a measured duration for that attempt.
        start = ensure_utc(row.started_at).replace(tzinfo=None)
        if start < envelope.end:
            return engine.AttemptWindow(
                row.id,
                row.printer_id,
                engine.Interval(start, envelope.end),
                provisional=True,
            )
    return engine.AttemptWindow(row.id, row.printer_id, window)


def _reconcile(
    session: Session, target: engine.AttemptWindow
) -> tuple[engine.Attribution, str | None]:
    window = target.window
    if target.printer_id is None or window is None:
        return engine.attribute_energy((), (), [target]), None
    bindings = _bindings(session, target.printer_id, window)
    if len(bindings) > _BINDING_LIMIT:
        return engine.attribute_energy((), (), [target]), "bindings_truncated"
    rows = _readings(session, bindings, window)
    if len(rows) > _READING_LIMIT:
        return engine.attribute_energy((), (), [target]), "readings_truncated"
    starts = [row.requested_at or row.observed_at for row in rows]
    ends = [
        row.received_at if row.requested_at is not None else row.observed_at
        for row in rows
    ]
    envelope = engine.Interval(min([window.start, *starts]), max([window.end, *ends]))
    neighbors = _other_attempts(session, target, envelope)
    if len(neighbors) > _ATTEMPT_LIMIT:
        return engine.attribute_energy((), (), [target]), "attempts_truncated"
    try:
        # No verified printer-idle intervals are available in this store.
        result = engine.attribute_energy(
            [binding_from_row(row) for row in bindings],
            (reading_from_row(row) for row in rows),
            [target, *(_neighbor(row, envelope) for row in neighbors)],
            allow_query_windows=True,
        )
    except ValueError:
        # Contradictory stored bindings or invalid meter evidence require
        # review. Never price from a subset of those channels.
        return engine.attribute_energy((), (), [target]), "invalid_meter_evidence"
    return result, None


def _units(value: object, multiplier: int) -> int | None:
    if not isinstance(value, (int, float, str, Decimal)) or isinstance(value, bool):
        return None
    try:
        decimal = Decimal(str(value))
    except InvalidOperation:
        return None
    if not decimal.is_finite() or not 0 <= decimal <= MAX_VALUE:
        return None
    # Below half a unit at either conversion scale, even a Decimal with a
    # very small exponent rounds to zero without constructing a huge ratio.
    if decimal.is_zero() or decimal.adjusted() < -7:
        return 0
    units = round_units(Fraction(decimal) * multiplier)
    return units if units <= MAX_VALUE else None


def _provider_totals(attempt: ProductionAttempt) -> Iterable[engine.ProviderTotal]:
    assert attempt.id is not None
    provider = attempt.provider.value if attempt.provider is not None else "unknown"
    certified = (
        attempt.provider is not None
        and attempt.energy_source is AttemptEnergySource.PROVIDER_HISTORY
    )
    reported = _units(attempt.provider_energy_kwh, 1_000_000)
    if reported is not None:
        yield engine.ProviderTotal(
            attempt.id, provider, "provider_energy_kwh", "kWh", reported, certified
        )
    legacy = _units(attempt.energy_kwh, 1_000_000)
    if legacy is not None and legacy != reported:
        yield engine.ProviderTotal(
            attempt.id, provider, "energy_kwh", "kWh", legacy, False
        )


def _endpoint(reading: engine.Reading) -> dict[str, object]:
    endpoint = {
        "value": reading.value,
        "unit": reading.unit,
        "resolution": reading.resolution,
    }
    query = reading.query_window
    if query is None:
        return {**endpoint, "at": _instant(reading.observed_at)}
    return {
        **endpoint,
        "query_window": _span(query),
        "representative_at": _instant(reading.observed_at),
        "verified_time": False,
    }


def _series(segments: Iterable[engine.Segment]) -> dict[int, list[dict[str, object]]]:
    groups: dict[tuple[int, engine.Quantity, int], set[engine.Reading]] = defaultdict(
        set
    )
    for segment in segments:
        for reading in (segment.start_reading, segment.end_reading):
            groups[reading.binding_id, reading.quantity, reading.epoch].add(reading)
    result: dict[int, list[dict[str, object]]] = defaultdict(list)
    for (binding_id, quantity, epoch), readings in sorted(groups.items()):
        ordered = sorted(
            readings, key=lambda reading: (reading.observed_at, reading.id)
        )
        result[binding_id].append(
            {
                "quantity": quantity.value,
                "epoch": epoch,
                "normalized_unit": "mWh"
                if quantity is engine.Quantity.ENERGY
                else "mW",
                "readings": len(ordered),
                "first": _endpoint(ordered[0]),
                "last": _endpoint(ordered[-1]),
            }
        )
    return result


def _measurement(measurement: engine.Measurement) -> dict[str, object]:
    evidence: dict[str, object] = {
        "energy_mwh": measurement.energy_mwh,
        "covered_microseconds": measurement.covered_microseconds,
        "gaps": [_span(gap) for gap in measurement.gaps],
    }
    if any(segment.uses_query_time for segment in measurement.segments):
        evidence["time_quality"] = engine.Issue.QUERY_WINDOW.value
    return evidence


def _evidence(
    result: engine.Attribution,
    physical: engine.AttemptAttribution,
    choice: engine.Selection,
) -> dict[str, object]:
    series = _series(
        segment
        for segments in (
            *(balance.segments for balance in result.balances.values()),
            physical.power.segments,
        )
        for segment in segments
    )
    issues = Counter(
        (item.binding_id, item.quantity, item.issue) for item in result.diagnostics
    )
    return {
        "window": _span(physical.attempt.window) if physical.attempt.window else None,
        "provisional": physical.attempt.provisional,
        "counter": _measurement(physical.counter),
        "power": _measurement(physical.power),
        "channels": [
            {
                "binding_id": key,
                "epochs": series.get(key, []),
                "balance": {
                    "valid_mwh": balance.valid_mwh,
                    "printing_mwh": balance.printing_mwh,
                    "idle_mwh": balance.idle_mwh,
                    "other_mwh": balance.other_mwh,
                    "unassigned_mwh": balance.unassigned_mwh,
                },
            }
            for key, balance in result.balances.items()
        ],
        "issues": [
            {
                "binding_id": binding,
                "quantity": quantity.value,
                "code": issue.value,
                "count": count,
            }
            for (binding, quantity, issue), count in sorted(issues.items())
        ],
        "conflicts": [_span(conflict) for conflict in physical.physical_conflicts],
        "provider_totals": [
            {
                "provider": item.provider,
                "field": item.field,
                "unit": item.unit,
                "energy_mwh": item.energy_mwh,
                "certified": item.per_job,
            }
            for item in choice.provider_totals
        ],
        "discrepancies": [
            {
                "source": item.alternative.source.value,
                "difference_mwh": item.difference_mwh,
                "tolerance_mwh": str(item.tolerance_mwh),
            }
            for item in choice.discrepancies
        ],
    }


def _price(
    summary: EnergySummary,
    row: EnergyTariff,
    window: engine.Interval | None,
    selected: engine.Candidate | None,
    *,
    hours_known: bool,
) -> None:
    if row.kind is TariffKind.DISABLED:
        summary.evidence["tariff"] = {
            "kind": row.kind.value,
            "version": row.version,
            "effective_at": _instant(row.effective_at),
        }
        return
    config = TariffCalendar.model_validate(row.calendar)
    summary.tariff_version = row.version
    summary.tariff_currency = config.currency
    evidence = {
        "kind": row.kind.value,
        "version": row.version,
        "effective_at": _instant(row.effective_at),
        "schedule": config.model_dump(mode="json"),
    }
    summary.evidence["tariff"] = evidence
    segments = selected.segments if selected is not None else ()
    uses_query_time = any(segment.uses_query_time for segment in segments)
    try:
        tariff = calendar_for(row, config)
        charge = price_energy(
            tariff,
            summary.energy_mwh,
            window=window if hours_known else None,
            # A rate change can fall inside an endpoint's query window even
            # when it coincides with the representative time of a segment.
            segments=() if uses_query_time else segments,
            accepted_average_rate=None if hours_known else _only_price(tariff),
        )
    except ValueError, OverflowError, ZoneInfoNotFoundError:
        evidence.update(pending_reason="calendar_unpriceable", amount=None)
        summary.requires_review = True
        return
    by_rate: dict[Decimal, int] = defaultdict(int)
    for part in charge.parts:
        by_rate[part.rate_per_kwh] += part.energy_mwh
    if charge.applied_rate_per_kwh is not None and summary.energy_mwh is not None:
        by_rate[charge.applied_rate_per_kwh] = summary.energy_mwh
    summary.tariff_amount = charge.amount
    evidence.update(
        pending_reason=charge.pending_reason.value if charge.pending_reason else None,
        estimated=charge.estimated or (uses_query_time and charge.amount is not None),
        amount=format(charge.amount, "f") if charge.amount is not None else None,
        energy_by_rate=[
            {"rate_per_kwh": format(rate, "f"), "energy_mwh": mwh}
            for rate, mwh in sorted(by_rate.items())
        ],
    )


def summarize(session: Session, attempt: ProductionAttempt) -> EnergySummary:
    """Return one automatic result from a persisted attempt and its frozen terms."""
    with session.no_autoflush:
        if attempt.id is None:
            raise ValueError("energy summary requires a persisted attempt")
        time = attempt_print_time(attempt)
        window = _window(time.started_at, time.ended_at)
        target = engine.AttemptWindow(
            attempt.id,
            attempt.printer_id,
            window,
            provisional=attempt.state in ACTIVE,
        )
        result, issue = _reconcile(session, target)
        physical = result.attempts[target.attempt_id]
        rates = attempt.production_rates or {}
        printed_seconds = _nominal_seconds(attempt, time, window)
        choice = engine.select_energy(
            physical,
            provider_totals=_provider_totals(attempt),
            nominal_mw=_units(rates.get("power_watts"), 1_000)
            if printed_seconds is not None
            else None,
            printed_seconds=printed_seconds,
            window_is_print=time.seen_whole,
        )
        selected = choice.selected
        summary = EnergySummary(
            source=selected.source if selected is not None else None,
            energy_mwh=selected.energy_mwh if selected is not None else None,
            estimated=selected is not None
            and selected.source
            in (
                engine.Source.ESTIMATED_COUNTER,
                engine.Source.POWER,
                engine.Source.NOMINAL,
            ),
            requires_review=choice.requires_review or issue is not None,
            counter_mwh=physical.counter.energy_mwh,
            power_mwh=physical.power.energy_mwh,
            counter_coverage=float(physical.counter.coverage)
            if physical.counter.coverage is not None
            else None,
            power_coverage=float(physical.power.coverage)
            if physical.power.coverage is not None
            else None,
            alternatives={
                item.source.value: item.energy_mwh for item in choice.alternatives
            },
            diagnostics=sorted({item.issue.value for item in result.diagnostics}),
            evidence=_evidence(result, physical, choice),
        )
        if issue is not None:
            summary.diagnostics.append(issue)
            summary.evidence["input_issue"] = issue
        if attempt.printer_id is not None and attempt.started_at is not None:
            row = revision_at(session, attempt.printer_id, attempt.started_at)
            if row is not None:
                _price(
                    summary,
                    row,
                    None if target.provisional else window,
                    selected,
                    hours_known=target.provisional or time.seen_whole,
                )
        return summary
