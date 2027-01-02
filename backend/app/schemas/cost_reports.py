"""Version 1 of the SQL management report and small-export manifest."""

from datetime import date, timedelta
from decimal import Decimal
from typing import Annotated, Literal, Self
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from app.core.time import ensure_utc
from app.db.models.attempt_receipts import ReceiptState
from app.db.models.types import AttemptOutcome
from app.modules.printing.energy.attribution import Source
from app.schemas.expenses import CurrencyCode

MAX_DAYS = 93
MAX_SOURCE_ROWS = 1000
MAX_DETAIL_ROWS = 10000
MAX_READINGS = 10000
MAX_EXPORT_BYTES = 8 * 1024 * 1024


class CostReportQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    currency: CurrencyCode
    start: AwareDatetime
    end: AwareDatetime
    timezone: Annotated[str, Field(min_length=1, max_length=128)] = "UTC"
    as_of: AwareDatetime | None = None

    @model_validator(mode="after")
    def validate_scope(self) -> Self:
        try:
            start, end = ensure_utc(self.start), ensure_utc(self.end)
            duration = end - start
            zone = ZoneInfo(self.timezone)
            first = start.astimezone(zone).replace(tzinfo=None)
            last = end.astimezone(zone).replace(tzinfo=None)
            if self.as_of is not None:
                ensure_utc(self.as_of)
        except (OverflowError, ValueError, ZoneInfoNotFoundError) as error:
            raise ValueError("Invalid report timezone or range") from error
        if duration <= timedelta():
            raise ValueError("Report range must be positive")
        limit = timedelta(days=MAX_DAYS)
        if min(duration, last - first) > limit:
            raise ValueError(
                f"Report range covers at most {MAX_DAYS} local dates; "
                f"the first one it can start on is {(last - limit).date()}"
            )
        return self


class ReportCut(BaseModel):
    currency: CurrencyCode
    start: AwareDatetime
    end: AwareDatetime
    timezone: str
    as_of: AwareDatetime


class ReportLimits(BaseModel):
    max_days: Literal[93] = MAX_DAYS
    max_source_rows: Literal[1000] = MAX_SOURCE_ROWS
    max_detail_rows: Literal[10000] = MAX_DETAIL_ROWS
    max_readings: Literal[10000] = MAX_READINGS
    max_export_bytes: int = MAX_EXPORT_BYTES


class CountCoverage(BaseModel):
    n: int
    eligible: int


class TimeCoverage(BaseModel):
    observed_seconds: Decimal | None
    possible_seconds: Decimal | None
    attempts: CountCoverage


class EnergyTotal(BaseModel):
    known_kwh: Decimal | None
    complete_kwh: Decimal | None
    measured_kwh: Decimal | None
    estimated_kwh: Decimal | None
    manual_kwh: Decimal | None
    coverage: CountCoverage
    pending_review: int
    by_source: dict[Source, Decimal]


class AttemptTotals(BaseModel):
    energy: EnergyTotal
    counter_coverage: TimeCoverage
    power_coverage: TimeCoverage
    known_cost: Decimal | None
    cost_coverage: CountCoverage
    material_cost: Decimal | None
    material_coverage: CountCoverage


class ManufacturingTotals(BaseModel):
    lot_count: int
    produced_units: Decimal
    accepted_units: Decimal
    rejected_units: Decimal
    technical_cost: Decimal | None
    by_category: dict[str, Decimal]
    loss_lot_count: int
    loss_lot_cost: Decimal | None
    failed_attempt_cost: Decimal | None
    failed_attempt_count: int
    energy: EnergyTotal
    kwh_per_accepted_unit: Decimal | None


class DeliveredTotals(BaseModel):
    shipments: int
    units: Decimal
    posted_cost: Decimal | None
    by_category: dict[str, Decimal]


class LedgerTotal(BaseModel):
    entry_count: int
    technical_amount: Decimal | None
    posted_amount: Decimal | None
    unknown_entries: int


LedgerKind = Literal["attempt", "lot", "piece", "shipment", "period", "credit"]
AdjustmentKind = Literal["credit", "return"]


class ReportTotals(BaseModel):
    attempts: AttemptTotals
    by_outcome: dict[AttemptOutcome, AttemptTotals]
    manufacturing: ManufacturingTotals
    delivered: DeliveredTotals
    adjustments: LedgerTotal
    returned_units: Decimal
    restocked_units: Decimal
    period_expenses: LedgerTotal
    ledger: dict[LedgerKind, LedgerTotal]


class ReportDay(ReportTotals):
    day: date


class AttemptReference(BaseModel):
    attempt_id: int
    job_id: int | None
    historical_job_id: int
    receipt_id: int | None
    receipt_version: int | None


class AttemptReport(AttemptReference):
    printer_id: int | None
    state: AttemptOutcome
    started_at: AwareDatetime | None
    finished_at: AwareDatetime
    receipt_state: ReceiptState | None
    currency: CurrencyCode | None
    known_cost: Decimal | None
    complete_cost: Decimal | None
    material_cost: Decimal | None
    estimated_cost: bool
    missing: tuple[str, ...]
    energy_kwh: Decimal | None
    energy_source: Source | None
    energy_estimated: bool
    energy_requires_review: bool
    possible_seconds: Decimal | None
    counter_seconds: Decimal | None
    power_seconds: Decimal | None
    tariff_version: int | None


class LotReport(BaseModel):
    lot_id: int
    receipt_version: int
    closed_at: AwareDatetime
    attempts: list[AttemptReference]
    totals: ManufacturingTotals


class DeliveredLot(BaseModel):
    lot_id: int
    receipt_version: int
    units: Decimal
    posted_cost: Decimal
    by_category: dict[str, Decimal]


class ShipmentReport(BaseModel):
    shipment_id: int
    dispatch_version: int
    allocation_version: int
    issued_version: int
    dispatched_at: AwareDatetime
    totals: DeliveredTotals
    lots: list[DeliveredLot]


class AdjustmentReference(BaseModel):
    shipment_id: int
    revision: int
    kind: AdjustmentKind
    effective_at: AwareDatetime
    posted_amount: Decimal | None
    returned_units: Decimal
    restocked_units: Decimal


class PeriodReference(BaseModel):
    period_id: int
    effective_at: AwareDatetime
    technical_amount: Decimal


class CostReport(BaseModel):
    schema_version: Literal[1] = 1
    cut: ReportCut
    limits: ReportLimits
    totals: ReportTotals
    days: list[ReportDay]
    attempts: list[AttemptReport]
    lots: list[LotReport]
    shipments: list[ShipmentReport]
    adjustments: list[AdjustmentReference]
    periods: list[PeriodReference]


class ExportManifest(BaseModel):
    schema_version: Literal[1] = 1
    cut: ReportCut
    limits: ReportLimits
    totals: ReportTotals
    rows: dict[str, int]
