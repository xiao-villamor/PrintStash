"""A printer's bed label, and what the person who scans it may see and do."""

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from app.db.models.bed_labels import BedLabelAccess, BedPhotoAccess
from app.db.models.types import PrinterStatus, PrintVerdict
from app.schemas.instants import UtcInstant

MOST_PRINTS = 50


class BedLabelRead(BaseModel):
    """The label that works now. ``path`` is what its QR code opens."""

    path: str
    access: BedLabelAccess
    photo_access: BedPhotoAccess
    created_at: UtcInstant


class BedLabelWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    access: BedLabelAccess
    photo_access: BedPhotoAccess = BedPhotoAccess.HIDDEN


class BedPrintEnd(StrEnum):
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    UNKNOWN = "unknown"


class BedPrint(BaseModel):
    """A print that ended and still waits for somebody to clear the bed."""

    id: int
    name: str
    ended: BedPrintEnd
    finished_at: UtcInstant | None
    has_image: bool
    has_finish_photo: bool
    can_judge: bool = Field(
        description="Whether nobody has said yet how it came out, and it can be said."
    )


class BedNextPrint(BaseModel):
    id: int
    name: str
    has_image: bool
    start_at: UtcInstant | None
    hold_reason: str | None
    blocked_reason: str | None


class BedRead(BaseModel):
    """One printer, for the person in front of it."""

    printer_name: str
    status: PrinterStatus
    waits_for_release: bool = Field(
        description="Whether the printer waits for its bed after every print."
    )
    has_current_print: bool
    current_name: str | None
    remaining_minutes: int | None
    paused_queue: bool
    maintenance: bool
    prints: list[BedPrint]
    next_print: BedNextPrint | None


class ClearedPrint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: int = Field(gt=0)
    verdict: PrintVerdict | None = None


class BedClear(BaseModel):
    """The prints the person was shown, so one that ended since stays unconfirmed."""

    model_config = ConfigDict(extra="forbid")

    prints: list[ClearedPrint] = Field(min_length=1, max_length=MOST_PRINTS)


class BedClearReceipt(BaseModel):
    confirmed: bool = Field(description="False when somebody had already answered.")
