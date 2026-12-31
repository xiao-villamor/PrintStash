"""The bounded fidelity report embedded in a PrintStash conversion."""

from enum import StrEnum
from hashlib import sha256
from typing import Literal
from zipfile import ZipFile

from pydantic import BaseModel, JsonValue

REPORT_NAME = "Metadata/printstash_conversion.json"
MAX_REPORT_BYTES = 2 * 1024 * 1024

ConversionDirection = Literal["orca_to_bambu", "bambu_to_orca"]


class FidelityStatus(StrEnum):
    PRESERVED = "preserved"
    TRANSLATED = "translated"
    LOST = "lost"
    REFUSED = "refused"
    UNVERIFIED = "unverified"


class ConversionProperty(BaseModel):
    scope: Literal["member", "project_setting", "model_setting", "painting"]
    member: str
    key: str
    status: FidelityStatus
    source_value: JsonValue = None
    target_value: JsonValue = None
    note: (
        Literal[
            "preset_resolution",
            "source_baseline",
            "fork_specific",
            "target_drops_setting",
        ]
        | None
    ) = None


class ConversionReport(BaseModel):
    direction: ConversionDirection
    properties: list[ConversionProperty]


def read(archive: ZipFile) -> tuple[ConversionReport, str]:
    member = archive.getinfo(REPORT_NAME)
    if member.file_size > MAX_REPORT_BYTES:
        raise ValueError("conversion_report_too_large")
    with archive.open(member) as stream:
        data = stream.read(MAX_REPORT_BYTES + 1)
    if len(data) != member.file_size:
        raise ValueError("invalid_conversion_report_size")
    return ConversionReport.model_validate_json(data), sha256(data).hexdigest()
