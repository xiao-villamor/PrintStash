"""How much filament a toolpath has fed by the layer a print stopped on.

The answer is charged to a real spool, so each way a slicer writes extrusion
and layers must give the same share, and a toolpath that cannot tell must give
none instead of a guess.
"""

import pytest

from printstash_core.gcode.layer_shares import shares_fed_by_layers

BAMBU = b"""M83
T0
; CHANGE_LAYER
; layer num/total_layer_count: 1/4
G1 X10 E1
; CHANGE_LAYER
; layer num/total_layer_count: 2/4
G1 X10 E1
; CHANGE_LAYER
; layer num/total_layer_count: 3/4
G1 X10 E1
; CHANGE_LAYER
; layer num/total_layer_count: 4/4
G1 X10 E1
"""


class TestSharesFedByLayers:
    @pytest.mark.parametrize(
        ("layer", "share"), [(1, 0.25), (2, 0.5), (3, 0.75), (4, 1.0)]
    )
    def test_counts_a_layer_as_complete(self, layer: int, share: float) -> None:
        assert shares_fed_by_layers([BAMBU], [layer]).get(layer) == {
            0: pytest.approx(share)
        }

    def test_answers_for_several_layers_at_once(self) -> None:
        assert shares_fed_by_layers([BAMBU], [3, 1, 9]) == {
            1: {0: pytest.approx(0.25)},
            3: {0: pytest.approx(0.75)},
        }

    def test_reads_absolute_extrusion_across_a_reset(self) -> None:
        toolpath = (
            b"M82\n;LAYER_CHANGE\nG1 X1 E2\nG1 X2 E4\nG92 E0\n;LAYER_CHANGE\nG1 X1 E4\n"
        )

        assert shares_fed_by_layers([toolpath], [1]).get(1) == {0: pytest.approx(0.5)}

    def test_subtracts_a_retraction(self) -> None:
        toolpath = (
            b"M83\n;LAYER_CHANGE\nG1 X1 E3\nG1 E-1\n;LAYER_CHANGE\nG1 E1\nG1 X2 E1\n"
        )

        assert shares_fed_by_layers([toolpath], [1]).get(1) == {0: pytest.approx(0.5)}

    def test_reads_extrusion_on_an_arc(self) -> None:
        toolpath = b"M83\n;LAYER_CHANGE\nG3 X1 I1 J0 E.5\n;LAYER_CHANGE\nG2 X1 E1.5\n"

        assert shares_fed_by_layers([toolpath], [1]).get(1) == {0: pytest.approx(0.25)}

    def test_weighs_each_filament_on_its_own(self) -> None:
        toolpath = (
            b"M83\nT0\n;LAYER_CHANGE\nG1 X1 E1\nT1\nG1 X1 E1\n"
            b";LAYER_CHANGE\nT0\nG1 X1 E3\n"
        )

        assert shares_fed_by_layers([toolpath], [1]).get(1) == {
            0: pytest.approx(0.25),
            1: pytest.approx(1.0),
        }

    def test_a_filament_the_print_never_reached_has_fed_nothing(self) -> None:
        toolpath = b"M83\nT0\n;LAYER_CHANGE\nG1 X1 E1\n;LAYER_CHANGE\nT2\nG1 X1 E1\n"

        assert shares_fed_by_layers([toolpath], [1]).get(1) == {0: 1.0, 2: 0.0}

    def test_ignores_the_unload_tools_of_a_bambu_macro(self) -> None:
        toolpath = b"M83\nT1\n;LAYER_CHANGE\nG1 X1 E1\nT255\nT1000\nG1 X1 E1\n"

        assert shares_fed_by_layers([toolpath], [1]).get(1) == {1: 1.0}

    def test_ignores_extrusion_written_in_a_comment(self) -> None:
        toolpath = b"M83\n;LAYER_CHANGE\nG1 X1 E1\n;LAYER_CHANGE\nG1 X1 ; was E9\n"

        assert shares_fed_by_layers([toolpath], [1]).get(1) == {0: 1.0}

    def test_reads_lines_split_between_chunks(self) -> None:
        chunks = [BAMBU[index : index + 7] for index in range(0, len(BAMBU), 7)]

        assert shares_fed_by_layers(chunks, [2]).get(2) == shares_fed_by_layers(
            [BAMBU], [2]
        ).get(2)

    def test_reads_a_last_line_without_an_end(self) -> None:
        toolpath = b"M83\n;LAYER_CHANGE\nG1 X1 E1\n;LAYER_CHANGE\nG1 X1 E1"

        assert shares_fed_by_layers([toolpath], [1]).get(1) == {0: pytest.approx(0.5)}

    def test_says_nothing_without_layer_marks(self) -> None:
        assert shares_fed_by_layers([b"M83\nG1 X1 E1\n"], [1]) == {}

    def test_says_nothing_about_a_layer_past_the_end(self) -> None:
        assert shares_fed_by_layers([BAMBU], [5]) == {}

    def test_refuses_a_line_that_never_ends(self) -> None:
        with pytest.raises(ValueError, match="gcode_line_too_long"):
            shares_fed_by_layers([b"G1 " + b"X" * 70_000], [1]).get(1)
