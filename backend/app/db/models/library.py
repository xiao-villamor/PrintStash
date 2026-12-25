"""Models, Artifacts, taxonomies, multipart compositions and saved library views."""

from sys import float_info
from typing import Any, ClassVar, List, Optional

from printstash_core.mesh.measurements import (
    VolumeMethod,
    VolumeNotCalculatedCause,
    VolumeState,
    VolumeUnavailableCause,
)
from pydantic import NaiveDatetime
from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    Column,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy import (
    Enum as SAEnum,
)
from sqlalchemy.orm import Mapped, column_property
from sqlmodel import Field, Relationship, select

from app.core.time import utcnow
from app.db.enum_columns import EnumText, enum_check

from .base import SQLModel
from .types import DocumentKind, FileRevisionStatus, FileType


class Metadata(SQLModel, table=True):
    """Slicer-derived facts. 1:1 with File."""

    __tablename__ = "metadata"
    __table_args__ = (
        CheckConstraint(
            f"bbox_x_mm IS NULL OR (bbox_x_mm >= 0 AND bbox_x_mm <= {float_info.max!r})",
            name="bbox_x_mm_physical",
        ),
        CheckConstraint(
            f"bbox_y_mm IS NULL OR (bbox_y_mm >= 0 AND bbox_y_mm <= {float_info.max!r})",
            name="bbox_y_mm_physical",
        ),
        CheckConstraint(
            f"bbox_z_mm IS NULL OR (bbox_z_mm >= 0 AND bbox_z_mm <= {float_info.max!r})",
            name="bbox_z_mm_physical",
        ),
        enum_check("volume_state", VolumeState),
        enum_check("volume_method", VolumeMethod),
        enum_check("volume_unavailable_cause", VolumeUnavailableCause),
        enum_check("volume_not_calculated_cause", VolumeNotCalculatedCause),
        CheckConstraint(
            f"(volume_state = '{VolumeState.MEASURED.value}' "
            f"AND volume_mm3 IS NOT NULL AND volume_mm3 > 0 "
            f"AND volume_mm3 <= {float_info.max!r} "
            f"AND volume_method IS NOT NULL AND volume_method = '{VolumeMethod.MESH_SURFACE_INTEGRAL.value}' "
            "AND volume_unavailable_cause IS NULL "
            "AND volume_not_calculated_cause IS NULL) OR "
            f"(volume_state = '{VolumeState.UNAVAILABLE.value}' "
            "AND volume_mm3 IS NULL "
            f"AND volume_method IS NOT NULL AND volume_method = '{VolumeMethod.MESH_SURFACE_INTEGRAL.value}' "
            "AND volume_unavailable_cause IS NOT NULL "
            "AND volume_not_calculated_cause IS NULL) OR "
            f"(volume_state = '{VolumeState.NOT_CALCULATED.value}' "
            "AND volume_mm3 IS NULL AND volume_method IS NULL "
            "AND volume_unavailable_cause IS NULL "
            "AND volume_not_calculated_cause IS NOT NULL) OR "
            f"(volume_state = '{VolumeState.LEGACY_UNASSESSED.value}' "
            f"AND (volume_mm3 IS NULL OR (volume_mm3 >= {-float_info.max!r} "
            f"AND volume_mm3 <= {float_info.max!r})) "
            "AND volume_method IS NULL "
            "AND volume_unavailable_cause IS NULL "
            "AND volume_not_calculated_cause IS NULL)",
            name="volume_evidence",
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    file_id: int = Field(foreign_key="files.id", unique=True, index=True)

    # Slicer
    slicer_name: Optional[str] = Field(default=None, max_length=64)
    # Slicer facts are copied from free-form header comments. They are display
    # text with no index, so they are unbounded rather than cut or refused.
    slicer_version: Optional[str] = Field(
        default=None, sa_column=Column(Text, nullable=True)
    )
    printer_model: Optional[str] = Field(
        default=None, sa_column=Column(Text, nullable=True)
    )
    nozzle_diameter_mm: Optional[float] = None
    layer_height_mm: Optional[float] = None
    first_layer_height_mm: Optional[float] = None
    infill_percent: Optional[float] = None
    wall_loops: Optional[int] = None
    top_shell_layers: Optional[int] = None
    bottom_shell_layers: Optional[int] = None
    support_material: Optional[bool] = None
    nozzle_temperature_c: Optional[float] = None
    bed_temperature_c: Optional[float] = None

    layer_count: Optional[int] = None
    exposure_time_s: Optional[float] = None
    resin_volume_ml: Optional[float] = None

    # Print stats
    estimated_time_s: Optional[int] = None
    filament_weight_g: Optional[float] = None
    filament_length_mm: Optional[float] = None
    filament_cost: Optional[float] = None
    material_type: Optional[str] = Field(
        default=None, sa_column=Column(Text, nullable=True)
    )
    material_brand: Optional[str] = Field(
        default=None, sa_column=Column(Text, nullable=True)
    )
    native_context_json: Optional[str] = Field(
        default=None, sa_column=Column(Text, nullable=True)
    )

    # Geometry (filled later by Trimesh; left None in Stage 1 for STL/3MF)
    bbox_x_mm: Optional[float] = None
    bbox_y_mm: Optional[float] = None
    bbox_z_mm: Optional[float] = None
    volume_mm3: Optional[float] = None
    volume_state: VolumeState = Field(
        default=VolumeState.NOT_CALCULATED,
        sa_column=Column(
            EnumText(VolumeState),
            nullable=False,
            server_default=VolumeState.NOT_CALCULATED.value,
        ),
    )
    # Nullability belongs to the exclusive persisted variants; the public
    # result requires every applicable field and rejects incompatible states.
    volume_method: Optional[VolumeMethod] = Field(
        default=None,
        sa_column=Column(EnumText(VolumeMethod), nullable=True),
    )
    volume_unavailable_cause: Optional[VolumeUnavailableCause] = Field(
        default=None,
        sa_column=Column(EnumText(VolumeUnavailableCause), nullable=True),
    )
    volume_not_calculated_cause: Optional[VolumeNotCalculatedCause] = Field(
        default=VolumeNotCalculatedCause.ENRICHMENT_PENDING,
        sa_column=Column(
            EnumText(VolumeNotCalculatedCause).evaluates_none(),
            nullable=True,
            server_default=VolumeNotCalculatedCause.ENRICHMENT_PENDING.value,
        ),
    )
    triangle_count: Optional[int] = None

    created_at: NaiveDatetime = Field(default_factory=utcnow)

    file: Optional["File"] = Relationship(back_populates="file_metadata")


class ArtifactMaterialRequirement(SQLModel, table=True):
    """Per-tool material facts parsed from one G-code Artifact."""

    __tablename__ = "artifact_material_requirements"
    __table_args__ = (
        UniqueConstraint(
            "file_id", "tool_index", name="uq_artifact_material_requirement_tool"
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    file_id: int = Field(foreign_key="files.id", index=True)
    tool_index: int = Field(default=0)
    material_type: Optional[str] = Field(
        default=None, sa_column=Column(Text, nullable=True)
    )
    color_hex: Optional[str] = Field(default=None, max_length=16)
    created_at: NaiveDatetime = Field(default_factory=utcnow)
    updated_at: NaiveDatetime = Field(default_factory=utcnow)


class FilePlate(SQLModel, table=True):
    """One plate of a slicer project 3MF and its rectangle of the build.

    Derived from the Artifact's bytes by the ``plates`` derivative; an Artifact
    without plates has no rows.
    """

    __tablename__ = "file_plates"
    __table_args__ = (
        UniqueConstraint("file_id", "number", name="uq_file_plates_file_number"),
        CheckConstraint("number >= 1", name="number_positive"),
        CheckConstraint("object_count >= 0", name="object_count_non_negative"),
        CheckConstraint("min_x < max_x AND min_y < max_y", name="region_ordered"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    file_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("files.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        )
    )
    number: int
    # The slicer leaves a plate unnamed until the user names it.
    name: Optional[str] = Field(default=None, max_length=1024)
    object_count: int
    project_filament_count: int | None = None
    # The archive member holding the plate's preview, when the slicer saved one.
    image_member: Optional[str] = Field(default=None, max_length=256)
    min_x: float | None = None
    min_y: float | None = None
    max_x: float | None = None
    max_y: float | None = None


class FilePlateMaterialRequirement(SQLModel, table=True):
    """Logical filaments used by this plate's toolpath."""

    __tablename__ = "file_plate_material_requirements"

    plate_id: int = Field(
        sa_column=Column(
            Integer, ForeignKey("file_plates.id", ondelete="CASCADE"), primary_key=True
        )
    )
    tool_index: int = Field(primary_key=True)
    material_type: str | None = Field(default=None, sa_column=Column(Text))
    color_hex: str | None = Field(default=None, max_length=16)
    used_g: float | None = None


class File(SQLModel, table=True):
    """Physical artifact stored on disk; many-to-one with Model."""

    __tablename__ = "files"
    __table_args__ = (
        Index("uq_files_model_version", "model_id", "version", unique=True),
        Index("ix_files_model_deleted_type", "model_id", "deleted_at", "file_type"),
        # A Design Version's live Artifacts. Matching both the version and the
        # live predicate keeps SQLite on this index without statistics, where
        # a lone version index loses to ix_files_deleted_at and walks the vault.
        Index(
            "ix_files_version_deleted_type",
            "design_version_id",
            "deleted_at",
            "file_type",
        ),
        Index("ix_files_uploaded_id", "uploaded_at", "id"),
        Index("ix_files_viewer_requested_id", "viewer_requested_at", "id"),
        Index(
            "ix_files_canonical_3mf_requested_id", "canonical_3mf_requested_at", "id"
        ),
        Index(
            "ix_files_project_conversion_requested_id",
            "project_conversion_requested_at",
            "id",
        ),
        # Recommendation is scoped to a Design Version: each version with live
        # G-code has exactly one recommended Revision.
        Index(
            "uq_files_live_recommended_gcode_version",
            "design_version_id",
            unique=True,
            sqlite_where=text(
                "file_type = 'GCODE' AND is_recommended = 1 AND deleted_at IS NULL"
            ),
            postgresql_where=text(
                "file_type = 'GCODE' AND is_recommended IS TRUE AND deleted_at IS NULL"
            ),
        ),
        ForeignKeyConstraint(
            ["model_id", "design_version_id"],
            ["design_versions.model_id", "design_versions.id"],
            name="fk_files_design_version",
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    model_id: int = Field(foreign_key="models.id", index=True)
    # The Design Version this Artifact belongs to. Never changes: activation
    # moves the Model's pointer, not its Artifacts.
    design_version_id: int = Field(sa_column=Column(Integer, nullable=False))

    # PATH_MAX: the longest path a local filesystem lets us open (#633).
    path: str = Field(max_length=4096)
    original_filename: str = Field(max_length=512)
    # Extensible source formats are stored as enum names in a plain string
    # column. PostgreSQL's native enum cannot accept a new label through
    # Alembic autogenerate, while SQLAlchemy still returns FileType values.
    file_type: FileType = Field(
        sa_column=Column(
            SAEnum(FileType, native_enum=False), nullable=False, index=True
        )
    )
    version: int = Field(default=1)
    size_bytes: int
    sha256: str = Field(index=True, max_length=64)
    revision_label: Optional[str] = Field(default=None, max_length=128)
    revision_status: Optional[FileRevisionStatus] = Field(default=None, index=True)
    revision_notes: Optional[str] = None
    production_estimate: Optional[dict[str, Any]] = Field(
        default=None, sa_column=Column(JSON(none_as_null=True), nullable=True)
    )
    is_recommended: bool = Field(default=False, index=True)

    # External libraries (NAS folder mirroring). When ``is_external`` is true the
    # blob lives on a user-managed external root (``path`` is its absolute path on
    # that root) — PrintStash indexes/serves it but never owns or deletes the bytes.
    # ``source_mtime`` is the on-disk mtime captured at scan time, used alongside
    # ``size_bytes`` for cheap change detection on subsequent scans.
    is_external: bool = Field(default=False, index=True)
    external_library_id: Optional[int] = Field(
        default=None, foreign_key="external_libraries.id", index=True
    )
    # Remote libraries keep a provider-relative immutable key here. ``path``
    # remains the stable display/resolution URI and is never interpreted as a
    # local pathname by ArtifactContent.
    source_key: Optional[str] = Field(default=None, max_length=4096, index=True)
    source_mtime: Optional[float] = None
    source_etag: Optional[str] = Field(
        default=None, sa_column=Column(Text, nullable=True)
    )
    source_version_id: Optional[str] = Field(
        default=None, sa_column=Column(Text, nullable=True)
    )
    # Last time discovery read and hashed the source bytes. Metadata-only scans
    # remain cheap, while a rotating weekly sweep still catches content changes
    # on appliances that preserve both size and mtime.
    source_verified_at: Optional[NaiveDatetime] = Field(default=None, index=True)
    ingestion_key: Optional[str] = Field(
        default=None, max_length=64, unique=True, index=True
    )
    thumbnail_path: Optional[str] = Field(default=None, max_length=2048)
    # Durable demand: scans never convert unopened mesh previews.
    viewer_requested_at: Optional[NaiveDatetime] = Field(default=None, index=True)
    # Durable demand for the canonical 3MF download; never derived unasked.
    canonical_3mf_requested_at: Optional[NaiveDatetime] = Field(default=None)
    # Durable demand for the project converted for the other slicer.
    project_conversion_requested_at: Optional[NaiveDatetime] = Field(default=None)

    uploaded_at: NaiveDatetime = Field(default_factory=utcnow, index=True)
    deleted_at: Optional[NaiveDatetime] = Field(default=None, index=True)
    deleted_by: Optional[int] = Field(default=None, foreign_key="users.id")
    purge_token: Optional[str] = Field(default=None, max_length=64, index=True)

    model: Optional["Model"] = Relationship(
        back_populates="files",
        sa_relationship_kwargs={"foreign_keys": "File.model_id"},
    )
    file_metadata: Optional[Metadata] = Relationship(
        back_populates="file",
        sa_relationship_kwargs={"uselist": False, "cascade": "all, delete-orphan"},
    )


# ---------------------------------------------------------------------------
# Collections (hierarchical) & Tags (flat, many-to-many)
# ---------------------------------------------------------------------------


class Collection(SQLModel, table=True):
    """Hierarchical collection. Self-referential via parent_id.

    `path` is the materialised slash-joined slug chain ("functional/brackets"),
    used for fast filtering and stable URLs.
    """

    __tablename__ = "collections"

    id: Optional[int] = Field(default=None, primary_key=True)
    edit_epoch: ClassVar[Mapped[str]]
    edit_version: int = Field(
        default=1, sa_column=Column(BigInteger, nullable=False, server_default="1")
    )
    # NAME_MAX: the longest folder name a POSIX, SMB or NTFS share holds.
    name: str = Field(max_length=255)
    # Generated by taxonomy.collection_slug, which keeps a slug within 128.
    slug: str = Field(max_length=128, index=True)
    parent_id: Optional[int] = Field(
        default=None, foreign_key="collections.id", index=True
    )
    # Slugs are ASCII, so 2048 characters stay inside PostgreSQL's B-tree
    # entry limit. taxonomy.collection_child_path refuses a deeper tree.
    path: str = Field(max_length=2048, unique=True, index=True)

    # Short markdown description shown on top of the collection view. Image refs
    # point at /collections/{id}/images/{name} (self-hosted).
    readme: Optional[str] = Field(default=None, sa_column=Column(Text))
    cover_selection: dict[str, Any] | None = Field(
        default=None, sa_column=Column(JSON(none_as_null=True), nullable=True)
    )

    deleted_at: Optional[NaiveDatetime] = Field(default=None, index=True)
    deleted_by: Optional[int] = Field(default=None, foreign_key="users.id")
    purge_token: Optional[str] = Field(default=None, max_length=64, index=True)
    created_by: Optional[int] = Field(default=None, foreign_key="users.id")
    updated_by: Optional[int] = Field(default=None, foreign_key="users.id")
    created_at: NaiveDatetime = Field(default_factory=utcnow)


class Tag(SQLModel, table=True):
    __tablename__ = "tags"

    id: Optional[int] = Field(default=None, primary_key=True)
    name: str = Field(max_length=255, unique=True, index=True)
    slug: str = Field(max_length=255, unique=True, index=True)
    deleted_at: Optional[NaiveDatetime] = Field(default=None, index=True)
    deleted_by: Optional[int] = Field(default=None, foreign_key="users.id")
    created_by: Optional[int] = Field(default=None, foreign_key="users.id")
    updated_by: Optional[int] = Field(default=None, foreign_key="users.id")
    created_at: NaiveDatetime = Field(default_factory=utcnow)


class ModelTagLink(SQLModel, table=True):
    """Association table for Model <-> Tag."""

    __tablename__ = "model_tags"

    model_id: Optional[int] = Field(
        default=None, foreign_key="models.id", primary_key=True
    )
    tag_id: Optional[int] = Field(default=None, foreign_key="tags.id", primary_key=True)


class MultipartModelTagLink(SQLModel, table=True):
    """Association table for MultipartModel <-> Tag."""

    __tablename__ = "multipart_model_tags"

    multipart_model_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("multipart_models.id", ondelete="CASCADE"),
            primary_key=True,
        )
    )
    tag_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("tags.id", ondelete="CASCADE"),
            primary_key=True,
            index=True,
        )
    )


class CollectionTagLink(SQLModel, table=True):
    """Association table for Collection <-> Tag."""

    __tablename__ = "collection_tags"

    collection_id: Optional[int] = Field(
        default=None, foreign_key="collections.id", primary_key=True
    )
    tag_id: Optional[int] = Field(
        default=None, foreign_key="tags.id", primary_key=True, index=True
    )


class FileTagLink(SQLModel, table=True):
    """Association table for Artifact <-> Tag."""

    __tablename__ = "file_tags"

    file_id: Optional[int] = Field(
        default=None, foreign_key="files.id", primary_key=True
    )
    tag_id: Optional[int] = Field(
        default=None, foreign_key="tags.id", primary_key=True, index=True
    )


class PartGroup(SQLModel, table=True):
    """One replaceable physical role within a Model."""

    __tablename__ = "part_groups"
    __table_args__ = (
        UniqueConstraint("model_id", "name_key", name="uq_part_groups_model_name_key"),
        UniqueConstraint(
            "model_id", "sort_order", name="uq_part_groups_model_sort_order"
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    model_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("models.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        )
    )
    name: str = Field(max_length=128)
    name_key: str = Field(max_length=128)
    sort_order: int = Field(default=0)
    created_at: NaiveDatetime = Field(default_factory=utcnow)


class PartOption(SQLModel, table=True):
    """One complete printable Model choice within a Part Group.

    ``file_id`` remains nullable for the short-lived artifact-based contract so
    databases upgraded through 0.13.0 keep their data. New writes use
    ``model_id``: the member Model retains its own mesh, preview and revisions.
    """

    __tablename__ = "part_options"
    __table_args__ = (
        UniqueConstraint(
            "part_group_id", "name_key", name="uq_part_options_group_name_key"
        ),
        UniqueConstraint(
            "part_group_id", "sort_order", name="uq_part_options_group_sort_order"
        ),
        UniqueConstraint("file_id", name="uq_part_options_file_id"),
        UniqueConstraint("model_id", name="uq_part_options_model_id"),
        CheckConstraint(
            "(file_id IS NULL) != (model_id IS NULL)",
            name="part_option_exactly_one_target",
        ),
        Index(
            "uq_part_options_one_default",
            "part_group_id",
            unique=True,
            sqlite_where=text("is_default = 1"),
            postgresql_where=text("is_default IS TRUE"),
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    part_group_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("part_groups.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        )
    )
    file_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            Integer,
            ForeignKey("files.id", ondelete="CASCADE"),
            nullable=True,
        ),
    )
    model_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            Integer,
            ForeignKey("models.id", ondelete="CASCADE"),
            nullable=True,
        ),
    )
    name: str = Field(max_length=128)
    name_key: str = Field(max_length=128)
    sort_order: int = Field(default=0)
    is_default: bool = Field(default=False)
    created_at: NaiveDatetime = Field(default_factory=utcnow)


class ModelStar(SQLModel, table=True):
    """Per-user favorite marker for a live Model."""

    __tablename__ = "model_stars"
    __table_args__ = (
        UniqueConstraint("user_id", "model_id", name="uq_model_stars_user_model"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="users.id", index=True, ondelete="CASCADE")
    model_id: int = Field(foreign_key="models.id", index=True, ondelete="CASCADE")
    created_at: NaiveDatetime = Field(default_factory=utcnow)


class SavedView(SQLModel, table=True):
    """Named model-list filters owned by one user."""

    __tablename__ = "saved_views"
    __table_args__ = (
        UniqueConstraint("user_id", "name", name="uq_saved_views_user_name"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="users.id", index=True, ondelete="CASCADE")
    name: str = Field(max_length=128)
    filters_json: str = Field(default="{}", sa_column=Column(Text, nullable=False))
    created_at: NaiveDatetime = Field(default_factory=utcnow)
    updated_at: NaiveDatetime = Field(default_factory=utcnow)


class Model(SQLModel, table=True):
    """Logical asset with a permanent identity and a history of Design Versions.

    ``hash`` is the creation key (source mesh sha256, gcode fallback). It never
    changes; ingestion resolves digests through ``design_source_hashes``.
    """

    __tablename__ = "models"
    cover_filename: ClassVar[Mapped[str | None]]
    __table_args__ = (
        Index(
            "ix_models_deleted_updated_id_collection",
            "deleted_at",
            "updated_at",
            "id",
            "collection_id",
        ),
        Index(
            "ix_models_deleted_collection_updated_id",
            "deleted_at",
            "collection_id",
            "updated_at",
            "id",
        ),
        # The active version must be one of this Model's own versions.
        ForeignKeyConstraint(
            ["id", "active_design_version_id"],
            ["design_versions.model_id", "design_versions.id"],
            name="fk_models_active_design_version",
            use_alter=True,
        ),
    )

    # Explicit: the composite active-version foreign key includes this column,
    # which would otherwise switch off its generated value.
    id: Optional[int] = Field(
        default=None, primary_key=True, sa_column_kwargs={"autoincrement": True}
    )
    edit_epoch: ClassVar[Mapped[str]]
    edit_version: int = Field(
        default=1, sa_column=Column(BigInteger, nullable=False, server_default="1")
    )
    name: str = Field(index=True, max_length=255)
    slug: str = Field(index=True, unique=True, max_length=255)
    hash: str = Field(index=True, unique=True, max_length=64)
    # Allocated atomically before an Artifact is persisted. Keeping the counter
    # on the owning Model turns version selection into a row-level write instead
    # of the racy ``MAX(files.version) + 1`` read.
    next_file_version: int = Field(
        default=1,
        sa_column=Column(Integer, nullable=False, server_default="1"),
    )
    # Design Version numbers, allocated the same way as Artifact versions.
    next_design_version_number: int = Field(
        default=1,
        sa_column=Column(Integer, nullable=False, server_default="1"),
    )
    # The design used for normal browsing and default printing. Set to the
    # first version when it is created and changed only by explicit activation;
    # NULL only while the Model has no Artifact yet.
    active_design_version_id: Optional[int] = Field(
        default=None, sa_column=Column(Integer, nullable=True, index=True)
    )

    collection_id: Optional[int] = Field(
        default=None, foreign_key="collections.id", index=True
    )
    description: Optional[str] = None
    source_url: Optional[str] = Field(default=None, max_length=2048)
    thumbnail_path: Optional[str] = Field(default=None, max_length=512)
    thumbnail_file_id: Optional[int] = Field(default=None, foreign_key="files.id")

    deleted_at: Optional[NaiveDatetime] = Field(default=None, index=True)
    deleted_by: Optional[int] = Field(default=None, foreign_key="users.id")
    purge_token: Optional[str] = Field(default=None, max_length=64, index=True)
    created_by: Optional[int] = Field(default=None, foreign_key="users.id")
    updated_by: Optional[int] = Field(default=None, foreign_key="users.id")
    created_at: NaiveDatetime = Field(default_factory=utcnow)
    updated_at: NaiveDatetime = Field(default_factory=utcnow, index=True)

    files: List[File] = Relationship(
        back_populates="model",
        sa_relationship_kwargs={
            "cascade": "all, delete-orphan",
            "foreign_keys": "File.model_id",
        },
    )
    tags: List[Tag] = Relationship(
        link_model=ModelTagLink,
        sa_relationship_kwargs={"lazy": "selectin"},
    )
    collection_rel: Optional["Collection"] = Relationship(
        sa_relationship_kwargs={
            "primaryjoin": "Model.collection_id == Collection.id",
            "lazy": "selectin",
        },
    )


class ModelCover(SQLModel, table=True):
    """User-chosen presentation, independent of every Artifact derivative."""

    __tablename__ = "model_covers"
    __table_args__ = (
        CheckConstraint("size_bytes > 0", name="model_cover_size_positive"),
    )

    model_id: int = Field(primary_key=True, foreign_key="models.id", ondelete="CASCADE")
    filename: str = Field(max_length=255)
    size_bytes: int = Field(gt=0)
    sha256: str = Field(max_length=64)


class MultipartModel(SQLModel, table=True):
    """A named composition of printable Models.

    This is deliberately separate from ``Model``: composing models never moves
    or owns their files and revisions. The organised library may group member
    cards under this entity, while their identity and direct routes remain
    intact. A model may be used by many multipart models.
    """

    __tablename__ = "multipart_models"
    __table_args__ = (
        UniqueConstraint("slug", name="uq_multipart_models_slug"),
        Index(
            "ix_multipart_models_deleted_updated_id_collection",
            "deleted_at",
            "updated_at",
            "id",
            "collection_id",
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    edit_epoch: ClassVar[Mapped[str]]
    edit_version: int = Field(
        default=1, sa_column=Column(BigInteger, nullable=False, server_default="1")
    )
    name: str = Field(max_length=255, index=True)
    slug: str = Field(max_length=255)
    description: Optional[str] = Field(default=None, sa_column=Column(Text))
    collection_id: Optional[int] = Field(
        default=None, foreign_key="collections.id", index=True
    )
    cover_model_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            Integer,
            ForeignKey("models.id", ondelete="SET NULL"),
            nullable=True,
            index=True,
        ),
    )
    cover_image_url: Optional[str] = Field(default=None, max_length=2083)
    cover_filename: Optional[str] = Field(default=None, max_length=255)
    cover_content_type: Optional[str] = Field(default=None, max_length=64)
    cover_size_bytes: Optional[int] = Field(default=None, ge=0)
    created_by: Optional[int] = Field(default=None, foreign_key="users.id")
    updated_by: Optional[int] = Field(default=None, foreign_key="users.id")
    created_at: NaiveDatetime = Field(default_factory=utcnow)
    updated_at: NaiveDatetime = Field(default_factory=utcnow, index=True)

    deleted_at: Optional[NaiveDatetime] = Field(default=None, index=True)
    deleted_by: Optional[int] = Field(default=None, foreign_key="users.id")
    purge_token: Optional[str] = Field(default=None, max_length=64, index=True)


class MultipartModelStar(SQLModel, table=True):
    """Per-user favorite marker for a multipart set."""

    __tablename__ = "multipart_model_stars"
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "multipart_model_id",
            name="uq_multipart_model_stars_user_model",
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="users.id", index=True, ondelete="CASCADE")
    multipart_model_id: int = Field(
        foreign_key="multipart_models.id", index=True, ondelete="CASCADE"
    )
    created_at: NaiveDatetime = Field(default_factory=utcnow)


class MultipartPart(SQLModel, table=True):
    """A named physical part in a ``MultipartModel``."""

    __tablename__ = "multipart_parts"
    __table_args__ = (
        UniqueConstraint(
            "multipart_model_id", "name_key", name="uq_multipart_parts_model_name_key"
        ),
        UniqueConstraint(
            "multipart_model_id",
            "sort_order",
            name="uq_multipart_parts_model_sort_order",
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    multipart_model_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("multipart_models.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        )
    )
    quantity: int = Field(
        default=1, sa_column=Column(Integer, nullable=False, server_default="1")
    )
    name: str = Field(max_length=128)
    name_key: str = Field(max_length=128)
    sort_order: int = Field(default=0)
    created_at: NaiveDatetime = Field(default_factory=utcnow)
    updated_at: NaiveDatetime = Field(default_factory=utcnow)


class MultipartModelChoice(SQLModel, table=True):
    """A Model selected as one possible choice for a multipart part.

    ``source_file_id`` and ``label`` retain the identity of choices imported
    from the pre-0.13 nested part-option tables.  A legacy composition may
    contain more than one file from the same Model, so the source file is
    deliberately metadata rather than another uniqueness key.
    """

    __tablename__ = "multipart_model_choices"
    __table_args__ = (
        UniqueConstraint(
            "multipart_part_id",
            "sort_order",
            name="uq_multipart_choices_part_sort_order",
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    multipart_model_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("multipart_models.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        )
    )
    multipart_part_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("multipart_parts.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        )
    )
    # Do not cascade Model deletion into the aggregate.  Purge detaches this
    # row explicitly and removes an empty part; normal DB deletes are guarded by
    # the FK so a caller cannot silently lose composition data.
    model_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("models.id"),
            nullable=False,
            index=True,
        )
    )
    source_file_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            Integer,
            ForeignKey("files.id", ondelete="SET NULL"),
            nullable=True,
            index=True,
        ),
    )
    label: Optional[str] = Field(default=None, max_length=128)
    sort_order: int = Field(default=0)
    created_at: NaiveDatetime = Field(default_factory=utcnow)


class Document(SQLModel, table=True):
    """A library Document or one owned by a Model. Binary files live in storage."""

    __tablename__ = "documents"
    __table_args__ = (
        CheckConstraint(
            "model_id IS NULL OR (collection_id IS NULL AND multipart_model_id IS NULL)",
            name="document_model_owns_scope",
        ),
        Index("uq_documents_create_request_key", "create_request_key", unique=True),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    edit_epoch: ClassVar[Mapped[str]]
    edit_version: int = Field(
        default=1, sa_column=Column(BigInteger, nullable=False, server_default="1")
    )
    name: str = Field(index=True, max_length=255)
    kind: DocumentKind = Field(index=True)
    collection_id: Optional[int] = Field(
        default=None, foreign_key="collections.id", index=True
    )
    multipart_model_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            Integer,
            ForeignKey("multipart_models.id", ondelete="SET NULL"),
            nullable=True,
            index=True,
        ),
    )

    model_id: Optional[int] = Field(default=None, foreign_key="models.id", index=True)

    body: Optional[str] = Field(default=None, sa_column=Column(Text))  # markdown
    filename: Optional[str] = Field(default=None, max_length=255)  # binary
    size_bytes: Optional[int] = None
    sha256: Optional[str] = Field(default=None, max_length=64)

    create_request_key: str | None = Field(default=None, max_length=64)
    create_request_fingerprint: str | None = Field(default=None, max_length=64)

    deleted_at: Optional[NaiveDatetime] = Field(default=None, index=True)
    deleted_by: Optional[int] = Field(default=None, foreign_key="users.id")
    purge_token: Optional[str] = Field(default=None, max_length=64, index=True)
    created_by: Optional[int] = Field(default=None, foreign_key="users.id")
    updated_by: Optional[int] = Field(default=None, foreign_key="users.id")
    created_at: NaiveDatetime = Field(default_factory=utcnow)
    updated_at: NaiveDatetime = Field(default_factory=utcnow, index=True)


class LibraryRevision(SQLModel, table=True):
    """Transactionally maintained authority for revision-checked browse pages."""

    __tablename__ = "library_revision"
    __table_args__ = (CheckConstraint("id = 1", name="library_revision_singleton"),)

    id: int = Field(default=1, primary_key=True)
    epoch: str = Field(max_length=32)
    authorization_revision: int = Field(
        default=0, sa_column=Column(BigInteger, nullable=False, server_default="0")
    )
    revision: int = Field(
        default=0, sa_column=Column(BigInteger, nullable=False, server_default="0")
    )
    # Advanced by derived mesh measurements (library_browse_v5). Only a view
    # that filters by measured extent depends on it; ``revision`` ignores them.
    geometry_revision: int = Field(
        default=0, sa_column=Column(BigInteger, nullable=False, server_default="0")
    )


# Capture the database incarnation in the same SELECT as each editing version.
# This is an uncorrelated read expression, not a table column or a per-row query.
# Snapshot/export code continues to copy only the durable table columns.
for _editable_aggregate in (Collection, Model, MultipartModel, Document):
    _editable_aggregate.edit_epoch = column_property(
        select(LibraryRevision.epoch).where(LibraryRevision.id == 1).scalar_subquery()
    )

# A bounded primary-key lookup in the Model SELECT, never a per-card query.
# Keeping user presentation in its own table leaves derivative pointers intact.
Model.cover_filename = column_property(
    select(ModelCover.filename)
    .where(ModelCover.model_id == Model.id)
    .correlate_except(ModelCover)
    .scalar_subquery()
)
