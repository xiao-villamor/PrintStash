"""Wire shapes for a print attempt's planned and printer-reported spools."""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.modules.printing.print_spools import (
    MAX_SPOOLS,
    AttemptSpools,
    PlannedSpool,
    SpoolSnapshot,
    plan_from_legacy,
)

type SpoolSelectionTarget = Annotated[
    str,
    Field(
        pattern=r"^(?:spoolman-target-e[0-9a-f]{32}-v[1-9][0-9]{0,18}|local-target-e[0-9a-f]{32})$"
    ),
]


class PlannedSpoolWrite(BaseModel):
    """One planned spool. No ``tool_index`` means the whole print."""

    model_config = ConfigDict(extra="forbid")

    tool_index: int | None = Field(default=None, ge=0)
    spool_id: int = Field(gt=0)
    # The caller's inventory label, cached so history stays readable.
    spool_name: str | None = Field(default=None, max_length=256)
    spool_filament_id: int | None = Field(default=None, gt=0)


class SpoolPlanRequest(BaseModel):
    """The spool fields of a request that starts, queues or logs an attempt.

    ``spool_plan`` is the plan. The single ``spool_*`` fields remain for
    existing clients and describe a one-spool, whole-print plan; a request
    sends one form or the other.
    """

    spool_id: int | None = None
    spool_name: str | None = Field(default=None, max_length=256)
    spool_filament_id: int | None = None
    spool_selection_target: SpoolSelectionTarget | None = None
    spool_plan: list[PlannedSpoolWrite] | None = Field(
        default=None, max_length=MAX_SPOOLS
    )

    @model_validator(mode="after")
    def _one_plan_form(self) -> "SpoolPlanRequest":
        if self.spool_plan is not None and self.spool_id is not None:
            raise ValueError("spool_plan_conflicts_with_spool_id")
        return self

    def requested_plan(self) -> tuple[PlannedSpool, ...]:
        if self.spool_plan is None:
            return plan_from_legacy(
                self.spool_id, self.spool_name, self.spool_filament_id
            )
        return tuple(
            PlannedSpool(
                tool_index=entry.tool_index,
                spool=SpoolSnapshot(
                    entry.spool_id, entry.spool_name, entry.spool_filament_id
                ),
            )
            for entry in self.spool_plan
        )


class PlannedSpoolRead(BaseModel):
    tool_index: int | None
    spool_id: int
    spool_name: str | None
    spool_filament_id: int | None


class ReportedSpoolRead(BaseModel):
    provider: str
    spool_id: int
    spool_name: str | None
    spool_filament_id: int | None


class PrintJobSpoolsRead(BaseModel):
    planned: list[PlannedSpoolRead]
    reported: list[ReportedSpoolRead]
    selection_target: SpoolSelectionTarget | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @classmethod
    def of(
        cls, spools: AttemptSpools, *, selection_target: str | None = None
    ) -> "PrintJobSpoolsRead":
        return cls(
            selection_target=selection_target,
            planned=[
                PlannedSpoolRead(
                    tool_index=entry.tool_index,
                    spool_id=entry.spool.spool_id,
                    spool_name=entry.spool.spool_name,
                    spool_filament_id=entry.spool.spool_filament_id,
                )
                for entry in spools.planned
            ],
            reported=[
                ReportedSpoolRead(
                    provider=entry.provider,
                    spool_id=entry.spool.spool_id,
                    spool_name=entry.spool.spool_name,
                    spool_filament_id=entry.spool.spool_filament_id,
                )
                for entry in spools.reported
            ],
        )
