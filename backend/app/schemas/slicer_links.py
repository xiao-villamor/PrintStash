"""The link a slicer opens an Artifact from."""

from pydantic import BaseModel

from app.modules.media.three_mf_profile import ProjectSlicer


class SlicerLinkRead(BaseModel):
    """A short-lived, login-free URL for "Open in slicer".

    ``converted_for`` names the slicer the linked project was converted for;
    ``None`` links the original Artifact.
    """

    url: str
    converted_for: ProjectSlicer | None
