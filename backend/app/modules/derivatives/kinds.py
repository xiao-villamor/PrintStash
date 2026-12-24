"""Which derivatives exist, which Artifacts they apply to, and their recipes.

A derivative is a pure function of one Artifact's bytes plus a recipe. Kinds
are grouped by the producer that computes them together: one mesh load yields
geometry and a rendered thumbnail, one G-code header read yields slicer
metadata and the embedded thumbnail. Each group is one job definition; each
kind in it has its own recipe version.

**Bumping a recipe.** A recipe version is the code's statement that the output
of a kind would now differ for the same bytes. Increase it, by hand, in the
same change that alters what the producer emits for a kind (a new renderer, a
parser that reads a field it used to miss, a different encoding). Nothing else
is needed: the derivative source finds every Artifact without a row at the new
version with an anti-join and re-derives it at backfill priority, and each old
output stays visible until its replacement is ready. Do not bump for a refactor
that cannot change any output.

An Artifact has one primary group (mesh or G-code) and may also have independent
secondary groups (previews, plates, toolpath, viewer STL). A kind's recipe
version is read relative to its producer group. A group may
version a kind separately for one source format, when only that format's
reader changed: bumping it re-derives those Artifacts and no others. A version
is therefore always read for a file (``recipes_for``), never for a group alone.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import (
    ColumnElement,
    Integer,
    and_,
    case,
    false,
    func,
    literal,
    or_,
    true,
)
from sqlmodel import col

from app.db.models import SENTINEL_FILE_HASH, DerivativeKind, File, FileType, JobKind
from app.modules.media.three_mf_plates import PlateLayoutFailure
from app.modules.media.three_mf_profile import ProfileFailure

# Recipe versions. Bump rule: see the module docstring.
MESH_GEOMETRY_RECIPE = 12
MESH_THUMBNAIL_RECIPE = 24
# 3MF scenes are read through lib3mf in single precision.
THREE_MF_GEOMETRY_RECIPE = 15
# 21 selects embedded covers by default and records picture availability.
THREE_MF_THUMBNAIL_RECIPE = 29
THREE_MF_VIEWER_STL_RECIPE = 6
# STEP is tessellated with OCCT 8 at 0.05 mm linear deflection.
STEP_GEOMETRY_RECIPE = 14
# Keep this above the shared thumbnail recipe so a shared row cannot satisfy
# the STEP-specific producer, even after a shared recipe bump.
STEP_THUMBNAIL_RECIPE = 26
STEP_VIEWER_STL_RECIPE = 5
GCODE_METADATA_RECIPE = 13
GCODE_THUMBNAIL_RECIPE = 8
TOOLPATH_RECIPE = 1
VIEWER_STL_RECIPE = 3
# The browser viewer's compact mesh (backend/rust/src/viewer_mesh.rs FORMAT 1).
VIEWER_MESH_RECIPE = 1
PLATES_RECIPE = 2
# Reads the slicer behind a long MakerWorld description.
PROJECT_PROFILE_RECIPE = 4
PREVIEWS_RECIPE = 3
# Includes orbit and full-size cover views.
PREVIEWS_RECIPE = 10
CANONICAL_3MF_RECIPE = 1
PROJECT_CONVERSION_RECIPE = 2
VIEWER_TYPES = (
    FileType.THREE_MF,
    FileType.OBJ,
    FileType.GLB,
    FileType.PLY,
    FileType.GLTF,
    FileType.THREE_DM,
    FileType.FBX,
    FileType.STEP,
)

MESH_TYPES = (
    FileType.STL,
    FileType.THREE_MF,
    FileType.OBJ,
    FileType.GLB,
    FileType.PLY,
    FileType.GLTF,
    FileType.THREE_DM,
    FileType.FBX,
    FileType.STEP,
)
BINARY_GCODE_SUFFIXES = (".bgcode", ".bgc")
# Sources the canonical 3MF writer reads (``media.canonical_3mf``).
CANONICAL_3MF_TYPES = (FileType.STL, FileType.THREE_MF)


@dataclass(frozen=True)
class DerivativeGroup:
    """One producer: a job definition and the kinds it derives together.

    ``applies`` is the SQL predicate over ``files`` selecting the Artifacts
    this group derives for; ``applies_to`` is the same rule for one row.
    Both are stated per group, so a group is never assumed by elimination.

    ``demand`` names the ``files`` timestamp an on-demand group derives for
    (``on_demand.request`` sets it): only requested Artifacts are owed, and a
    request is what makes the work interactive. Groups without one derive for
    every applicable Artifact.

    ``final_failures`` are the reasons that follow from the Artifact's bytes
    alone. Another attempt at the same recipe cannot end differently, so a
    reader is never offered one. A reason that also depends on this server,
    such as its memory limits, does not belong here.
    """

    definition: JobKind
    recipes: dict[DerivativeKind, int]
    label: str
    applies: Callable[[], Any]
    applies_to: Callable[[File], bool]
    format_recipes: dict[FileType, dict[DerivativeKind, int]] = field(
        default_factory=dict
    )
    demand: str | None = None
    final_failures: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        for overrides in self.format_recipes.values():
            if not overrides.keys() <= self.recipes.keys():
                raise ValueError(
                    "a format recipe must version one of the group's kinds"
                )

    @property
    def kinds(self) -> tuple[DerivativeKind, ...]:
        """The group's kinds in declaration order, without their versions."""
        return tuple(self.recipes)

    def recipes_for(self, file_type: FileType) -> dict[DerivativeKind, int]:
        """Every kind of the group at its current version for ``file_type``."""
        return {**self.recipes, **self.format_recipes.get(file_type, {})}

    def recipe_column(self, kind: DerivativeKind) -> ColumnElement[int]:
        """``kind``'s current version for the ``files`` row in scope, in SQL."""
        versions = [
            (file_type, overrides[kind])
            for file_type, overrides in self.format_recipes.items()
            if kind in overrides
        ]
        if not versions:
            return literal(self.recipes[kind], Integer)
        return case(
            *(
                (col(File.file_type) == file_type, version)
                for file_type, version in versions
            ),
            else_=self.recipes[kind],
        )


def _real() -> Any:
    return col(File.sha256) != SENTINEL_FILE_HASH


def _viewer_mesh_encoder() -> bool:
    """Whether this server's native module can encode viewer meshes."""
    from app.modules.media.viewer_mesh import available

    return available()


def _is_binary_gcode(file: File) -> bool:
    return file.file_type == FileType.GCODE and file.original_filename.lower().endswith(
        BINARY_GCODE_SUFFIXES
    )


GROUPS: tuple[DerivativeGroup, ...] = (
    DerivativeGroup(
        definition=JobKind.DERIVATIVES_PROJECT_PROFILE,
        recipes={DerivativeKind.PROJECT_PROFILE: PROJECT_PROFILE_RECIPE},
        label="3MF project settings",
        final_failures=frozenset(ProfileFailure),
        applies=lambda: and_(_real(), col(File.file_type) == FileType.THREE_MF),
        applies_to=lambda file: (
            file.sha256 != SENTINEL_FILE_HASH and file.file_type == FileType.THREE_MF
        ),
    ),
    DerivativeGroup(
        definition=JobKind.DERIVATIVES_PREVIEWS,
        recipes={DerivativeKind.PREVIEWS: PREVIEWS_RECIPE},
        label="Multi-angle previews",
        applies=lambda: and_(_real(), col(File.file_type).in_(MESH_TYPES)),
        applies_to=lambda file: (
            file.sha256 != SENTINEL_FILE_HASH and file.file_type in MESH_TYPES
        ),
    ),
    DerivativeGroup(
        definition=JobKind.DERIVATIVES_MESH,
        recipes={
            DerivativeKind.METADATA: MESH_GEOMETRY_RECIPE,
            DerivativeKind.THUMBNAIL: MESH_THUMBNAIL_RECIPE,
        },
        format_recipes={
            FileType.THREE_MF: {
                DerivativeKind.METADATA: THREE_MF_GEOMETRY_RECIPE,
                DerivativeKind.THUMBNAIL: THREE_MF_THUMBNAIL_RECIPE,
            },
            FileType.STEP: {
                DerivativeKind.METADATA: STEP_GEOMETRY_RECIPE,
                DerivativeKind.THUMBNAIL: STEP_THUMBNAIL_RECIPE,
            },
        },
        label="Mesh geometry and thumbnails",
        applies=lambda: and_(_real(), col(File.file_type).in_(MESH_TYPES)),
        applies_to=lambda file: (
            file.sha256 != SENTINEL_FILE_HASH and file.file_type in MESH_TYPES
        ),
    ),
    DerivativeGroup(
        definition=JobKind.DERIVATIVES_GCODE,
        recipes={
            DerivativeKind.METADATA: GCODE_METADATA_RECIPE,
            DerivativeKind.THUMBNAIL: GCODE_THUMBNAIL_RECIPE,
        },
        format_recipes={
            FileType.RESIN: {
                DerivativeKind.METADATA: 1,
                DerivativeKind.THUMBNAIL: 1,
            }
        },
        label="Sliced-file metadata and thumbnails",
        applies=lambda: and_(
            _real(), col(File.file_type).in_((FileType.GCODE, FileType.RESIN))
        ),
        applies_to=lambda file: (
            file.sha256 != SENTINEL_FILE_HASH
            and file.file_type in (FileType.GCODE, FileType.RESIN)
        ),
    ),
    DerivativeGroup(
        definition=JobKind.DERIVATIVES_VIEWER_STL,
        recipes={DerivativeKind.VIEWER_STL: VIEWER_STL_RECIPE},
        format_recipes={
            FileType.THREE_MF: {DerivativeKind.VIEWER_STL: THREE_MF_VIEWER_STL_RECIPE},
            FileType.STEP: {DerivativeKind.VIEWER_STL: STEP_VIEWER_STL_RECIPE},
        },
        label="3D viewer previews",
        applies=lambda: and_(
            _real(),
            col(File.file_type).in_(VIEWER_TYPES),
            col(File.viewer_requested_at).is_not(None),
        ),
        applies_to=lambda file: (
            file.sha256 != SENTINEL_FILE_HASH
            and file.file_type in VIEWER_TYPES
            and file.viewer_requested_at is not None
        ),
        demand="viewer_requested_at",
    ),
    DerivativeGroup(
        # Every mesh, ahead of the first view: opening a Model downloads this
        # instead of the source STL or a converted one. A server built without
        # the native encoder owes none, and its viewer keeps reading the STL.
        definition=JobKind.DERIVATIVES_VIEWER_MESH,
        recipes={DerivativeKind.VIEWER_MESH: VIEWER_MESH_RECIPE},
        label="Compact 3D viewer meshes",
        applies=lambda: and_(
            _real(),
            col(File.file_type).in_(MESH_TYPES),
            true() if _viewer_mesh_encoder() else false(),
        ),
        applies_to=lambda file: (
            file.sha256 != SENTINEL_FILE_HASH
            and file.file_type in MESH_TYPES
            and _viewer_mesh_encoder()
        ),
    ),
    DerivativeGroup(
        definition=JobKind.DERIVATIVES_CANONICAL_3MF,
        recipes={DerivativeKind.CANONICAL_3MF: CANONICAL_3MF_RECIPE},
        label="Compact 3MF downloads",
        applies=lambda: and_(
            _real(),
            col(File.file_type).in_(CANONICAL_3MF_TYPES),
            col(File.canonical_3mf_requested_at).is_not(None),
        ),
        applies_to=lambda file: (
            file.sha256 != SENTINEL_FILE_HASH
            and file.file_type in CANONICAL_3MF_TYPES
            and file.canonical_3mf_requested_at is not None
        ),
        demand="canonical_3mf_requested_at",
    ),
    DerivativeGroup(
        definition=JobKind.DERIVATIVES_PROJECT_CONVERSION,
        recipes={DerivativeKind.PROJECT_CONVERSION: PROJECT_CONVERSION_RECIPE},
        label="Slicer project conversions",
        applies=lambda: and_(
            _real(),
            col(File.file_type) == FileType.THREE_MF,
            col(File.project_conversion_requested_at).is_not(None),
        ),
        applies_to=lambda file: (
            file.sha256 != SENTINEL_FILE_HASH
            and file.file_type == FileType.THREE_MF
            and file.project_conversion_requested_at is not None
        ),
        demand="project_conversion_requested_at",
    ),
    DerivativeGroup(
        definition=JobKind.DERIVATIVES_PLATES,
        recipes={DerivativeKind.PLATES: PLATES_RECIPE},
        label="3MF plates",
        final_failures=frozenset(PlateLayoutFailure),
        applies=lambda: and_(_real(), col(File.file_type) == FileType.THREE_MF),
        applies_to=lambda file: (
            file.sha256 != SENTINEL_FILE_HASH and file.file_type == FileType.THREE_MF
        ),
    ),
    DerivativeGroup(
        definition=JobKind.DERIVATIVES_TOOLPATH,
        recipes={DerivativeKind.TOOLPATH: TOOLPATH_RECIPE},
        label="Toolpath previews",
        applies=lambda: and_(
            _real(),
            col(File.file_type) == FileType.GCODE,
            or_(
                *(
                    func.lower(File.original_filename).like(f"%{suffix}")
                    for suffix in BINARY_GCODE_SUFFIXES
                )
            ),
        ),
        applies_to=lambda file: (
            file.sha256 != SENTINEL_FILE_HASH and _is_binary_gcode(file)
        ),
    ),
)
_BY_DEFINITION = {candidate.definition: candidate for candidate in GROUPS}


def group(definition: JobKind) -> DerivativeGroup:
    """The producer group behind ``definition``; only derivative kinds have one."""
    try:
        return _BY_DEFINITION[definition]
    except KeyError:
        raise LookupError(f"not_a_derivative_definition:{definition.value}") from None


def is_derivative(definition: JobKind) -> bool:
    return definition in _BY_DEFINITION


def groups_for(file: File) -> list[DerivativeGroup]:
    return [candidate for candidate in GROUPS if candidate.applies_to(file)]


def recipes_for(file: File) -> dict[DerivativeKind, int]:
    """Every kind that applies to ``file``, at its current recipe version."""
    recipes: dict[DerivativeKind, int] = {}
    for candidate in groups_for(file):
        recipes.update(candidate.recipes_for(file.file_type))
    return recipes


def definitions_for_kind(kind: DerivativeKind) -> list[JobKind]:
    """Every group deriving ``kind``; each kind has at least one."""
    return [candidate.definition for candidate in GROUPS if kind in candidate.kinds]


def all_definitions() -> tuple[JobKind, ...]:
    return tuple(_BY_DEFINITION)


def subject_key(file_id: int) -> str:
    return f"file/{file_id}"


def file_id_of(subject: str) -> int:
    prefix, _, value = subject.partition("/")
    if prefix != "file" or not value.isdigit():
        raise ValueError(f"not_a_derivative_subject:{subject}")
    return int(value)
