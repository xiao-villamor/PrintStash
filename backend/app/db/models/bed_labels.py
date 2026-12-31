"""The label on a printer that lets whoever scans it confirm a clear bed."""

from enum import StrEnum
from typing import ClassVar

from pydantic import NaiveDatetime
from sqlalchemy import Column, ForeignKey, Integer
from sqlmodel import Field

from app.core.time import utcnow
from app.db.encrypted import EncryptedText
from app.db.enum_columns import EnumText, enum_check
from app.db.models.base import SQLModel


class BedLabelAccess(StrEnum):
    """Who may use a label: whoever has it, or only accounts that may print there."""

    LABEL = "label"
    ACCOUNT = "account"


class BedPhotoAccess(StrEnum):
    HIDDEN = "hidden"
    CAMERA = "camera"
    LABEL = "label"


class PrinterBedLabel(SQLModel, table=True):
    """The one label of a printer that works. A new one replaces it.

    ``token`` is kept to print the same label again, ``token_hash`` finds it.
    """

    __tablename__ = "printer_bed_labels"
    __audit_exclude__: ClassVar[bool] = True
    __table_args__ = (
        enum_check("access", BedLabelAccess),
        enum_check("photo_access", BedPhotoAccess),
    )

    printer_id: int = Field(
        sa_column=Column(
            Integer, ForeignKey("printers.id", ondelete="CASCADE"), primary_key=True
        )
    )
    token: str = Field(repr=False, sa_column=Column(EncryptedText(), nullable=False))
    token_hash: str = Field(repr=False, max_length=64, unique=True, index=True)
    access: BedLabelAccess = Field(
        sa_column=Column(EnumText(BedLabelAccess), nullable=False)
    )
    photo_access: BedPhotoAccess = Field(
        default=BedPhotoAccess.HIDDEN,
        sa_column=Column(
            EnumText(BedPhotoAccess), nullable=False, server_default="hidden"
        ),
    )
    created_by: int | None = Field(foreign_key="users.id", ondelete="SET NULL")
    created_at: NaiveDatetime = Field(default_factory=utcnow)
