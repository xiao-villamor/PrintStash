"""The slicer project a sliced Revision was made from."""

from pydantic import NaiveDatetime
from sqlalchemy import CheckConstraint
from sqlmodel import Field

from app.core.time import utcnow

from .base import SQLModel


class RevisionProject(SQLModel, table=True):
    """One stored 3MF project; its Revision owns the bytes at ``filename``.

    It is not an Artifact: the Model does not gain a file, a preview or a
    geometry from it. It only lets a person open the same plate again.
    """

    __tablename__ = "revision_projects"
    __table_args__ = (CheckConstraint("size_bytes > 0", name="project_size_positive"),)

    file_id: int = Field(foreign_key="files.id", ondelete="CASCADE", primary_key=True)
    filename: str = Field(max_length=64)
    size_bytes: int
    sha256: str = Field(max_length=64)
    created_at: NaiveDatetime = Field(default_factory=utcnow)
