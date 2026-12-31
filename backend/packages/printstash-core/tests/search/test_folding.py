"""One word has one folded form, and evidence still points at the stored text."""

import pytest

from printstash_core.search.folding import fold, fold_with_offsets


class TestFold:
    @pytest.mark.parametrize(
        "spelling",
        ["Calibración", "Calibracio\u0301n", "CALIBRACIÓN", "calibracion"],
        ids=["composed", "decomposed", "uppercase", "unaccented"],
    )
    def test_reads_every_spelling_as_one(self, spelling: str) -> None:
        assert fold(spelling) == "calibracion"

    def test_reads_every_apostrophe_as_one(self) -> None:
        assert fold("Can’t") == fold("can't")

    @pytest.mark.parametrize("letter", ["が", "한", "工"])
    def test_keeps_the_letters_of_other_scripts(self, letter: str) -> None:
        assert fold(letter) == letter


class TestFoldWithOffsets:
    def test_points_each_character_at_its_original(self) -> None:
        text = "Calibracio\u0301n fina"

        folded, offsets = fold_with_offsets(text)

        assert folded == fold(text)
        assert text[offsets[folded.index("fina")] :] == "fina"
