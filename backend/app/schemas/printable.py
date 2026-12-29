"""What the workshop can print now: the Library narrowed to ready printers."""

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.models import ModelFilters, ModelListItem, ModelSort

MAX_SECONDS = 2**31 - 1


class PrintableGroup(StrEnum):
    READY = "ready"
    CHECK = "check"


class CheckReason(StrEnum):
    """One fact that must be confirmed by a person before starting."""

    MATERIAL_UNKNOWN = "material_unknown"
    FEED_UNKNOWN = "feed_unknown"
    FEED_CHOICE = "feed_choice"
    SLICED_FOR_UNKNOWN = "sliced_for_unknown"
    SLICED_FOR_OTHER = "sliced_for_other"
    PRINTER_MODEL_UNKNOWN = "printer_model_unknown"
    NOZZLE_UNKNOWN = "nozzle_unknown"
    PRINTER_NOZZLE_UNKNOWN = "printer_nozzle_unknown"
    WEIGHT_UNKNOWN = "weight_unknown"
    SPOOL_UNCERTAIN = "spool_uncertain"
    TIME_UNKNOWN = "time_unknown"


class RevisionChoice(StrEnum):
    RECOMMENDED = "recommended"
    KNOWN_GOOD = "known_good"
    UNTESTED = "untested"


class NothingPrintable(StrEnum):
    NO_PRINTER = "no_printer"
    NO_FREE_PRINTER = "no_free_printer"
    NO_LOADED_FILAMENT = "no_loaded_filament"
    NO_MATCH = "no_match"


class ReadyFilter(BaseModel):
    """The saved form of "Ready to print"; an empty one means any printer."""

    model_config = ConfigDict(extra="forbid")

    printer_id: int | None = Field(default=None, gt=0)
    within_s: int | None = Field(default=None, ge=60, le=MAX_SECONDS)


class PrintableQuery(ModelFilters):
    sort: ModelSort = ModelSort.DATE_DESC
    ready_printer_id: int | None = Field(
        default=None,
        gt=0,
        description="Only this printer; omit it for any available printer.",
    )
    ready_within_s: int | None = Field(
        default=None,
        ge=60,
        le=MAX_SECONDS,
        description="Longest estimated print time, in seconds.",
    )
    group: PrintableGroup = Field(
        default=PrintableGroup.READY,
        description=(
            "ready: Models whose recorded facts allow a start now. check: Models"
            " with a fact missing. Either may return an item of the other kind;"
            " an item's reasons decide."
        ),
    )
    limit: int = Field(default=30, ge=1, le=60)
    cursor: str | None = Field(default=None, max_length=4096)

    def filters(self) -> ModelFilters:
        return ModelFilters.model_validate(
            self.model_dump(include=set(ModelFilters.model_fields))
        )


class PrintableModel(BaseModel):
    model: ModelListItem
    printer_id: int
    printer_name: str
    file_id: int
    filename: str
    revision_number: int
    revision_label: str | None
    choice: RevisionChoice
    plate_index: int | None = Field(
        description="Set for a sliced 3MF, which has plates."
    )
    estimated_time_s: int | None
    filament_g: float | None
    sliced_for: str | None = Field(description="The machine named in the G-code.")
    reasons: list[CheckReason] = Field(
        description="Facts to confirm before starting. Empty when it can start now."
    )


class PrintablePage(BaseModel):
    items: list[PrintableModel] = Field(
        description="May be shorter than the limit while next_cursor is set."
    )
    next_cursor: str | None
    nothing: NothingPrintable | None = Field(
        description="Why the list ended without an item on this page."
    )
    filament_amounts: Literal["available", "not_configured", "unavailable"] = Field(
        description="Whether remaining filament was compared with the estimate."
    )
