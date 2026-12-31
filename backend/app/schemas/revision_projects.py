from pydantic import BaseModel, ConfigDict

from app.schemas.instants import UtcInstant


class RevisionProjectRead(BaseModel):
    """The slicer project kept with a sliced Revision."""

    model_config = ConfigDict(from_attributes=True)

    size_bytes: int
    created_at: UtcInstant
