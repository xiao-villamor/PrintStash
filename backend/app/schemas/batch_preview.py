"""What a batch of prints would do if it were queued now."""

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.db.models import PrinterStatus, RoutingStrategy
from app.schemas.feed_assignments import FeedSelection
from app.schemas.instants import UtcInstant
from app.schemas.print_start import StartAsap, StartRequest


class BatchPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file_id: int = Field(gt=0)
    plate_index: int | None = Field(default=None, ge=0)
    quantity: int = Field(gt=0, description="Runs of the file or plate, not parts.")
    strategy: RoutingStrategy = RoutingStrategy.LEAST_BUSY
    printer_id: int | None = Field(default=None, gt=0)
    target_group: str | None = Field(default=None, max_length=128)
    feed_assignment: list[FeedSelection] = Field(default_factory=list, max_length=256)
    start: StartRequest = StartAsap()

    @model_validator(mode="after")
    def manual_requires_printer(self) -> "BatchPreviewRequest":
        if self.strategy == RoutingStrategy.MANUAL and self.printer_id is None:
            raise ValueError("printer_id_required")
        return self


class BatchPreviewPrinter(BaseModel):
    id: int
    name: str
    status: PrinterStatus
    waiting_jobs: int = Field(
        description="Jobs already queued or running on this printer."
    )
    bed_release_between_copies: bool = Field(
        description="A person must clear the bed before each following copy starts."
    )


class BatchPreviewRead(BaseModel):
    file_id: int
    plate_index: int | None
    quantity: int
    printer: BatchPreviewPrinter | None = Field(
        description="Null with automatic routing, which may spread the copies."
    )
    blocked_reason: str | None = Field(
        description="Why the first copy could not start at this moment."
    )
    start_at: UtcInstant | None = Field(
        description="The earliest start; null for as soon as possible."
    )
    latest_start_at: UtcInstant | None
    copy_time_s: int | None = Field(
        description="The slicer's estimate for one copy; null when unknown."
    )
    total_print_time_s: int | None = Field(
        description="Copies multiplied by the estimate, without time between them."
    )
    copy_filament_g: float | None
    total_filament_g: float | None
    first_copy_finishes_at: UtcInstant | None = Field(
        description="If the first copy starts at start_at; null when either is unknown."
    )
    all_copies_finish_at: UtcInstant | None = Field(
        description=(
            "If one printer runs every copy back to back from start_at. Null when a "
            "time is unknown, the printer is not fixed, or a person must clear the bed "
            "between copies."
        )
    )
