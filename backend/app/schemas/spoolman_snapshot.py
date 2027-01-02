"""Read Spoolman's GET /api/v1/spool JSON as a one-time balance snapshot."""

import json
import re
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal, Self
from uuid import NAMESPACE_URL, uuid5

from pydantic import BaseModel, ConfigDict, Field, RootModel, model_validator

from app.schemas.spool_inventory import (
    MAX_GRAMS,
    Label,
    Material,
    Revision,
    SpoolCreate,
    SpoolSpecifications,
    scalar_type,
)

Weight = Annotated[Decimal, Field(ge=0, le=MAX_GRAMS, allow_inf_nan=False)]


class Vendor(BaseModel):
    name: Label


class Filament(BaseModel):
    id: Revision | None = None
    name: Label | None = None
    vendor: Vendor | None = None
    material: Material
    weight: Weight | None = None
    spool_weight: Weight | None = None
    price: float | None = None
    color_hex: str | None = Field(
        default=None, pattern=r"^[a-fA-F0-9]{6}([a-fA-F0-9]{2})?$"
    )
    diameter: float | None = None
    density: float | None = None
    external_id: Label | None = None


def _extra(raw: str) -> str:
    try:
        value = json.loads(raw)
    except ValueError:
        return raw
    return value if isinstance(value, str) else raw


class SnapshotRow(BaseModel):
    model_config = ConfigDict(frozen=True)
    id: Revision
    filament: Filament
    initial_weight: Weight | None = None
    remaining_weight: Weight | None = None
    used_weight: Weight | None = None
    spool_weight: Weight | None = None
    archived: bool = Field(strict=True)
    price: float | None = None
    first_used: datetime | None = None
    location: Label | None = None
    lot_nr: Label | None = None
    comment: str | None = None
    extra: dict[Label, Annotated[str, Field(max_length=1202)]] = Field(
        default_factory=dict, max_length=32
    )

    def tag_hint(self) -> str | None:
        uid = _extra(self.extra.get("nfc_uid", "")).lower()
        if re.fullmatch(r"[0-9a-f]{14}|[0-9a-f]{2}(?::[0-9a-f]{2}){6}", uid):
            return uid.replace(":", "")
        return None

    def opening(self) -> SpoolCreate:
        filament = self.filament
        initial = (
            self.initial_weight if self.initial_weight is not None else filament.weight
        )
        if initial is None or initial <= 0:
            raise ValueError("Missing starting weight")
        remaining = self.remaining_weight
        if remaining is None:
            if self.used_weight is None:
                raise ValueError("Missing remaining or used weight")
            remaining = initial - self.used_weight
        if remaining < 0 or remaining > initial:
            raise ValueError("Invalid remaining weight")
        tare = (
            self.spool_weight
            if self.spool_weight is not None
            else filament.spool_weight
        )
        return SpoolCreate(
            operation_id=uuid5(
                NAMESPACE_URL, f"urn:printstash:spoolman:spool:{self.id}"
            ),
            name=filament.name or f"{filament.material} #{self.id}",
            material=filament.material,
            vendor=filament.vendor.name if filament.vendor else None,
            color_hex=filament.color_hex[:6].upper() if filament.color_hex else None,
            location=self.location,
            initial_g=round(initial, 3),
            remaining_g=round(remaining, 3),
            tare_g=round(tare, 3) if tare is not None else None,
            specifications=SpoolSpecifications(
                product_id=filament.external_id,
                diameter_mm=filament.diameter,
                density_g_cm3=filament.density,
                price=self.price if self.price is not None else filament.price,
                opened_on=self.first_used.date() if self.first_used else None,
                lot=self.lot_nr,
                notes=self.comment,
                extra_types={
                    key: kind
                    for key, raw in sorted(self.extra.items())
                    if (kind := scalar_type(raw)) is not None
                },
                extra={key: _extra(value) for key, value in sorted(self.extra.items())},
            ),
        )


class SpoolmanSnapshot(
    RootModel[Annotated[list[SnapshotRow], Field(min_length=1, max_length=1000)]]
):
    @model_validator(mode="after")
    def check_openings(self) -> Self:
        if len({item.id for item in self.root}) != len(self.root):
            raise ValueError("Duplicate Spoolman spool ID")
        for item in self.root:
            item.opening()
        return self


class ImportReceipt(BaseModel):
    created: int
    unchanged: int


ReferenceStatus = Literal["missing", "archived", "mismatch", "unverified", "matched"]


class PrintComparison(BaseModel):
    job_id: int
    tool_index: int | None
    spool_id: int
    status: ReferenceStatus | Literal["other_inventory"]


class FeedComparison(BaseModel):
    printer: str
    slot: str
    spool_id: int
    status: ReferenceStatus


class ImportPreview(BaseModel):
    switch_token: str | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    prints: list[PrintComparison] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    feeds: list[FeedComparison] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    new: int
    archived: int
    tag_hints: int = Field(default=0, exclude_if=lambda count: count == 0)
    active_grams: float
    unchanged: int
    conflicts: list[int]


class ConnectedSwitch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    preview: str = Field(pattern=r"^[a-f0-9]{64}$")


class InventorySwitch(ConnectedSwitch):
    snapshot: SpoolmanSnapshot
