"""Camera photos kept with a print attempt."""

from pydantic import BaseModel, ConfigDict

from app.db.models.types import PrintPhotoKind, PrintPhotoType
from app.schemas.instants import UtcInstant


class PrintPhotoRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    kind: PrintPhotoKind
    captured_at: UtcInstant
    content_type: PrintPhotoType
    size_bytes: int
    width: int
    height: int
