"""The portable library manifest: what an archive says the library contains.

Owns the format versions and the strict shapes of ``manifest.json``. An archive
comes from another machine, so an unknown key is refused, and every reference
between Models, Artifacts, part groups and multipart compositions must resolve
inside the same manifest.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, model_validator
from pydantic import Field as PydanticField

from app.db.models import FileType

FORMAT = "printstash-library-v2"
LEGACY_FORMAT = "printstash-library-v1"
HEX_DIGITS = frozenset("0123456789abcdefABCDEF")


class PortableArtifact(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    source_id: int | None = None
    entry: str = PydanticField(min_length=1, max_length=1024)
    original_filename: str = PydanticField(min_length=1, max_length=255)
    file_type: FileType = PydanticField(strict=False)
    version: int = PydanticField(gt=0)
    size_bytes: int = PydanticField(ge=0)
    sha256: str = PydanticField(pattern=r"^[0-9a-fA-F]{64}$")
    revision_label: str | None = PydanticField(default=None, max_length=128)
    revision_status: (
        Literal["known_good", "needs_test", "failed", "archived"] | None
    ) = None
    revision_notes: str | None = None
    is_recommended: bool = False
    metadata: dict[str, Any] = PydanticField(default_factory=dict)
    tags: list[str] = PydanticField(default_factory=list)
    # The exported Design Version holding the Artifact; absent in archives
    # written before Design Versions existed.
    design_version_source_id: int | None = None


class PortableDesignVersion(BaseModel):
    """One exported Design Version; ancestry is carried by source ids."""

    model_config = ConfigDict(extra="forbid", strict=True)

    source_id: int
    number: int = PydanticField(gt=0)
    label: str | None = PydanticField(default=None, max_length=128)
    notes: str | None = PydanticField(default=None, max_length=4096)
    origin: Literal["created", "migrated"] = "created"
    archived: bool = False
    parent_source_ids: list[int] = PydanticField(default_factory=list, max_length=8)
    # Source digests the version owns, so a reimport recognises its geometry.
    source_hashes: list[str] = PydanticField(default_factory=list, max_length=64)


class PortablePartOption(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    artifact_source_id: int | None = None
    model_source_id: int | None = None
    name: str = PydanticField(min_length=1, max_length=255)
    is_default: bool = False

    @model_validator(mode="after")
    def exactly_one_target(self) -> "PortablePartOption":
        if (self.artifact_source_id is None) == (self.model_source_id is None):
            raise ValueError("part option requires exactly one target")
        return self


class PortablePartGroup(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    name: str = PydanticField(min_length=1, max_length=255)
    options: list[PortablePartOption] = PydanticField(min_length=1, max_length=100)

    @model_validator(mode="after")
    def valid_choices(self) -> "PortablePartGroup":
        if sum(option.is_default for option in self.options) != 1:
            raise ValueError("part group requires exactly one default")
        targets = [
            ("artifact", option.artifact_source_id)
            if option.artifact_source_id is not None
            else ("model", option.model_source_id)
            for option in self.options
        ]
        if len(targets) != len(set(targets)):
            raise ValueError("part group targets must be unique")
        names = [" ".join(option.name.split()).casefold() for option in self.options]
        if len(names) != len(set(names)):
            raise ValueError("part option names must be unique")
        return self


class PortableModel(BaseModel):
    """One Model with its Artifacts.

    ``part_groups`` is ``None`` in a manifest that predates part groups, which leaves
    existing groups alone. An empty list is a deliberate empty replacement.
    """

    model_config = ConfigDict(extra="forbid", strict=True)

    source_id: int
    name: str = PydanticField(min_length=1, max_length=255)
    slug: str | None = PydanticField(default=None, max_length=255)
    hash: str = PydanticField(pattern=r"^[0-9a-fA-F]{64}$")
    description: str | None = None
    source_url: str | None = PydanticField(default=None, max_length=2048)
    collection: str | None = PydanticField(default=None, max_length=512)
    collection_tags: list[str] = PydanticField(default_factory=list)
    tags: list[str] = PydanticField(default_factory=list)
    starred: bool = False
    artifacts: list[PortableArtifact] = PydanticField(default_factory=list)
    # None for an archive written before Design Versions existed: its
    # Artifacts become one version, as the upgrade migration does.
    design_versions: list[PortableDesignVersion] | None = None
    active_design_version_source_id: int | None = None
    part_groups: list[PortablePartGroup] | None = PydanticField(
        default=None, max_length=50
    )

    @model_validator(mode="after")
    def valid_design_history(self) -> "PortableModel":
        referenced = {
            artifact.design_version_source_id
            for artifact in self.artifacts
            if artifact.design_version_source_id is not None
        }
        if self.design_versions is None:
            if referenced or self.active_design_version_source_id is not None:
                raise ValueError("design versions are referenced but not listed")
            return self
        numbers: dict[int, int] = {}
        for version in sorted(self.design_versions, key=lambda row: row.number):
            if version.source_id in numbers or version.number in numbers.values():
                raise ValueError("design versions must be unique")
            if len(set(version.parent_source_ids)) != len(version.parent_source_ids):
                raise ValueError("design version parents must be unique")
            # Parents are earlier versions of the same Model, so the history
            # stays acyclic whatever order the archive lists it in.
            if any(parent not in numbers for parent in version.parent_source_ids):
                raise ValueError("design version parents must be earlier versions")
            for digest in version.source_hashes:
                if len(digest) != 64 or any(c not in HEX_DIGITS for c in digest):
                    raise ValueError("design version source hash invalid")
            numbers[version.source_id] = version.number
        if not referenced <= set(numbers):
            raise ValueError("artifacts reference an unlisted design version")
        if any(
            artifact.design_version_source_id is None for artifact in self.artifacts
        ):
            raise ValueError("artifacts must name their design version")
        if (
            self.active_design_version_source_id is not None
            and self.active_design_version_source_id not in numbers
        ):
            raise ValueError("active design version is not listed")
        return self

    @model_validator(mode="after")
    def valid_part_groups(self) -> "PortableModel":
        if self.part_groups is None:
            return self
        artifact_ids = {
            artifact.source_id
            for artifact in self.artifacts
            if artifact.source_id is not None
        }
        chosen_artifact_ids = [
            option.artifact_source_id
            for group in self.part_groups
            for option in group.options
            if option.artifact_source_id is not None
        ]
        if not set(chosen_artifact_ids) <= artifact_ids or len(
            chosen_artifact_ids
        ) != len(set(chosen_artifact_ids)):
            raise ValueError("part options must reference unique model artifacts")
        names = [" ".join(group.name.split()).casefold() for group in self.part_groups]
        if len(names) != len(set(names)):
            raise ValueError("part group names must be unique")
        return self


class PortableMultipartChoice(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    model_source_id: int
    artifact_source_id: int | None = None
    label: str | None = PydanticField(default=None, max_length=128)


class PortableMultipartPart(BaseModel):
    """One part of a multipart composition and the choices that can fill it.

    ``model_source_ids`` is the shape of the first standalone archives and is still
    read. Exports write ``choices``, so a choice pinned to one file survives a round
    trip.
    """

    model_config = ConfigDict(extra="forbid", strict=True)

    name: str = PydanticField(min_length=1, max_length=128)
    model_source_ids: list[int] | None = PydanticField(
        default=None, min_length=1, max_length=100
    )
    choices: list[PortableMultipartChoice] | None = PydanticField(
        default=None, min_length=1, max_length=100
    )

    @model_validator(mode="after")
    def valid_shape(self) -> "PortableMultipartPart":
        if self.model_source_ids is None and self.choices is None:
            raise ValueError("multipart part requires choices")
        if self.model_source_ids is not None and self.choices is not None:
            raise ValueError("multipart part has multiple choice shapes")
        if self.model_source_ids is not None and len(self.model_source_ids) != len(
            set(self.model_source_ids)
        ):
            raise ValueError("multipart part models must be unique")
        return self


class PortableMultipartModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    source_id: int
    name: str = PydanticField(min_length=1, max_length=255)
    slug: str = PydanticField(min_length=1, max_length=255)
    description: str | None = None
    collection: str | None = PydanticField(default=None, max_length=512)
    tags: list[str] = PydanticField(default_factory=list)
    starred: bool = False
    cover_image_url: str | None = PydanticField(
        default=None, max_length=2083, pattern=r"^https?://"
    )
    cover_model_source_id: int | None = None
    parts: list[PortableMultipartPart] = PydanticField(default_factory=list)

    @model_validator(mode="after")
    def valid_part_names(self) -> "PortableMultipartModel":
        names = [" ".join(part.name.split()).casefold() for part in self.parts]
        if any(not name for name in names) or len(names) != len(set(names)):
            raise ValueError("multipart part names must be unique")
        return self


class PortableManifest(BaseModel):
    """The whole ``manifest.json``.

    ``multipart_models`` is optional, so an archive from before standalone multipart
    Models stays readable.
    """

    model_config = ConfigDict(extra="forbid", strict=True)

    format: Literal["printstash-library-v1", "printstash-library-v2"]
    exported_at: str | None = None
    models: list[PortableModel]
    print_jobs: list[dict[str, Any]] = PydanticField(default_factory=list)
    saved_views: list[dict[str, Any]] = PydanticField(default_factory=list)
    multipart_models: list[PortableMultipartModel] = PydanticField(default_factory=list)

    @model_validator(mode="after")
    def unique_source_ids(self) -> "PortableManifest":
        model_ids = [model.source_id for model in self.models]
        if len(model_ids) != len(set(model_ids)):
            raise ValueError("duplicate model source_id")
        artifact_ids = [
            artifact.source_id
            for model in self.models
            for artifact in model.artifacts
            if artifact.source_id is not None
        ]
        if len(artifact_ids) != len(set(artifact_ids)):
            raise ValueError("duplicate artifact source_id")
        model_id_set = set(model_ids)
        chosen_model_ids = [
            option.model_source_id
            for model in self.models
            for group in model.part_groups or []
            for option in group.options
            if option.model_source_id is not None
        ]
        if not set(chosen_model_ids) <= model_id_set or len(chosen_model_ids) != len(
            set(chosen_model_ids)
        ):
            raise ValueError("part options must reference unique archive models")
        aggregate_ids = [row.source_id for row in self.multipart_models]
        if len(aggregate_ids) != len(set(aggregate_ids)):
            raise ValueError("duplicate multipart source_id")
        artifact_ids_by_model = {
            model.source_id: {
                artifact.source_id
                for artifact in model.artifacts
                if artifact.source_id is not None
            }
            for model in self.models
        }
        for aggregate in self.multipart_models:
            selected: list[tuple[int, int | None]] = []
            for part in aggregate.parts:
                if part.choices is not None:
                    for choice in part.choices:
                        if choice.model_source_id not in model_id_set:
                            raise ValueError(
                                "multipart models must reference archive models once"
                            )
                        if (
                            choice.artifact_source_id is not None
                            and choice.artifact_source_id
                            not in artifact_ids_by_model[choice.model_source_id]
                        ):
                            raise ValueError(
                                "multipart choices must reference archive artifacts"
                            )
                        selected.append(
                            (choice.model_source_id, choice.artifact_source_id)
                        )
                else:
                    assert part.model_source_ids is not None
                    if not set(part.model_source_ids) <= model_id_set:
                        raise ValueError(
                            "multipart models must reference archive models once"
                        )
                    selected.extend(
                        (model_id, None) for model_id in part.model_source_ids
                    )
            if len(selected) != len(set(selected)):
                raise ValueError("multipart models must reference archive choices once")
            if (
                aggregate.cover_model_source_id is not None
                and aggregate.cover_model_source_id
                not in {model_id for model_id, _artifact_id in selected}
            ):
                raise ValueError("multipart cover must reference an archive choice")
        return self
