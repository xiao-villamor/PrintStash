"""Attribute resolved electrical observations without persistence or a system clock."""

from bisect import bisect_right
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from fractions import Fraction
from itertools import pairwise

from .units import MAX_VALUE, require_naive_utc, require_nonnegative_units, round_units

_US_PER_SECOND = 1_000_000
_US_PER_HOUR = 3600 * _US_PER_SECOND


def _microseconds(delta: timedelta) -> int:
    return delta // timedelta(microseconds=1)


class Quantity(StrEnum):
    POWER = "power"
    ENERGY = "energy"


_UNITS = {
    Quantity.POWER: frozenset({"mW", "W", "kW"}),
    Quantity.ENERGY: frozenset({"mWh", "Wh", "kWh"}),
}


class Source(StrEnum):
    MEASURED_COUNTER = "measured_counter"
    PROVIDER = "provider"
    ESTIMATED_COUNTER = "estimated_counter"
    POWER = "power"
    NOMINAL = "nominal"
    MANUAL = "manual"


class Destination(StrEnum):
    PRINT = "print"
    IDLE = "idle"
    OTHER = "other"
    UNASSIGNED = "unassigned"


class Issue(StrEnum):
    CONFLICT = "conflict"
    UNVERIFIED_TIME = "unverified_time"
    QUERY_WINDOW = "query_window"
    QUERY_WINDOW_BOUNDARY = "query_window_boundary"
    QUERY_WINDOW_OVERLAP = "query_window_overlap"
    FUTURE_TIME = "future_time"
    INCOMPATIBLE_UNIT = "incompatible_unit"
    EPOCH_CHANGED = "epoch_changed"
    COUNTER_DECREASED = "counter_decreased"
    POWER_LIMIT = "power_limit"
    POWER_GAP = "power_gap"


@dataclass(frozen=True, slots=True, order=True)
class Interval:
    start: datetime
    end: datetime

    def __post_init__(self) -> None:
        require_naive_utc(self.start)
        require_naive_utc(self.end)
        if self.end <= self.start:
            raise ValueError("interval must have positive duration")

    @property
    def microseconds(self) -> int:
        return _microseconds(self.end - self.start)


@dataclass(frozen=True, slots=True, kw_only=True)
class Binding:
    """Projection of a persisted EnergyBinding with an assigned row ID."""

    id: int
    connection_id: int
    connection_version: int
    printer_id: int | None
    physical_id: str
    started_at: datetime
    power_entity: str | None = None
    energy_entity: str | None = None
    derived: bool = False
    confirmed_total: bool = False
    cadence_s: int = 30
    publication_s: int = 30
    max_power_w: int = 3600
    fingerprint: str | None = None
    health: str = "connected"
    last_success: datetime | None = None
    error_code: str | None = None
    ended_at: datetime | None = None
    created_by: int | None = None

    def __post_init__(self) -> None:
        require_naive_utc(self.started_at)
        if self.ended_at is not None:
            require_naive_utc(self.ended_at)
            if self.ended_at < self.started_at:
                raise ValueError("binding ends before it starts")
        if self.last_success is not None:
            require_naive_utc(self.last_success)
        if self.cadence_s not in (5, 15, 30, 60) or self.publication_s <= 0:
            raise ValueError("invalid binding cadence")
        if self.max_power_w <= 0 or self.max_power_w > MAX_VALUE // 1000:
            raise ValueError("invalid binding power limit")
        if self.power_entity is None and self.energy_entity is None:
            raise ValueError("binding requires an energy or power entity")


@dataclass(frozen=True, slots=True, kw_only=True)
class Reading:
    """Projection of EnergyReading. Value and resolution are already in mW or mWh."""

    id: int
    binding_id: int
    quantity: Quantity
    observed_at: datetime
    received_at: datetime
    source_key: str
    epoch: int
    value: int
    unit: str
    resolution: int = 1
    verified_time: bool = True
    requested_at: datetime | None = None

    def __post_init__(self) -> None:
        require_naive_utc(self.observed_at)
        require_naive_utc(self.received_at)
        require_nonnegative_units(self.value)
        require_nonnegative_units(self.epoch)
        require_nonnegative_units(self.resolution)
        if not self.resolution or not self.source_key:
            raise ValueError("reading requires positive resolution and source identity")
        query = self.query_window
        if query is not None and (
            self.verified_time
            or self.observed_at != query.start + (query.end - query.start) / 2
        ):
            raise ValueError("query readings require an unverified midpoint")

    @property
    def query_window(self) -> Interval | None:
        if self.requested_at is None:
            return None
        return Interval(self.requested_at, self.received_at)


@dataclass(frozen=True, slots=True)
class AttemptWindow:
    attempt_id: int
    printer_id: int | None
    window: Interval | None
    provisional: bool = False


@dataclass(frozen=True, slots=True)
class Diagnostic:
    binding_id: int
    quantity: Quantity
    observed_at: datetime
    issue: Issue


@dataclass(frozen=True, slots=True)
class Segment:
    window: Interval
    start_reading: Reading
    end_reading: Reading
    energy_mwh: int
    method: Source
    destination: Destination
    attempt_id: int | None
    can_split: bool

    @property
    def uses_query_time(self) -> bool:
        return self.start_reading.requested_at is not None

    def weight(self, window: Interval) -> Fraction:
        """Relative temporal weight from a valid pair, before mWh quantization."""
        if not self.window.start <= window.start < window.end <= self.window.end:
            raise ValueError("split must be within its segment")
        if window != self.window and not self.can_split:
            raise ValueError("segment lacks temporal evidence for a split")
        if self.method is Source.POWER:
            return _power_mass(self.start_reading, self.end_reading, window)
        return Fraction(window.microseconds)


@dataclass(frozen=True, slots=True)
class Measurement:
    energy_mwh: int | None
    segments: tuple[Segment, ...]
    covered_microseconds: int
    coverage: Fraction | None
    gaps: tuple[Interval, ...]

    @property
    def complete(self) -> bool:
        return self.coverage == 1


@dataclass(frozen=True, slots=True)
class AttemptAttribution:
    attempt: AttemptWindow
    counter: Measurement
    power: Measurement
    physical_conflicts: tuple[Interval, ...]


@dataclass(frozen=True, slots=True)
class ChannelBalance:
    binding: Binding
    valid_mwh: int
    printing_mwh: int
    idle_mwh: int
    other_mwh: int
    unassigned_mwh: int
    segments: tuple[Segment, ...]


@dataclass(frozen=True, slots=True)
class Attribution:
    attempts: Mapping[int, AttemptAttribution]
    balances: Mapping[int, ChannelBalance]
    diagnostics: tuple[Diagnostic, ...]


@dataclass(frozen=True, slots=True)
class _Target:
    destination: Destination
    attempt_id: int | None = None


_OTHER = _Target(Destination.OTHER)
_IDLE = _Target(Destination.IDLE)
_UNASSIGNED = _Target(Destination.UNASSIGNED)


@dataclass(frozen=True, slots=True)
class _Span:
    window: Interval
    target: _Target


class _Timeline:
    def __init__(self, windows: Iterable[_Span]) -> None:
        events: dict[datetime, list[tuple[_Target, int]]] = defaultdict(list)
        for span in windows:
            events[span.window.start].append((span.target, 1))
            events[span.window.end].append((span.target, -1))
        times = sorted(events)
        spans: list[_Span] = []
        active: dict[_Target, int] = {}
        for start, end in pairwise(times):
            for target, change in events[start]:
                count = active.get(target, 0) + change
                if count:
                    active[target] = count
                else:
                    active.pop(target, None)
            if len(active) > 1:
                target = _UNASSIGNED
            else:
                target = next(iter(active), _OTHER)
            if spans and spans[-1].target == target:
                start = spans.pop().window.start
            spans.append(_Span(Interval(start, end), target))
        self.spans = spans
        self.ends = [span.window.end for span in spans]

    def partition(self, window: Interval) -> list[_Span]:
        result: list[_Span] = []
        start = window.start
        index = bisect_right(self.ends, start)
        while index < len(self.spans) and start < window.end:
            span = self.spans[index]
            if start < span.window.start:
                other_end = min(span.window.start, window.end)
                result.append(_Span(Interval(start, other_end), _OTHER))
                start = other_end
            if start < window.end:
                end = min(span.window.end, window.end)
                result.append(_Span(Interval(start, end), span.target))
                start = end
            index += 1
        if start < window.end:
            result.append(_Span(Interval(start, window.end), _OTHER))
        return result


def _validate_bindings(bindings: Sequence[Binding]) -> dict[int, Binding]:
    by_id: dict[int, Binding] = {}
    latest_by_printer: dict[int, Binding] = {}
    latest_by_physical: dict[str, Binding] = {}
    for binding in sorted(bindings, key=lambda item: (item.started_at, item.id)):
        if binding.id in by_id:
            raise ValueError("duplicate binding ID")
        by_id[binding.id] = binding
        if binding.started_at == binding.ended_at:
            continue
        physical = latest_by_physical.get(binding.physical_id)
        printer = None
        if binding.printer_id is not None:
            printer = latest_by_printer.get(binding.printer_id)
            latest_by_printer[binding.printer_id] = binding
        for previous in (physical, printer):
            if previous is not None and (
                previous.ended_at is None or previous.ended_at > binding.started_at
            ):
                raise ValueError(
                    "overlapping bindings for one printer or physical channel"
                )
        latest_by_physical[binding.physical_id] = binding
    return by_id


def _report_facts(reading: Reading) -> tuple[datetime, int, int, str, Interval | None]:
    # The persisted value is normalized. Wh and kWh carry the same physical unit.
    unit = (
        reading.quantity.value
        if reading.unit in _UNITS[reading.quantity]
        else reading.unit
    )
    return (
        reading.observed_at,
        reading.value,
        reading.resolution,
        unit,
        reading.query_window,
    )


def _ordered_observations(
    reports: Sequence[Reading], *, allow_query_windows: bool
) -> Iterable[tuple[datetime, Reading | Issue]]:
    identities: dict[tuple[int, str], list[Reading]] = defaultdict(list)
    for report in reports:
        identities[report.epoch, report.source_key].append(report)
    times: dict[tuple[datetime, int], list[Reading]] = defaultdict(list)
    conflicts: set[tuple[datetime, int]] = set()
    for observations in identities.values():
        if len({_report_facts(report) for report in observations}) > 1:
            conflicts.update(
                (report.observed_at, report.epoch) for report in observations
            )
        else:
            report = min(
                observations,
                key=lambda row: (row.received_at, row.id, row.unit, row.verified_time),
            )
            times[report.observed_at, report.epoch].append(report)

    # Explicit epochs may meet at the same instant, with independent endpoints
    # on either side. An epoch change always prevents bridging the two.
    for key in sorted(times.keys() | conflicts):
        at, _ = key
        matching = times[key]
        if key in conflicts or len({_report_facts(row) for row in matching}) > 1:
            yield at, Issue.CONFLICT
            continue
        # Identical observations at the same instant still represent one endpoint.
        report = min(
            matching,
            key=lambda row: (
                row.received_at,
                row.id,
                row.source_key,
                row.verified_time,
            ),
        )
        if not report.verified_time and (
            not allow_query_windows or report.requested_at is None
        ):
            yield at, Issue.UNVERIFIED_TIME
        elif at - report.received_at > timedelta(seconds=30):
            yield at, Issue.FUTURE_TIME
        elif report.unit not in _UNITS[report.quantity]:
            yield at, Issue.INCOMPATIBLE_UNIT
        else:
            yield at, report


def _pairs(
    binding: Binding,
    quantity: Quantity,
    reports: Sequence[Reading],
    diagnostics: list[Diagnostic],
    *,
    allow_query_windows: bool = False,
) -> Iterable[tuple[Reading, Reading]]:
    previous: Reading | None = None
    max_mw = binding.max_power_w * 1000
    max_gap = min(2 * max(binding.cadence_s, binding.publication_s), 180)
    for at, report in _ordered_observations(
        reports, allow_query_windows=allow_query_windows
    ):
        if isinstance(report, Issue):
            diagnostics.append(Diagnostic(binding.id, quantity, at, report))
            previous = None
            continue
        query = report.query_window
        if query is not None:
            diagnostics.append(Diagnostic(binding.id, quantity, at, Issue.QUERY_WINDOW))
            if query.start < binding.started_at or (
                binding.ended_at is not None and query.end > binding.ended_at
            ):
                diagnostics.append(
                    Diagnostic(binding.id, quantity, at, Issue.QUERY_WINDOW_BOUNDARY)
                )
                previous = None
                continue
        if quantity is Quantity.POWER and report.value > max_mw + report.resolution:
            diagnostics.append(Diagnostic(binding.id, quantity, at, Issue.POWER_LIMIT))
            previous = None
            continue
        if previous is not None:
            earlier = previous.query_window
            elapsed_us = _microseconds(at - previous.observed_at)
            delta = report.value - previous.value
            issue = None
            if earlier is not None and query is not None:
                # The upper duration bounds both counter plausibility and
                # the maximum gap over which power may be interpolated.
                elapsed_us = _microseconds(query.end - earlier.start)
            if previous.epoch != report.epoch:
                issue = Issue.EPOCH_CHANGED
            elif (earlier is None) != (query is None):
                issue = Issue.UNVERIFIED_TIME
            elif (
                earlier is not None and query is not None and earlier.end > query.start
            ):
                issue = Issue.QUERY_WINDOW_OVERLAP
            elif quantity is Quantity.POWER and elapsed_us > max_gap * _US_PER_SECOND:
                issue = Issue.POWER_GAP
            elif quantity is Quantity.ENERGY:
                tolerance = max(previous.resolution, report.resolution)
                if delta < 0:
                    issue = Issue.COUNTER_DECREASED
                elif (delta - tolerance) * _US_PER_HOUR > max_mw * elapsed_us:
                    issue = Issue.POWER_LIMIT
            if issue is None:
                yield previous, report
            else:
                diagnostics.append(Diagnostic(binding.id, quantity, at, issue))
        previous = report


def _counter_segments(
    binding: Binding,
    timeline: _Timeline,
    first: Reading,
    last: Reading,
    diagnostics: list[Diagnostic],
) -> Iterable[Segment]:
    window = Interval(first.observed_at, last.observed_at)
    delta = last.value - first.value
    if first.requested_at is not None:
        # A query delta can belong to a destination only if the entire range
        # of possible endpoint times belongs to that same destination.
        spans = timeline.partition(Interval(first.requested_at, last.received_at))
        target = spans[0].target if len(spans) == 1 else _UNASSIGNED
        if target == _UNASSIGNED:
            diagnostics.append(
                Diagnostic(
                    binding.id,
                    Quantity.ENERGY,
                    last.observed_at,
                    Issue.QUERY_WINDOW_BOUNDARY,
                )
            )
        yield Segment(
            window,
            first,
            last,
            delta,
            Source.ESTIMATED_COUNTER,
            target.destination,
            target.attempt_id,
            False,
        )
        return
    spans = timeline.partition(window)
    can_split = window.microseconds <= (
        min(2 * max(binding.cadence_s, binding.publication_s), 120) * _US_PER_SECOND
    )
    destinations = {span.target for span in spans}
    may_attribute_split = (
        can_split
        and len(destinations) == 2
        and _IDLE in destinations
        and any(target.destination is Destination.PRINT for target in destinations)
    )
    method = (
        Source.ESTIMATED_COUNTER
        if binding.derived or may_attribute_split
        else Source.MEASURED_COUNTER
    )
    if len(spans) == 1 or not may_attribute_split:
        target = spans[0].target if len(spans) == 1 else _UNASSIGNED
        yield Segment(
            window,
            first,
            last,
            delta,
            method,
            target.destination,
            target.attempt_id,
            can_split and target != _UNASSIGNED,
        )
        return
    allocated = 0
    for span in spans:
        through = _microseconds(span.window.end - window.start)
        cumulative = round_units(Fraction(delta * through, window.microseconds))
        yield Segment(
            span.window,
            first,
            last,
            cumulative - allocated,
            method,
            span.target.destination,
            span.target.attempt_id,
            can_split,
        )
        allocated = cumulative


def _power_spans(
    timeline: _Timeline, first: Reading, last: Reading
) -> list[_Span] | None:
    start, end = first.query_window, last.query_window
    if start is not None and end is not None:
        possible = {
            span.target for span in timeline.partition(Interval(start.start, end.end))
        }
        prints = {
            target for target in possible if target.destination is Destination.PRINT
        }
        # Allow interpolation for one print bracketed by observations. A
        # boundary inside either query window has no known side to interpolate.
        if (
            _UNASSIGNED in possible
            or len(prints) > 1
            or len(timeline.partition(start)) > 1
            or len(timeline.partition(end)) > 1
        ):
            return None
    return timeline.partition(Interval(first.observed_at, last.observed_at))


def _power_mass(first: Reading, last: Reading, window: Interval) -> Fraction:
    """Trapezoid integral of linearly interpolated mW, in exact mWh."""
    duration = _microseconds(last.observed_at - first.observed_at)
    offsets = _microseconds(window.start - first.observed_at) + _microseconds(
        window.end - first.observed_at
    )
    doubled_mean = 2 * first.value * duration + (last.value - first.value) * offsets
    return Fraction(doubled_mean * window.microseconds, 2 * duration * _US_PER_HOUR)


def _measurement(segments: list[Segment], window: Interval | None) -> Measurement:
    ordered = tuple(sorted(segments, key=lambda segment: segment.window))
    if window is None:
        return Measurement(None, (), 0, None, ())
    covered = 0
    gaps: list[Interval] = []
    cursor = window.start
    for segment in ordered:
        if segment.window.start > cursor:
            gaps.append(Interval(cursor, segment.window.start))
        if segment.window.end > cursor:
            covered += _microseconds(
                segment.window.end - max(cursor, segment.window.start)
            )
            cursor = segment.window.end
    if cursor < window.end:
        gaps.append(Interval(cursor, window.end))
    energy = sum(segment.energy_mwh for segment in ordered) if ordered else None
    return Measurement(
        energy, ordered, covered, Fraction(covered, window.microseconds), tuple(gaps)
    )


def _consolidate_power(segments: list[Segment]) -> list[Segment]:
    total = Fraction()
    rounded = 0
    result: list[Segment] = []
    for segment in sorted(segments, key=lambda item: item.window):
        total += segment.weight(segment.window)
        cumulative = round_units(total)
        result.append(replace(segment, energy_mwh=cumulative - rounded))
        rounded = cumulative
    return result


def rollup_segments(
    channel: Binding,
    quantity: Quantity,
    readings: Sequence[Reading],
    attempts: Sequence[AttemptWindow],
) -> dict[datetime, Segment]:
    """Validated channel coverage indexed by the start of each reading pair."""
    if any(
        row.observed_at < channel.started_at
        or (channel.ended_at is not None and row.observed_at > channel.ended_at)
        for row in readings
    ):
        raise ValueError("reading falls outside its binding")
    if quantity is Quantity.ENERGY:
        balance = attribute_energy([channel], readings, attempts).balances[channel.id]
        return {segment.window.start: segment for segment in balance.segments}
    if channel.power_entity is None:
        raise ValueError("power reading has no corresponding binding entity")
    return {
        first.observed_at: Segment(
            Interval(first.observed_at, last.observed_at),
            first,
            last,
            0,
            Source.POWER,
            Destination.UNASSIGNED,
            None,
            True,
        )
        for first, last in _pairs(channel, Quantity.POWER, readings, [])
    }


def attribute_energy(
    bindings: Sequence[Binding],
    readings: Iterable[Reading],
    attempts: Iterable[AttemptWindow],
    *,
    idle_by_printer: Mapping[int, Sequence[Interval]] | None = None,
    allow_query_windows: bool = False,
) -> Attribution:
    """Compute the channel balances and each attempt's measurement alternatives.

    Consumers must opt in to query timing. In particular, compaction needs
    to preserve the evidence until it can carry the uncertainty into rollups.
    """
    by_id = _validate_bindings(bindings)
    windows: dict[int, AttemptWindow] = {}
    printer_spans: dict[int, list[_Span]] = defaultdict(list)
    for attempt in attempts:
        if attempt.attempt_id in windows:
            raise ValueError("duplicate attempt ID")
        windows[attempt.attempt_id] = attempt
        if attempt.window is not None and attempt.printer_id is not None:
            printer_spans[attempt.printer_id].append(
                _Span(attempt.window, _Target(Destination.PRINT, attempt.attempt_id))
            )
    for printer_id, idle in (idle_by_printer or {}).items():
        printer_spans[printer_id].extend(_Span(window, _IDLE) for window in idle)
    timelines = {printer: _Timeline(spans) for printer, spans in printer_spans.items()}
    empty = _Timeline(())

    observations: dict[tuple[int, Quantity], list[Reading]] = defaultdict(list)
    for reading in readings:
        binding = by_id.get(reading.binding_id)
        if binding is None:
            raise ValueError("reading references an unknown binding")
        entity = (
            binding.energy_entity
            if reading.quantity is Quantity.ENERGY
            else binding.power_entity
        )
        if entity is None:
            raise ValueError("reading has no corresponding binding entity")
        if binding.started_at <= reading.observed_at and (
            binding.ended_at is None or reading.observed_at <= binding.ended_at
        ):
            observations[binding.id, reading.quantity].append(reading)

    counters: dict[int, list[Segment]] = defaultdict(list)
    powers: dict[int, list[Segment]] = defaultdict(list)
    balances: dict[int, ChannelBalance] = {}
    diagnostics: list[Diagnostic] = []
    for binding_id, binding in sorted(by_id.items()):
        timeline = (
            empty
            if binding.printer_id is None
            else timelines.get(binding.printer_id, empty)
        )
        channel: list[Segment] = []
        totals: dict[Destination, int] = defaultdict(int)
        valid = 0
        for first, last in _pairs(
            binding,
            Quantity.ENERGY,
            observations[binding_id, Quantity.ENERGY],
            diagnostics,
            allow_query_windows=allow_query_windows,
        ):
            valid += last.value - first.value
            for segment in _counter_segments(
                binding, timeline, first, last, diagnostics
            ):
                channel.append(segment)
                totals[segment.destination] += segment.energy_mwh
                if segment.attempt_id is not None:
                    counters[segment.attempt_id].append(segment)
        if sum(totals.values()) != valid:
            raise ArithmeticError("counter balance does not conserve its valid deltas")
        balances[binding_id] = ChannelBalance(
            binding,
            valid,
            totals[Destination.PRINT],
            totals[Destination.IDLE],
            totals[Destination.OTHER],
            totals[Destination.UNASSIGNED],
            tuple(channel),
        )
        for first, last in _pairs(
            binding,
            Quantity.POWER,
            observations[binding_id, Quantity.POWER],
            diagnostics,
            allow_query_windows=allow_query_windows,
        ):
            spans = _power_spans(timeline, first, last)
            if spans is None:
                diagnostics.append(
                    Diagnostic(
                        binding_id,
                        Quantity.POWER,
                        last.observed_at,
                        Issue.QUERY_WINDOW_BOUNDARY,
                    )
                )
                continue
            for span in spans:
                if span.target.attempt_id is not None:
                    powers[span.target.attempt_id].append(
                        Segment(
                            span.window,
                            first,
                            last,
                            0,
                            Source.POWER,
                            Destination.PRINT,
                            span.target.attempt_id,
                            first.requested_at is None,
                        )
                    )

    attributed: dict[int, AttemptAttribution] = {}
    for attempt_id, attempt in sorted(windows.items()):
        conflicts = ()
        if attempt.window is not None and attempt.printer_id is not None:
            conflicts = tuple(
                span.window
                for span in timelines[attempt.printer_id].partition(attempt.window)
                if span.target == _UNASSIGNED
            )
        attributed[attempt_id] = AttemptAttribution(
            attempt,
            _measurement(counters[attempt_id], attempt.window),
            _measurement(_consolidate_power(powers[attempt_id]), attempt.window),
            conflicts,
        )
    return Attribution(attributed, balances, tuple(diagnostics))


@dataclass(frozen=True, slots=True)
class ProviderTotal:
    attempt_id: int
    provider: str
    field: str
    unit: str | None
    energy_mwh: int
    per_job: bool

    def __post_init__(self) -> None:
        require_nonnegative_units(self.energy_mwh)
        if not self.provider or not self.field:
            raise ValueError("provider total requires source provenance")


@dataclass(frozen=True, slots=True)
class Candidate:
    source: Source
    energy_mwh: int
    segments: tuple[Segment, ...] = ()
    resolution_mwh: int = 0
    provider_total: ProviderTotal | None = None

    def __post_init__(self) -> None:
        require_nonnegative_units(self.energy_mwh)


@dataclass(frozen=True, slots=True)
class Correction:
    revision_id: int
    energy_mwh: int
    reason: str
    original_automatic: Candidate | None

    def __post_init__(self) -> None:
        require_nonnegative_units(self.energy_mwh)
        if not self.reason.strip():
            raise ValueError("manual correction requires a reason")


@dataclass(frozen=True, slots=True)
class Discrepancy:
    alternative: Candidate
    difference_mwh: int
    tolerance_mwh: Fraction


@dataclass(frozen=True, slots=True)
class Selection:
    selected: Candidate | None
    automatic: Candidate | None
    alternatives: tuple[Candidate, ...]
    provider_totals: tuple[ProviderTotal, ...]
    provider_choice_required: bool
    discrepancies: tuple[Discrepancy, ...]
    correction: Correction | None
    physical_conflicts: tuple[Interval, ...]

    @property
    def original_automatic(self) -> Candidate | None:
        return (
            self.correction.original_automatic
            if self.correction is not None
            else self.automatic
        )

    @property
    def requires_review(self) -> bool:
        return bool(self.physical_conflicts) or (
            self.correction is None
            and (self.provider_choice_required or bool(self.discrepancies))
        )


def select_energy(
    attribution: AttemptAttribution,
    *,
    provider_totals: Iterable[ProviderTotal] = (),
    provider_selector: tuple[str, str] | None = None,
    nominal_mw: int | None = None,
    printed_seconds: Decimal | None = None,
    window_is_print: bool = True,
    correction: Correction | None = None,
) -> Selection:
    """Choose one complete source. Partial observations stay on the attribution.

    So does a complete one whose window is not that of the print. The nominal power
    runs for ``printed_seconds``, or for the whole window when they are not given.
    """
    attempt = attribution.attempt
    totals = tuple(
        sorted(
            set(provider_totals),
            key=lambda item: (
                item.attempt_id,
                item.provider,
                item.field,
                item.unit or "",
                item.unit is None,
                item.energy_mwh,
                item.per_job,
            ),
        )
    )
    if any(total.attempt_id != attempt.attempt_id for total in totals):
        raise ValueError("provider total references another attempt")
    if nominal_mw is not None:
        require_nonnegative_units(nominal_mw)
    eligible = [
        total
        for total in totals
        if total.per_job and total.unit in _UNITS[Quantity.ENERGY]
    ]
    matching = [
        total
        for total in eligible
        if provider_selector is None
        or (total.provider, total.field) == provider_selector
    ]
    provider = None
    if len(matching) == 1:
        provider = Candidate(
            Source.PROVIDER, matching[0].energy_mwh, provider_total=matching[0]
        )

    counter, power = attribution.counter, attribution.power
    measured = estimated = integrated = nominal = None
    if not attempt.provisional:
        if window_is_print and counter.complete and counter.energy_mwh is not None:
            resolution = max(
                max(segment.start_reading.resolution, segment.end_reading.resolution)
                for segment in counter.segments
            )
            if all(
                segment.method is Source.MEASURED_COUNTER
                for segment in counter.segments
            ):
                measured = Candidate(
                    Source.MEASURED_COUNTER,
                    counter.energy_mwh,
                    counter.segments,
                    resolution,
                )
            else:
                estimated = Candidate(
                    Source.ESTIMATED_COUNTER,
                    counter.energy_mwh,
                    counter.segments,
                    resolution,
                )
        if window_is_print and power.complete and power.energy_mwh is not None:
            integrated = Candidate(Source.POWER, power.energy_mwh, power.segments)
        printing = None
        if printed_seconds is not None:
            printing = Fraction(printed_seconds) * _US_PER_SECOND
        elif attempt.window is not None:
            printing = Fraction(attempt.window.microseconds)
        if nominal_mw is not None and printing is not None:
            nominal = Candidate(
                Source.NOMINAL, round_units(nominal_mw * printing / _US_PER_HOUR)
            )
    automatic = measured or provider or estimated or integrated or nominal
    candidates = [
        candidate
        for candidate in (measured, estimated, integrated)
        if candidate is not None
    ]
    candidates.extend(
        Candidate(Source.PROVIDER, item.energy_mwh, provider_total=item)
        for item in eligible
    )
    # A nominal fallback is not independent evidence for a discrepancy warning.
    if nominal is not None:
        candidates.append(nominal)
    alternatives = tuple(
        candidate for candidate in candidates if candidate != automatic
    )
    discrepancies: list[Discrepancy] = []
    if automatic is not None and automatic.source is not Source.NOMINAL:
        for alternative in alternatives:
            if alternative.source is Source.NOMINAL:
                continue
            tolerance = max(
                Fraction(20_000),
                Fraction(automatic.energy_mwh, 10),
                Fraction(2 * max(automatic.resolution_mwh, alternative.resolution_mwh)),
            )
            difference = abs(automatic.energy_mwh - alternative.energy_mwh)
            if difference > tolerance:
                discrepancies.append(Discrepancy(alternative, difference, tolerance))
    selected = (
        automatic
        if correction is None
        else Candidate(Source.MANUAL, correction.energy_mwh)
    )
    return Selection(
        selected,
        automatic,
        alternatives,
        totals,
        bool(eligible) and len(matching) != 1,
        tuple(discrepancies),
        correction,
        attribution.physical_conflicts,
    )
