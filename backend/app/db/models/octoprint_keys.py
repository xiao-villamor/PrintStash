"""Requests for an OctoPrint key that an administrator is waiting for."""

from typing import ClassVar

from pydantic import NaiveDatetime
from sqlalchemy import Column, ForeignKey, Integer
from sqlmodel import Field

from app.db.encrypted import EncryptedText
from app.db.models.base import SQLModel


class OctoPrintKeyRequest(SQLModel, table=True):
    """One key asked for in Add printer, usable by its owner for ``address`` alone.

    ``api_key`` is empty until somebody allows the request in OctoPrint.
    """

    __tablename__ = "octoprint_key_requests"
    __audit_exclude__: ClassVar[bool] = True

    id: str = Field(primary_key=True, max_length=64)
    owner_user_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        )
    )
    address: str = Field(max_length=512)
    app_token: str = Field(
        repr=False, sa_column=Column(EncryptedText(), nullable=False)
    )
    api_key: str | None = Field(
        default=None, repr=False, sa_column=Column(EncryptedText(), nullable=True)
    )
    answered_at: NaiveDatetime
    expires_at: NaiveDatetime
