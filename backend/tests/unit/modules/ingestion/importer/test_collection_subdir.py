"""An opened inner archive becomes a collection named after the archive."""

import pytest

from app.modules.ingestion.importer import archive_collection_name, collection_subdir


class TestCollectionSubdir:
    def test_names_an_opened_archive_folder_after_the_archive(self) -> None:
        assert (
            collection_subdir("parts/arm.rar/v2", frozenset({"parts/arm.rar"}))
            == "parts/arm/v2"
        )

    def test_names_every_opened_layer_after_its_archive(self) -> None:
        folders = frozenset({"kit.zip", "kit.zip/legs.tar.gz"})

        assert collection_subdir("kit.zip/legs.tar.gz/left", folders) == "kit/legs/left"

    def test_keeps_a_real_folder_that_looks_like_an_archive(self) -> None:
        assert (
            collection_subdir("renders.zip/front", frozenset()) == "renders.zip/front"
        )

    def test_keeps_the_archive_root_empty(self) -> None:
        assert collection_subdir("", frozenset({"parts/arm.rar"})) == ""


class TestArchiveCollectionName:
    @pytest.mark.parametrize(
        ("name", "expected"),
        [
            ("arm.rar", "arm"),
            ("pack.tar.gz", "pack"),
            ("folder/kit.7z", "kit"),
            (".zip", "import"),
        ],
    )
    def test_drops_the_whole_archive_suffix(self, name: str, expected: str) -> None:
        assert archive_collection_name(name) == expected
