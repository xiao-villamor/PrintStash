"""Design Versions: immutable states of one Model's design and their ancestry.

A Model keeps its permanent identity while its design changes. Each Design
Version owns the Artifacts of one design state (primary geometry, alternative
formats and the G-code Revisions sliced from it). Ancestry is an append-only
directed acyclic graph enforced by the schema itself:

* composite foreign keys on ``(model_id, …)`` keep every edge, every Artifact
  and the Model's active pointer inside one Model;
* ``parent_version_id < version_id`` makes a cycle or a self edge impossible,
  because a parent row always exists before the row that names it;
* the edge primary key forbids a duplicate parent.

``design_source_hashes`` is the single resolution table ingestion consults to
find the Model, and the version, that owns a source digest.
"""

from enum import StrEnum
from typing import Optional

from pydantic import NaiveDatetime
from sqlalchemy import (
    CheckConstraint,
    Column,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlmodel import Field

from app.core.time import utcnow
from app.db.enum_columns import EnumText, enum_check

from .base import SQLModel


class DesignVersionOrigin(StrEnum):
    """How a Design Version came to exist."""

    # Recorded by PrintStash when its geometry was added.
    CREATED = "created"
    # Reconstructed from the Artifacts a Model held before Design Versions
    # existed. It may combine several source files; no ancestry is implied.
    MIGRATED = "migrated"


class DesignVersion(SQLModel, table=True):
    """One immutable state of a Model's design."""

    __tablename__ = "design_versions"
    __table_args__ = (
        UniqueConstraint("model_id", "number", name="uq_design_versions_model_number"),
        # Target of the composite foreign keys that keep references in one Model.
        UniqueConstraint("model_id", "id", name="uq_design_versions_model_id"),
        CheckConstraint("number >= 1", name="number_positive"),
        enum_check("origin", DesignVersionOrigin),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    model_id: int = Field(
        sa_column=Column(
            Integer, ForeignKey("models.id", ondelete="CASCADE"), nullable=False
        )
    )
    # Allocated from ``models.next_design_version_number``; never reused and
    # never the Artifact ``files.version``, which counts stored files.
    number: int
    label: Optional[str] = Field(default=None, max_length=128)
    notes: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    origin: DesignVersionOrigin = Field(
        sa_column=Column(EnumText(DesignVersionOrigin), nullable=False)
    )
    created_at: NaiveDatetime = Field(default_factory=utcnow)
    created_by: Optional[int] = Field(
        default=None,
        sa_column=Column(
            Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
        ),
    )
    archived_at: Optional[NaiveDatetime] = Field(default=None)


class DesignVersionParent(SQLModel, table=True):
    """One ancestry edge, written with its version and never updated."""

    __tablename__ = "design_version_parents"
    __table_args__ = (
        UniqueConstraint(
            "version_id", "position", name="uq_design_version_parents_position"
        ),
        CheckConstraint("parent_version_id < version_id", name="parent_is_earlier"),
        CheckConstraint("position >= 0", name="position_non_negative"),
        ForeignKeyConstraint(
            ["model_id", "version_id"],
            ["design_versions.model_id", "design_versions.id"],
            name="fk_design_version_parents_version",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["model_id", "parent_version_id"],
            ["design_versions.model_id", "design_versions.id"],
            name="fk_design_version_parents_parent",
            ondelete="CASCADE",
        ),
        Index("ix_design_version_parents_parent", "parent_version_id"),
    )

    model_id: int = Field(sa_column=Column(Integer, nullable=False, index=True))
    version_id: int = Field(primary_key=True)
    parent_version_id: int = Field(primary_key=True)
    position: int


class DesignSourceHash(SQLModel, table=True):
    """Which Model, and which of its versions, owns a source digest.

    A Model's creation key is recorded with the Model, before its first
    Artifact creates v1; ``design_version_id`` is then NULL until that first
    version binds it. A new Design Version records its primary geometry. The
    primary key makes two conflicting claims on the same bytes impossible.
    """

    __tablename__ = "design_source_hashes"
    __table_args__ = (
        ForeignKeyConstraint(
            ["model_id", "design_version_id"],
            ["design_versions.model_id", "design_versions.id"],
            name="fk_design_source_hashes_version",
            ondelete="CASCADE",
        ),
    )

    sha256: str = Field(sa_column=Column(String(64), primary_key=True))
    model_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("models.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        )
    )
    design_version_id: Optional[int] = Field(
        default=None, sa_column=Column(Integer, nullable=True, index=True)
    )
    created_at: NaiveDatetime = Field(default_factory=utcnow)
