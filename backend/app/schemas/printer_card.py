"""The memory card of a Bambu printer."""

from pydantic import BaseModel, Field


class CardFileRead(BaseModel):
    name: str
    size_bytes: int
    delete_etag: str = Field(
        description="Send this exact value in If-Match to delete the listed file."
    )
