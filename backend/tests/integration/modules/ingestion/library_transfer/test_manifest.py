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
    @pytest.mark.parametrize(
        "history",
        [
            # A parent that is not an earlier version would make a cycle.
            [
                {"source_id": 1, "number": 1, "parent_source_ids": [2]},
                {"source_id": 2, "number": 2, "parent_source_ids": []},
            ],
            [{"source_id": 1, "number": 1, "parent_source_ids": [1]}],
            [
                {"source_id": 1, "number": 1},
                {"source_id": 2, "number": 2, "parent_source_ids": [1, 1]},
            ],
            [{"source_id": 1, "number": 1}, {"source_id": 2, "number": 1}],
        ],
        ids=["later-parent", "self-parent", "duplicate-parent", "duplicate-number"],
    )
    def test_refuses_a_history_that_is_not_an_acyclic_graph(
        self, history: list[dict]
    ) -> None:
        portable = {
            "source_id": 1,
            "name": "Bracket",
            "slug": "bracket",
            "hash": "e" * 64,
        }
        PortableModel.model_validate(
            portable | {"design_versions": [{"source_id": 1, "number": 1}]}
        )

        with pytest.raises(ValueError, match="design version"):
            PortableModel.model_validate(portable | {"design_versions": history})
