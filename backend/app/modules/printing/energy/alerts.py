"""Evaluate printer-scoped notices without external delivery or commit."""

from bisect import bisect_right
from datetime import datetime, timedelta
from enum import Enum, auto
from fractions import Fraction
from zoneinfo import ZoneInfoNotFoundError

from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.core.time import ensure_utc, utcnow
from app.db.models import Printer, User
from app.db.models.energy import (
    EnergyBinding,
    EnergyConnection,
    EnergyHealth,
    EnergyReading,
    Quantity,
)
from app.db.models.energy_alerts import (
    EnergyAlertCostReference,
    EnergyAlertEpisode,
    EnergyAlertKind,
    EnergyAlertRule,
    EnergyIdleInterval,
)
from app.db.models.energy_tariffs import TariffKind
from app.db.models.production_attempts import ACTIVE, ProductionAttempt
from app.db.scopes import live
from app.db.transactions import begin_write, read_snapshot, rollback_on_failure
from app.modules.printing.energy import ErrorCode, attribution
from app.modules.printing.energy.bindings import require_printer
from app.modules.printing.energy.connections import require_admin
from app.modules.printing.energy.observations import binding_from_row, reading_from_row
from app.modules.printing.energy.tariff_revisions import calendar_for, revision_at
from app.modules.printing.energy.tariffs import calendar_rates
from app.modules.printing.expenses.money import Money
from app.schemas.energy_alerts import (
    AlertsRead,
    CostDeviationRule,
    CostReference,
    CredentialRule,
    EpisodeRead,
    HighIdleRule,
    MissingDataRule,
    RuleRead,
    RuleSettings,
    RuleWrite,
)
from app.schemas.energy_tariffs import TariffCalendar

_RECHECK = timedelta(minutes=1)
_MAX_RULES = 100
_MAX_READINGS = 3_000
_MAX_IDLE_INTERVALS = 1_500
_HISTORY_LIMIT = 25
_US_PER_HOUR = 3_600_000_000
_CREDENTIAL_ERRORS = (
    ErrorCode.AUTHENTICATION.value,
    ErrorCode.INVALID_CREDENTIAL.value,
)
_MONITORED = (EnergyHealth.CONNECTED, EnergyHealth.DELAYED, EnergyHealth.NO_DATA)


class Verdict(Enum):
    UNKNOWN = auto()
    HEALTHY = auto()
    TRIGGERED = auto()


def _utc_naive(at: datetime) -> datetime:
    return ensure_utc(at).replace(tzinfo=None)


def _rule_query(printer_id: int):
    return select(EnergyAlertRule).where(EnergyAlertRule.printer_id == printer_id)


def _references(session: Session, rule_id: int) -> list[EnergyAlertCostReference]:
    return list(
        session.exec(
            select(EnergyAlertCostReference)
            .where(col(EnergyAlertCostReference.rule_id) == rule_id)
            .order_by(col(EnergyAlertCostReference.currency))
        )
    )


def _project(
    kind: EnergyAlertKind,
    rule: EnergyAlertRule | None,
    references: list[EnergyAlertCostReference],
) -> RuleRead:
    enabled = rule.enabled if rule else False
    window = (
        rule.window_minutes
        if rule
        else (60 if kind == EnergyAlertKind.COST_DEVIATION else 15)
    )
    settings: RuleSettings
    match kind:
        case EnergyAlertKind.CREDENTIAL:
            settings = CredentialRule(kind=kind, enabled=enabled, window_minutes=window)
        case EnergyAlertKind.MISSING_DATA:
            settings = MissingDataRule(
                kind=kind, enabled=enabled, window_minutes=window
            )
        case EnergyAlertKind.HIGH_IDLE | EnergyAlertKind.COST_DEVIATION:
            coverage = rule.min_coverage_percent if rule else 80
            threshold = rule.threshold if rule else 25
            assert threshold is not None
            if kind == EnergyAlertKind.HIGH_IDLE:
                settings = HighIdleRule(
                    kind=kind,
                    enabled=enabled,
                    window_minutes=window,
                    min_coverage_percent=coverage,
                    threshold=threshold,
                )
            else:
                settings = CostDeviationRule(
                    kind=kind,
                    enabled=enabled,
                    window_minutes=window,
                    min_coverage_percent=coverage,
                    threshold=threshold,
                    references=[
                        CostReference(
                            currency=item.currency,
                            amount_per_hour=Money(
                                item.currency, item.micros_per_hour
                            ).decimal,
                        )
                        for item in references
                    ],
                )
    return RuleRead(version=rule.version if rule else None, settings=settings)


def read(session: Session, printer_id: int) -> AlertsRead:
    with read_snapshot(session):
        require_printer(session, printer_id)
        stored = {row.kind: row for row in session.exec(_rule_query(printer_id))}
        cost = stored.get(EnergyAlertKind.COST_DEVIATION)
        references = (
            _references(session, cost.id) if cost and cost.id is not None else []
        )
        # An active episode is always shown ahead of the newest recoveries.
        episodes = session.exec(
            select(EnergyAlertRule.kind, EnergyAlertEpisode)
            .join(
                EnergyAlertRule,
                col(EnergyAlertEpisode.rule_id) == col(EnergyAlertRule.id),
            )
            .where(
                EnergyAlertRule.printer_id == printer_id,
                col(EnergyAlertRule.enabled)
                | col(EnergyAlertEpisode.recovered_at).is_not(None),
            )
            .order_by(
                col(EnergyAlertEpisode.recovered_at).is_(None).desc(),
                col(EnergyAlertEpisode.opened_at).desc(),
                col(EnergyAlertEpisode.id).desc(),
            )
            .limit(_HISTORY_LIMIT)
        )
        return AlertsRead(
            rules=[
                _project(kind, stored.get(kind), references) for kind in EnergyAlertKind
            ],
            episodes=[
                EpisodeRead(
                    kind=EnergyAlertKind(kind),
                    opened_at=ensure_utc(episode.opened_at),
                    recovered_at=ensure_utc(episode.recovered_at)
                    if episode.recovered_at is not None
                    else None,
                )
                for kind, episode in episodes
            ],
        )


def _replace_references(
    session: Session, rule_id: int, settings: CostDeviationRule, now: datetime
) -> list[EnergyAlertCostReference]:
    current = {row.currency: row for row in _references(session, rule_id)}
    result = []
    for item in sorted(settings.references, key=lambda item: item.currency):
        amount = Money.from_decimal(item.currency, item.amount_per_hour)
        row = current.pop(item.currency, None)
        if row is None:
            row = EnergyAlertCostReference(
                rule_id=rule_id,
                currency=item.currency,
                micros_per_hour=amount.micros,
                effective_at=now,
            )
        elif row.micros_per_hour != amount.micros:
            row.micros_per_hour = amount.micros
            row.effective_at = now
        session.add(row)
        result.append(row)
    for row in current.values():
        session.delete(row)
    return result


def configure(
    session: Session, actor: User, printer_id: int, payload: RuleWrite
) -> RuleRead:
    with rollback_on_failure(session):
        actor_id = require_admin(session, actor)
        # Lock the printer even for a first opt-in, when no rule row exists.
        require_printer(session, printer_id, lock=True)
        settings = payload.settings
        rule = session.exec(
            _rule_query(printer_id)
            .where(EnergyAlertRule.kind == settings.kind)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).one_or_none()
        if (rule.version if rule else None) != payload.previous_version:
            raise OperationError("energy_alert_rule_changed", kind=ErrorKind.CONFLICT)
        now = _utc_naive(utcnow())
        coverage = (
            settings.min_coverage_percent
            if isinstance(settings, (HighIdleRule, CostDeviationRule))
            else 100
        )
        threshold = (
            settings.threshold
            if isinstance(settings, (HighIdleRule, CostDeviationRule))
            else None
        )
        if rule is None:
            rule = EnergyAlertRule(
                printer_id=printer_id,
                kind=settings.kind,
                enabled=settings.enabled,
                version=1,
                window_minutes=settings.window_minutes,
                min_coverage_percent=coverage,
                threshold=threshold,
                created_at=now,
                updated_at=now,
                updated_by=actor_id,
                next_evaluation_at=now,
            )
        else:
            rule.version += 1
            rule.enabled = settings.enabled
            rule.window_minutes = settings.window_minutes
            rule.min_coverage_percent = coverage
            rule.threshold = threshold
            rule.updated_at = now
            rule.updated_by = actor_id
            rule.next_evaluation_at = now
            rule.condition_since = rule.condition_key = None
        session.add(rule)
        session.flush()
        assert rule.id is not None
        references = (
            _replace_references(session, rule.id, settings, now)
            if isinstance(settings, CostDeviationRule)
            else []
        )
        receipt = _project(rule.kind, rule, references)
        session.commit()
        return receipt


def _meter(
    session: Session, printer_id: int
) -> tuple[EnergyBinding, EnergyConnection] | None:
    result = session.exec(
        select(EnergyBinding, EnergyConnection)
        .join(
            EnergyConnection,
            col(EnergyBinding.connection_id) == col(EnergyConnection.id),
        )
        .where(
            EnergyBinding.printer_id == printer_id,
            col(EnergyBinding.ended_at).is_(None),
            col(EnergyBinding.connection_version) == col(EnergyConnection.version),
        )
        .execution_options(populate_existing=True)
    ).one_or_none()
    if result is None:
        return None
    binding, connection = result
    return binding, connection


def _credential(
    rule: EnergyAlertRule,
    meter: tuple[EnergyBinding, EnergyConnection] | None,
    now: datetime,
) -> Verdict:
    if meter is not None:
        binding, connection = meter
        if (
            binding.started_at <= now
            and binding.health
            not in (EnergyHealth.REVIEW, EnergyHealth.PAUSED, EnergyHealth.RETIRED)
            and connection.health == EnergyHealth.UNAUTHORIZED
            and connection.error_code in _CREDENTIAL_ERRORS
        ):
            key = f"{binding.id}/{connection.version}"
            if rule.condition_key != key or rule.condition_since is None:
                rule.condition_key, rule.condition_since = key, now
            if now - rule.condition_since >= timedelta(minutes=rule.window_minutes):
                return Verdict.TRIGGERED
            return Verdict.UNKNOWN
        last_success = connection.last_success
        healthy = (
            binding.started_at <= now
            and connection.health == EnergyHealth.CONNECTED
            and last_success is not None
            and max(binding.started_at, connection.updated_at) <= last_success <= now
        )
    else:
        healthy = False
    rule.condition_key = rule.condition_since = None
    return Verdict.HEALTHY if healthy else Verdict.UNKNOWN


def _missing_data(
    rule: EnergyAlertRule, binding: EnergyBinding, window: attribution.Interval
) -> Verdict:
    success = binding.last_success
    if success is not None:
        if success > window.end:
            return Verdict.UNKNOWN
        if success >= max(binding.started_at, window.start):
            return Verdict.HEALTHY
    # Grace for a new binding or newly configured rule.
    if max(binding.started_at, rule.updated_at) <= window.start:
        return Verdict.TRIGGERED
    return Verdict.UNKNOWN


def _segments(
    session: Session, binding: EnergyBinding, window: attribution.Interval
) -> tuple[attribution.Segment, ...]:
    if binding.energy_entity is None or binding.derived:
        return ()
    rows = list(
        session.exec(
            select(EnergyReading)
            .where(
                EnergyReading.binding_id == binding.id,
                EnergyReading.quantity == Quantity.ENERGY,
                col(EnergyReading.observed_at).between(window.start, window.end),
                col(EnergyReading.received_at) <= window.end,
            )
            .order_by(col(EnergyReading.observed_at), col(EnergyReading.id))
            .limit(_MAX_READINGS + 1)
        )
    )
    if len(rows) > _MAX_READINGS:
        return ()
    try:
        channel = binding_from_row(binding)
        result = attribution.attribute_energy(
            [channel], map(reading_from_row, rows), ()
        )
    except ValueError:
        return ()
    max_gap = timedelta(
        seconds=min(2 * max(binding.cadence_s, binding.publication_s, 120), 360)
    )
    return tuple(
        segment
        for segment in result.balances[channel.id].segments
        if segment.method == attribution.Source.MEASURED_COUNTER
        and segment.window.end - segment.window.start <= max_gap
    )


def _idle_intervals(
    session: Session, printer_id: int, window: attribution.Interval
) -> list[attribution.Interval]:
    start, end = col(EnergyIdleInterval.started_at), col(EnergyIdleInterval.ended_at)
    attempt_start = col(ProductionAttempt.started_at)
    attempt_end = col(ProductionAttempt.finished_at)
    overlaps_print = (
        select(col(ProductionAttempt.id))
        .where(
            col(ProductionAttempt.printer_id) == printer_id,
            (attempt_start < end) | attempt_start.is_(None),
            (attempt_end > start)
            | (attempt_end.is_(None) & col(ProductionAttempt.state).in_(ACTIVE)),
        )
        .exists()
    )
    rows = list(
        session.exec(
            select(start, end)
            .where(
                col(EnergyIdleInterval.printer_id) == printer_id,
                start < window.end,
                end > window.start,
                end <= window.end,
                ~overlaps_print,
            )
            .order_by(start, end)
            .limit(_MAX_IDLE_INTERVALS + 1)
        )
    )
    if len(rows) > _MAX_IDLE_INTERVALS:
        return []
    merged: list[attribution.Interval] = []
    for start_at, end_at in rows:
        if merged and merged[-1].end >= start_at:
            previous = merged.pop()
            start_at, end_at = previous.start, max(previous.end, end_at)
        merged.append(attribution.Interval(start_at, end_at))
    return merged


def _bounds(segment: attribution.Segment) -> tuple[int, int]:
    # Counter quantization can decide the comparison at the threshold. Only
    # classify a condition when the whole possible range is on one side.
    uncertainty = max(segment.start_reading.resolution, segment.end_reading.resolution)
    return max(0, segment.energy_mwh - uncertainty), segment.energy_mwh + uncertainty


def _enough(rule: EnergyAlertRule, window: attribution.Interval, covered: int) -> bool:
    return covered * 100 >= window.microseconds * rule.min_coverage_percent


def _idle(
    session: Session,
    rule: EnergyAlertRule,
    binding: EnergyBinding,
    window: attribution.Interval,
) -> Verdict:
    idle = _idle_intervals(session, rule.printer_id, window)
    if not idle:
        return Verdict.UNKNOWN
    starts = [item.start for item in idle]
    low = high = covered = 0
    for segment in _segments(session, binding, window):
        index = bisect_right(starts, segment.window.start) - 1
        if index < 0 or segment.window.end > idle[index].end:
            continue
        minimum, maximum = _bounds(segment)
        low += minimum
        high += maximum
        covered += segment.window.microseconds
    if not _enough(rule, window, covered):
        return Verdict.UNKNOWN
    assert rule.threshold is not None
    threshold = rule.threshold * 1_000 * covered
    if low * _US_PER_HOUR > threshold:
        return Verdict.TRIGGERED
    return Verdict.HEALTHY if high * _US_PER_HOUR <= threshold else Verdict.UNKNOWN


def _cost(
    session: Session,
    rule: EnergyAlertRule,
    binding: EnergyBinding,
    window: attribution.Interval,
) -> Verdict:
    revision = revision_at(session, rule.printer_id, window.start)
    if revision is None or revision.kind != TariffKind.CALENDAR:
        return Verdict.UNKNOWN
    last = revision_at(session, rule.printer_id, window.end - timedelta(microseconds=1))
    if last is None or last.version != revision.version:
        return Verdict.UNKNOWN
    try:
        config = TariffCalendar.model_validate(revision.calendar)
        reference = session.get(
            EnergyAlertCostReference, (rule.id, config.currency), populate_existing=True
        )
        if reference is None or reference.effective_at > window.start:
            return Verdict.UNKNOWN
        rates = calendar_rates(calendar_for(revision, config), window)
    except ValueError, OverflowError, ZoneInfoNotFoundError:
        return Verdict.UNKNOWN

    ends = [rate.window.end for rate in rates]
    low = high = Fraction(0)
    covered = 0
    for segment in _segments(session, binding, window):
        start = bisect_right(ends, segment.window.start)
        end = bisect_right(ends, segment.window.end - timedelta(microseconds=1))
        prices = [Fraction(rate.price) for rate in rates[start : end + 1]]
        minimum, maximum = _bounds(segment)
        # mWh per kWh and monetary micros per currency unit cancel. A pair
        # crossing a price change gives bounds, without assuming when it drew.
        low += minimum * min(prices)
        high += maximum * max(prices)
        covered += segment.window.microseconds
    if not _enough(rule, window, covered):
        return Verdict.UNKNOWN
    assert rule.threshold is not None
    base = Fraction(reference.micros_per_hour * covered, _US_PER_HOUR)
    tolerance = base * rule.threshold / 100
    lower, upper = base - tolerance, base + tolerance
    if low > upper or high < lower:
        return Verdict.TRIGGERED
    return Verdict.HEALTHY if lower <= low <= high <= upper else Verdict.UNKNOWN


def _verdict(session: Session, rule: EnergyAlertRule, now: datetime) -> Verdict:
    meter = _meter(session, rule.printer_id)
    if rule.kind == EnergyAlertKind.CREDENTIAL:
        return _credential(rule, meter, now)
    if meter is None:
        return Verdict.UNKNOWN
    binding, connection = meter
    if (
        binding.started_at > now
        or binding.health not in _MONITORED
        or connection.health not in _MONITORED
    ):
        return Verdict.UNKNOWN
    window = attribution.Interval(now - timedelta(minutes=rule.window_minutes), now)
    if rule.kind == EnergyAlertKind.MISSING_DATA:
        return _missing_data(rule, binding, window)
    if rule.kind == EnergyAlertKind.HIGH_IDLE:
        return _idle(session, rule, binding, window)
    return _cost(session, rule, binding, window)


def evaluate(session: Session, *, now: datetime, limit: int = 50) -> dict[str, int]:
    """Stage at most limit due rules (hard cap 100); the Job owns transaction outcome."""
    counts = dict(evaluated=0, opened=0, recovered=0, unknown=0)
    if limit <= 0:
        return counts
    now = _utc_naive(now)
    begin_write(session, immediate=True)
    rules = list(
        session.exec(
            select(EnergyAlertRule)
            .join(Printer, col(EnergyAlertRule.printer_id) == col(Printer.id))
            .where(
                col(EnergyAlertRule.enabled),
                col(EnergyAlertRule.next_evaluation_at) <= now,
                live(Printer),
            )
            .order_by(col(EnergyAlertRule.next_evaluation_at), col(EnergyAlertRule.id))
            .limit(min(limit, _MAX_RULES))
            .with_for_update(of=EnergyAlertRule, skip_locked=True)
            .execution_options(populate_existing=True)
        )
    )
    for rule in rules:
        assert rule.id is not None
        verdict = _verdict(session, rule, now)
        rule.next_evaluation_at = now + _RECHECK
        session.add(rule)
        counts["evaluated"] += 1
        if verdict == Verdict.UNKNOWN:
            counts["unknown"] += 1
            continue
        episode = session.exec(
            select(EnergyAlertEpisode).where(
                col(EnergyAlertEpisode.rule_id) == rule.id,
                col(EnergyAlertEpisode.recovered_at).is_(None),
            )
        ).one_or_none()
        if verdict == Verdict.TRIGGERED and episode is None:
            session.add(EnergyAlertEpisode(rule_id=rule.id, opened_at=now))
            counts["opened"] += 1
        elif verdict == Verdict.HEALTHY and episode is not None:
            episode.recovered_at = now
            session.add(episode)
            counts["recovered"] += 1
    session.flush()
    return counts
