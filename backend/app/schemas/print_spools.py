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
    tool_key: str | None = Field(min_length=1, max_length=64)


class PlannedPrintSpool(PrintSpool):
    tool_key: str | None = Field(default=None, min_length=1, max_length=64)
    catalog_key: str | None = None


class ReportedPrintSpool(PlannedPrintSpool):
    provider: Literal["spoolman", "filaman"]


def _unique_tools(rows: list[PlannedSpoolSelection]) -> list[PlannedSpoolSelection]:
    tools = {row.tool_key for row in rows}
    if len(tools) != len(rows):
        raise ValueError("duplicate tool in planned spools")
    if None in tools and len(rows) > 1:
        raise ValueError("multi-spool plans require a tool for each selected spool")
    return rows


PlannedSpoolSelections = Annotated[
    list[PlannedSpoolSelection], Field(max_length=64), AfterValidator(_unique_tools)
]
