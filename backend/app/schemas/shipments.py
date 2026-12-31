"""Administrative shipment commands and immutable receipt projections."""

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PlainSerializer,
    SerializationInfo,
    WithJsonSchema,
    model_validator,
)

from app.db.models.shipments import ShipmentAction, ShipmentState
from app.modules.printing.expenses.allocation import AllocationMethod
from app.modules.printing.expenses.money import INT64_MAX
from app.schemas.expenses import (
    Amount,
    CurrencyCode,
    ExpenseLine,
    Label,
    RowId,
    ShipmentDraft,
    ShipmentItem,
)


def _minor_text(value: int, info: SerializationInfo) -> str | int:
    return value if info.context == "storage" else str(value)


def _money_text(value: int, info: SerializationInfo) -> str | int:
    return value if info.context == "storage" else format(Decimal(f"{value}e-6"), "f")


MinorUnits = Annotated[
    int,
    PlainSerializer(_minor_text, when_used="json"),
    WithJsonSchema({"type": "string"}, mode="serialization"),
]
Micros = Annotated[
    int,
    PlainSerializer(_money_text, when_used="json"),
    WithJsonSchema({"type": "string"}, mode="serialization"),
]
Version = Annotated[int, Field(strict=True, gt=0, le=2**31 - 1)]
PreviewHash = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class ShipmentVersion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Version


class ShipmentConfirmation(ShipmentVersion):
    preview_hash: PreviewHash


class ShipmentPatch(ShipmentVersion):
    reference: Label | None = None
    currency: CurrencyCode | None = None
    items: Annotated[tuple[ShipmentItem, ...], Field(min_length=1)] | None = None
    lines: tuple[ExpenseLine, ...] | None = None


class ShipmentRange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lot_id: RowId
    start: RowId
    end: RowId = Field(gt=1)

    @model_validator(mode="after")
    def validate_bounds(self) -> Self:
        if self.end <= self.start:
            raise ValueError("A position range requires end greater than start")
        return self

    @property
    def quantity(self) -> int:
        return self.end - self.start


class Replacement(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["replace"]
    reason: Label
    draft: ShipmentDraft


class PhysicalReturn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["return"]
    reason: Label
    returned: Annotated[tuple[ShipmentRange, ...], Field(min_length=1)]
    restocked: tuple[ShipmentRange, ...] = ()


class LineCredit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    line_id: Annotated[int, Field(strict=True, ge=0, le=INT64_MAX)]
    positions: Annotated[tuple[ShipmentRange, ...], Field(min_length=1)]
    amount: Annotated[Amount, Field(gt=0)] | None = None


class MonetaryCorrection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["credit"]
    reason: Label
    credits: Annotated[tuple[LineCredit, ...], Field(min_length=1)]


PreviewRequest = Annotated[
    Replacement | PhysicalReturn | MonetaryCorrection, Field(discriminator="kind")
]


class ReplaceShipment(Replacement, ShipmentConfirmation):
    pass


class ReturnShipment(PhysicalReturn, ShipmentConfirmation):
    pass


class CreditShipment(MonetaryCorrection, ShipmentConfirmation):
    pass


Correction = Annotated[ReplaceShipment | CreditShipment, Field(discriminator="kind")]


class LotAvailability(BaseModel):
    lot_id: int
    accepted: int
    committed: int
    reserved: int
    shipped: int
    returned_unusable: int
    free: int


class ShipmentLot(BaseModel):
    lot_id: int
    reference: str
    version: int
    accepted_units: int
    total: Micros


class ShipmentShare(ShipmentRange):
    minor_units_per_position: MinorUnits


class PostedAllocation(BaseModel):
    positions: tuple[ShipmentShare, ...]
    minor_units: MinorUnits
    method: AllocationMethod


class ShipmentExpense(BaseModel):
    line_id: int
    line: ExpenseLine
    amount: Micros
    rounding_adjustment: Micros
    allocation: PostedAllocation


class ShipmentAllocation(BaseModel):
    kind: Literal["allocation"] = "allocation"
    currency: CurrencyCode
    currency_exponent: int
    calculation_version: int
    allocation_version: int
    lots: tuple[ShipmentLot, ...]
    positions: tuple[ShipmentRange, ...]
    manufacturing: PostedAllocation
    lines: tuple[ShipmentExpense, ...]
    total_minor_units: MinorUnits


class ReturnEffect(BaseModel):
    kind: Literal["return"] = "return"
    returned: tuple[ShipmentRange, ...]
    restocked: tuple[ShipmentRange, ...]


class PostedCredit(BaseModel):
    line_id: int
    allocation: PostedAllocation


class CreditEffect(BaseModel):
    kind: Literal["credit"] = "credit"
    credits: tuple[PostedCredit, ...]


PreviewEffect = Annotated[
    ShipmentAllocation | ReturnEffect | CreditEffect, Field(discriminator="kind")
]
Adjustment = Annotated[ReturnEffect | CreditEffect, Field(discriminator="kind")]


class ShipmentReview(BaseModel):
    id: int
    version: int
    effect: PreviewEffect
    availability: tuple[LotAvailability, ...] = ()


class ShipmentPreview(ShipmentReview):
    preview_hash: PreviewHash


class IssuedAllocation(BaseModel):
    issued_version: int
    preview_hash: PreviewHash
    allocation: ShipmentAllocation


class ShipmentSummary(BaseModel):
    id: int
    version: int
    state: ShipmentState
    reference: Label | None
    currency: CurrencyCode
    created_at: datetime
    dispatched_at: datetime | None


class ShipmentChange(BaseModel):
    operation: ShipmentAction
    actor_id: int
    created_at: datetime
    previous_version: int | None
    reason: Label | None = None
    adjustment: Adjustment | None = None


class ShipmentRead(ShipmentSummary):
    items: tuple[ShipmentItem, ...]
    lines: tuple[ExpenseLine, ...]
    receipt: IssuedAllocation | None
    change: ShipmentChange
    credited_minor_units: MinorUnits


class ShipmentPage(BaseModel):
    items: list[ShipmentSummary]
    next_cursor: int | None


class ShipmentHistory(BaseModel):
    items: list[ShipmentRead]
    next_cursor: int | None
