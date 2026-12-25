"""The manifest shapes refuse an archive that contradicts itself.

A manifest comes from another machine. A part option without one target, a duplicate
id or a reference to a Model the archive does not carry would otherwise reach the
database as rows that point nowhere. Each shape refuses its own contradiction.
"""

from __future__ import annotations

import pytest

from app.db.models import FileType
from app.modules.ingestion.library_transfer.manifest import (
    FORMAT,
    PortableArtifact,
    PortableManifest,
    PortableModel,
    PortableMultipartPart,
    PortablePartGroup,
    PortablePartOption,
)


class TestPortableArtifact:
    ARTIFACT = {
        "entry": "blobs/part",
        "original_filename": "part",
        "version": 1,
        "size_bytes": 1,
        "sha256": "a" * 64,
    }

    @pytest.mark.parametrize("file_type", FileType)
    def test_reads_every_file_type_the_library_stores(
        self, file_type: FileType
    ) -> None:
        artifact = PortableArtifact(**self.ARTIFACT, file_type=file_type.value)

        assert artifact.model_dump(mode="json")["file_type"] == file_type.value

    @pytest.mark.parametrize("file_type", ["exe", "STL", "", 1, None])
    def test_refuses_an_unknown_file_type(self, file_type: object) -> None:
        with pytest.raises(ValueError, match="file_type"):
            PortableArtifact(**self.ARTIFACT, file_type=file_type)


class TestPortableManifest:
    def test_rejects_a_part_option_without_a_target(self) -> None:
        with pytest.raises(ValueError, match="part option requires exactly one target"):
            PortablePartOption(name="Handle")

    def test_rejects_a_part_option_with_two_targets(self) -> None:
        with pytest.raises(ValueError, match="part option requires exactly one target"):
            PortablePartOption(name="Handle", model_source_id=1, artifact_source_id=2)

    def test_rejects_a_part_group_without_one_default(self) -> None:
        option = {"model_source_id": 1, "name": "Handle"}

        with pytest.raises(ValueError, match="part group requires exactly one default"):
            PortablePartGroup(
                name="Handle", options=[option, {**option, "name": "Lid"}]
            )

    def test_rejects_duplicate_part_group_targets(self) -> None:
        option = {"model_source_id": 1, "name": "Handle", "is_default": True}

        with pytest.raises(ValueError, match="part group targets must be unique"):
            PortablePartGroup(
                name="Handle",
                options=[option, {**option, "name": "Alternate", "is_default": False}],
            )

    def test_rejects_duplicate_part_option_names(self) -> None:
        with pytest.raises(ValueError, match="part option names must be unique"):
            PortablePartGroup(
                name="Handle",
                options=[
                    {
                        "model_source_id": 1,
                        "name": "Standard",
                        "is_default": True,
                    },
                    {"model_source_id": 2, "name": " standard "},
                ],
            )

    def test_rejects_duplicate_model_artifact_choices(self) -> None:
        artifact = {
            "source_id": 2,
            "entry": "blobs/model/1.stl",
            "original_filename": "part.stl",
            "file_type": "stl",
            "version": 1,
            "size_bytes": 0,
            "sha256": "a" * 64,
        }

        with pytest.raises(
            ValueError, match="part options must reference unique model artifacts"
        ):
            PortableModel(
                source_id=1,
                name="Model",
                hash="b" * 64,
                artifacts=[artifact],
                part_groups=[
                    {
                        "name": "Size",
                        "options": [
                            {
                                "artifact_source_id": 2,
                                "name": "Small",
                                "is_default": True,
                            },
                        ],
                    },
                    {
                        "name": "Second size",
                        "options": [
                            {
                                "artifact_source_id": 2,
                                "name": "Large",
                                "is_default": True,
                            }
                        ],
                    },
                ],
            )

    def test_rejects_duplicate_portable_model_part_names(self) -> None:
        option = {"model_source_id": 1, "name": "Standard", "is_default": True}

        with pytest.raises(ValueError, match="part group names must be unique"):
            PortableModel(
                source_id=1,
                name="Model",
                hash="b" * 64,
                part_groups=[
                    {"name": "Size", "options": [option]},
                    {"name": " size ", "options": [option]},
                ],
            )

    def test_rejects_a_multipart_part_without_choices(self) -> None:
        with pytest.raises(ValueError, match="multipart part requires choices"):
            PortableMultipartPart(name="Handle")

    def test_rejects_a_multipart_part_with_two_choice_shapes(self) -> None:
        with pytest.raises(
            ValueError, match="multipart part has multiple choice shapes"
        ):
            PortableMultipartPart(
                name="Handle",
                model_source_ids=[1],
                choices=[{"model_source_id": 1}],
            )

    def test_rejects_duplicate_multipart_part_models(self) -> None:
        with pytest.raises(ValueError, match="multipart part models must be unique"):
            PortableMultipartPart(name="Handle", model_source_ids=[1, 1])

    def test_rejects_duplicate_multipart_model_ids(self) -> None:
        with pytest.raises(ValueError, match="duplicate model source_id"):
            PortableManifest(
                format=FORMAT,
                models=[
                    {"source_id": 1, "name": "A", "hash": "a" * 64},
                    {"source_id": 1, "name": "B", "hash": "b" * 64},
                ],
            )

    def test_rejects_duplicate_multipart_artifact_ids(self) -> None:
        artifact = {
            "source_id": 4,
            "entry": "blobs/model/1.stl",
            "original_filename": "part.stl",
            "file_type": "stl",
            "version": 1,
            "size_bytes": 0,
            "sha256": "a" * 64,
        }
        model = {
            "source_id": 1,
            "name": "A",
            "hash": "b" * 64,
            "artifacts": [artifact],
        }

        with pytest.raises(ValueError, match="duplicate artifact source_id"):
            PortableManifest(
                format=FORMAT,
                models=[model, {**model, "source_id": 2, "hash": "c" * 64}],
            )

    def test_rejects_a_multipart_reference_to_an_unknown_model(self) -> None:
        with pytest.raises(
            ValueError, match="multipart models must reference archive models once"
        ):
            PortableManifest(
                format=FORMAT,
                models=[{"source_id": 1, "name": "A", "hash": "a" * 64}],
                multipart_models=[
                    {
                        "source_id": 5,
                        "name": "Assembly",
                        "slug": "assembly",
                        "parts": [
                            {"name": "Handle", "model_source_ids": [99]},
                        ],
                    }
                ],
            )

    def test_rejects_a_multipart_cover_outside_its_choices(self) -> None:
        with pytest.raises(
            ValueError, match="multipart cover must reference an archive choice"
        ):
            PortableManifest(
                format=FORMAT,
                models=[
                    {"source_id": 1, "name": "Base", "hash": "a" * 64},
                    {"source_id": 2, "name": "Other", "hash": "b" * 64},
                ],
                multipart_models=[
                    {
                        "source_id": 5,
                        "name": "Assembly",
                        "slug": "assembly",
                        "cover_model_source_id": 2,
                        "parts": [{"name": "Base", "model_source_ids": [1]}],
                    }
                ],
            )

    def test_rejects_an_explicit_choice_for_an_unknown_model(self) -> None:
        with pytest.raises(
            ValueError, match="multipart models must reference archive models once"
        ):
            PortableManifest(
                format=FORMAT,
                models=[{"source_id": 1, "name": "A", "hash": "a" * 64}],
                multipart_models=[
                    {
                        "source_id": 5,
                        "name": "Assembly",
                        "slug": "assembly",
                        "parts": [
                            {
                                "name": "Handle",
                                "choices": [{"model_source_id": 99}],
                            }
                        ],
                    }
                ],
            )

    def test_rejects_a_legacy_model_option_to_an_unknown_model(self) -> None:
        with pytest.raises(
            ValueError, match="part options must reference unique archive models"
        ):
            PortableManifest(
                format=FORMAT,
                models=[
                    {
                        "source_id": 1,
                        "name": "A",
                        "hash": "a" * 64,
                        "part_groups": [
                            {
                                "name": "Handle",
                                "options": [
                                    {
                                        "model_source_id": 99,
                                        "name": "Missing",
                                        "is_default": True,
                                    }
                                ],
                            }
                        ],
                    }
                ],
            )

    def test_accepts_legacy_multipart_model_choices(self) -> None:
        manifest = PortableManifest(
            format=FORMAT,
            models=[{"source_id": 1, "name": "A", "hash": "a" * 64}],
            multipart_models=[
                {
                    "source_id": 5,
                    "name": "Assembly",
                    "slug": "assembly",
                    "parts": [{"name": "Handle", "model_source_ids": [1]}],
                }
            ],
        )

        assert manifest.multipart_models[0].parts[0].model_source_ids == [1]

    def test_rejects_a_multipart_choice_for_an_unknown_artifact(self) -> None:
        with pytest.raises(
            ValueError, match="multipart choices must reference archive artifacts"
        ):
            PortableManifest(
                format=FORMAT,
                models=[{"source_id": 1, "name": "A", "hash": "a" * 64}],
                multipart_models=[
                    {
                        "source_id": 5,
                        "name": "Assembly",
                        "slug": "assembly",
                        "parts": [
                            {
                                "name": "Handle",
                                "choices": [
                                    {"model_source_id": 1, "artifact_source_id": 9}
                                ],
                            }
                        ],
                    }
                ],
            )

    def test_rejects_duplicate_multipart_composition_ids(self) -> None:
        aggregate = {
            "source_id": 5,
            "name": "Assembly",
            "slug": "assembly",
        }

        with pytest.raises(ValueError, match="duplicate multipart source_id"):
            PortableManifest(
                format=FORMAT,
                models=[],
                multipart_models=[aggregate, dict(aggregate)],
            )

    def test_rejects_duplicate_multipart_choices(self) -> None:
        with pytest.raises(
            ValueError, match="multipart models must reference archive choices once"
        ):
            PortableManifest(
                format=FORMAT,
                models=[{"source_id": 1, "name": "A", "hash": "a" * 64}],
                multipart_models=[
                    {
                        "source_id": 5,
                        "name": "Assembly",
                        "slug": "assembly",
                        "parts": [
                            {
                                "name": "Handle",
                                "choices": [
                                    {"model_source_id": 1},
                                    {"model_source_id": 1},
                                ],
                            },
                        ],
                    }
                ],
            )


class TestPortableDesignHistory:
    MODEL = {"source_id": 1, "name": "Bracket", "hash": "e" * 64}
    ARTIFACT = {
        "entry": "files/part.stl",
        "original_filename": "part.stl",
        "file_type": FileType.STL,
        "version": 1,
        "size_bytes": 1,
        "sha256": "a" * 64,
    }
    HISTORY = [{"source_id": 10, "number": 1}]

    def test_preserves_archive_order(self) -> None:
        history = [
            {"source_id": 20, "number": 7, "parent_source_ids": [30, 10]},
            {"source_id": 30, "number": 1},
            {"source_id": 10, "number": 3, "parent_source_ids": [30]},
        ]

        model = PortableModel.model_validate(
            self.MODEL
            | {
                "design_versions": history,
                "active_design_version_source_id": 10,
                "artifacts": [self.ARTIFACT | {"design_version_source_id": 20}],
            }
        )

        assert model.model_dump(exclude_unset=True)["design_versions"] == history

    @pytest.mark.parametrize(
        "history", [None, [], HISTORY], ids=["legacy", "empty", "single"]
    )
    def test_accepts_minimal_history(self, history: list[dict] | None) -> None:
        model = PortableModel.model_validate(self.MODEL | {"design_versions": history})

        assert model.model_dump(exclude_unset=True)["design_versions"] == history

    @pytest.mark.parametrize(
        ("history", "message"),
        [
            pytest.param(
                [
                    {"source_id": 1, "number": 1, "parent_source_ids": [2]},
                    {"source_id": 2, "number": 2},
                ],
                "design version parents must be earlier versions",
                id="later-parent",
            ),
            pytest.param(
                [{"source_id": 1, "number": 1, "parent_source_ids": [1]}],
                "design version parents must be earlier versions",
                id="self-parent",
            ),
            pytest.param(
                [{"source_id": 1, "number": 1, "parent_source_ids": [2, 2]}],
                "design version parents must be unique",
                id="duplicate-parent-before-missing-parent",
            ),
            pytest.param(
                [
                    {"source_id": 1, "number": 3},
                    {"source_id": 2, "number": 1},
                    {"source_id": 3, "number": 3, "parent_source_ids": [9]},
                ],
                "design versions must be unique",
                id="duplicate-number-before-missing-parent",
            ),
            pytest.param(
                [
                    {"source_id": 1, "number": 1},
                    {"source_id": 2, "number": 2},
                    {"source_id": 1, "number": 3},
                ],
                "design versions must be unique",
                id="nonadjacent-duplicate-id",
            ),
            pytest.param(
                [
                    {"source_id": 1, "number": 2},
                    {"source_id": 1, "number": 1, "source_hashes": ["bad"]},
                ],
                "design version source hash invalid",
                id="earlier-hash-before-duplicate-id",
            ),
        ],
    )
    def test_reports_first_invalid_version(
        self, history: list[dict], message: str
    ) -> None:
        with pytest.raises(ValueError, match=message):
            PortableModel.model_validate(self.MODEL | {"design_versions": history})

    @pytest.mark.parametrize(
        ("history", "artifacts", "message"),
        [
            pytest.param(
                None, [], "design versions are referenced but not listed", id="legacy"
            ),
            pytest.param(
                HISTORY,
                [ARTIFACT, ARTIFACT | {"design_version_source_id": 1}],
                "artifacts reference an unlisted design version",
                id="unknown-artifact-version",
            ),
            pytest.param(
                [],
                [ARTIFACT],
                "artifacts must name their design version",
                id="missing-version",
            ),
            pytest.param(
                HISTORY,
                [ARTIFACT | {"design_version_source_id": 10}],
                "active design version is not listed",
                id="unknown-active-version",
            ),
        ],
    )
    def test_reports_first_invalid_reference(
        self, history: list[dict] | None, artifacts: list[dict], message: str
    ) -> None:
        with pytest.raises(ValueError, match=message):
            PortableModel.model_validate(
                self.MODEL
                | {
                    "design_versions": history,
                    "artifacts": artifacts,
                    "active_design_version_source_id": 1,
                }
            )
