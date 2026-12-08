from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field


class PrintSpool(BaseModel):
    model_config = ConfigDict(extra="forbid")

    spool_id: int = Field(gt=0, strict=True)
    slot_key: str | None = Field(default=None, min_length=1, max_length=64)
    name: str | None = Field(default=None, max_length=256)
    material: str | None = Field(default=None, max_length=128)
    color_hex: str | None = Field(default=None, max_length=16)


class PlannedSpoolSelection(PrintSpool):
    tool_key: str = Field(min_length=1, max_length=64)


class PlannedPrintSpool(PrintSpool):
    tool_key: str | None = Field(default=None, min_length=1, max_length=64)
    catalog_key: str | None = None


class ReportedPrintSpool(PlannedPrintSpool):
    provider: Literal["spoolman", "filaman"]


def _unique_tools(rows: list[PlannedSpoolSelection]) -> list[PlannedSpoolSelection]:
    if len({row.tool_key for row in rows}) != len(rows):
        raise ValueError("duplicate tool in planned spools")
    return rows


PlannedSpoolSelections = Annotated[
    list[PlannedSpoolSelection], Field(max_length=64), AfterValidator(_unique_tools)
]
