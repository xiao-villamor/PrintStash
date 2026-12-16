"""Each account's arrangement of Home widgets; absent means the default."""

from pydantic import NaiveDatetime
from sqlalchemy import Column, Text
from sqlmodel import Field

from app.core.time import utcnow

from .base import SQLModel


class HomeLayout(SQLModel, table=True):
    __tablename__ = "home_layouts"  # pyright: ignore[reportAssignmentType]

    user_id: int = Field(primary_key=True, foreign_key="users.id", ondelete="CASCADE")
    widgets_json: str = Field(sa_column=Column(Text, nullable=False))
    updated_at: NaiveDatetime = Field(default_factory=utcnow)
