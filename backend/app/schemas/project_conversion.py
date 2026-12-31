"""A conversion review and the digest the operator acknowledges."""

from pydantic import BaseModel

from app.modules.media.project_report import ConversionReport, FidelityStatus
from app.modules.media.three_mf_profile import ProjectSlicer


class ConversionReview(BaseModel):
    target: ProjectSlicer
    digest: str
    report: ConversionReport

    def requires_acknowledgement(self) -> bool:
        return any(
            row.status in (FidelityStatus.LOST, FidelityStatus.UNVERIFIED)
            for row in self.report.properties
        )
