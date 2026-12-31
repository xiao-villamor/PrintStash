"""Camera sources and camera-specific grants for a printer."""

from enum import StrEnum
from uuid import UUID, uuid4

from pydantic import NaiveDatetime
from sqlalchemy import Boolean, Column, Index, text
from sqlmodel import Field

from app.core.time import utcnow
from app.db.encrypted import EncryptedText
from app.db.enum_columns import EnumText, enum_check
from app.db.models.base import SQLModel


class CameraKind(StrEnum):
    HTTP_SNAPSHOT = "http_snapshot"
    MJPEG = "mjpeg"
    MOONRAKER_WEBCAM = "moonraker_webcam"
    BAMBU_CHAMBER = "bambu_chamber"
    GATEWAY = "gateway"


class CameraHttpAuth(StrEnum):
    BASIC = "basic"
    DIGEST = "digest"


class CameraRole(StrEnum):
    VIEW = "view"
    MANAGE = "manage"


class CameraTranscode(StrEnum):
    NONE = "none"
    MJPEG = "mjpeg"
    H264 = "h264"


class CameraHardware(StrEnum):
    AUTO = "auto"
    NONE = "none"
    VAAPI = "vaapi"
    CUDA = "cuda"
    V4L2M2M = "v4l2m2m"
    QSV = "qsv"


class PrinterCamera(SQLModel, table=True):
    __tablename__ = "printer_cameras"
    __table_args__ = (
        enum_check("kind", CameraKind),
        enum_check("transcode", CameraTranscode),
        enum_check("hardware", CameraHardware),
        Index(
            "uq_printer_cameras_primary",
            "printer_id",
            unique=True,
            sqlite_where=text("is_primary = 1"),
            postgresql_where=text("is_primary IS TRUE"),
        ),
    )

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    printer_id: int = Field(foreign_key="printers.id", ondelete="CASCADE", index=True)
    name: str = Field(max_length=128)
    kind: CameraKind = Field(sa_column=Column(EnumText(CameraKind), nullable=False))
    url: str | None = Field(
        default=None, repr=False, sa_column=Column(EncryptedText(), nullable=True)
    )
    stream_url: str | None = Field(
        default=None, repr=False, sa_column=Column(EncryptedText(), nullable=True)
    )
    credential: str | None = Field(
        default=None, repr=False, sa_column=Column(EncryptedText(), nullable=True)
    )
    transcode: CameraTranscode = Field(
        default=CameraTranscode.NONE,
        sa_column=Column(EnumText(CameraTranscode), nullable=False),
    )
    hardware: CameraHardware = Field(
        default=CameraHardware.NONE,
        sa_column=Column(EnumText(CameraHardware), nullable=False),
    )
    config_version: UUID = Field(default_factory=uuid4)
    is_primary: bool = Field(
        default=False, sa_column=Column(Boolean, nullable=False, server_default="0")
    )
    enabled: bool = Field(
        default=True, sa_column=Column(Boolean, nullable=False, server_default="1")
    )
    created_at: NaiveDatetime = Field(default_factory=utcnow)
    updated_at: NaiveDatetime = Field(default_factory=utcnow)
    created_by: int | None = Field(foreign_key="users.id", ondelete="SET NULL")
    updated_by: int | None = Field(foreign_key="users.id", ondelete="SET NULL")


class PrinterCameraPermission(SQLModel, table=True):
    __tablename__ = "printer_camera_permissions"
    __table_args__ = (enum_check("role", CameraRole),)

    printer_id: int = Field(
        foreign_key="printers.id", ondelete="CASCADE", primary_key=True
    )
    user_id: int = Field(
        foreign_key="users.id", ondelete="CASCADE", primary_key=True, index=True
    )
    role: CameraRole = Field(sa_column=Column(EnumText(CameraRole), nullable=False))
