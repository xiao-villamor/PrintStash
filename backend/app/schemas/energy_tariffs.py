"""Printer schedule commands and their confirmed revisions."""

from datetime import date
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from app.db.models.energy_tariffs import TariffKind
from app.schemas.expenses import Amount, CurrencyCode, RowId


class _TariffSchema(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class TariffBand(_TariffSchema):
    start_minute: Annotated[int, Field(strict=True, ge=0, lt=1440)]
    end_minute: Annotated[int, Field(strict=True, gt=0, le=1440)]
    rate_per_kwh: Amount


DayBands = Annotated[tuple[TariffBand, ...], Field(min_length=1, max_length=1440)]


class TariffException(_TariffSchema):
    day: date
    bands: DayBands


class TariffCalendar(_TariffSchema):
    currency: CurrencyCode
    zone: Annotated[str, Field(min_length=1, max_length=128)]
    weekdays: Annotated[tuple[DayBands, ...], Field(min_length=7, max_length=7)]
    exceptions: Annotated[tuple[TariffException, ...], Field(max_length=366)] = ()


class _RevisionWrite(_TariffSchema):
    previous_version: RowId | None
    effective_at: AwareDatetime | None = None


class CalendarWrite(_RevisionWrite, TariffCalendar):
    kind: Literal[TariffKind.CALENDAR]


class DisableWrite(_RevisionWrite):
    kind: Literal[TariffKind.DISABLED]


TariffWrite = Annotated[CalendarWrite | DisableWrite, Field(discriminator="kind")]


class _RevisionRead(_TariffSchema):
    version: RowId
    effective_at: AwareDatetime
    recorded_at: AwareDatetime


class CalendarRead(_RevisionRead, TariffCalendar):
    kind: Literal[TariffKind.CALENDAR] = TariffKind.CALENDAR


class DisableRead(_RevisionRead):
    kind: Literal[TariffKind.DISABLED] = TariffKind.DISABLED


TariffRead = Annotated[CalendarRead | DisableRead, Field(discriminator="kind")]


class TariffScheduleRead(_TariffSchema):
    latest_version: RowId | None
    current: TariffRead | None
    future: list[TariffRead]
    has_more: bool
