"""Copies never overlap or leave the bed, whatever is asked for."""

from __future__ import annotations

import random
from collections import Counter

import pytest

from app.modules.library.multipart_export.layout import (
    Bed,
    Footprint,
    Layout,
    arrange,
)

TOLERANCE_MM = 0.001


def _boxes(layout: Layout, items: list[tuple[Footprint, int]]):
    """Each bed's copies as (left, front, right, back)."""
    beds = []
    for placements in layout.beds:
        boxes = []
        for placement in placements:
            size = items[placement.item][0]
            width, depth = (
                (size.depth_mm, size.width_mm)
                if placement.turned
                else (size.width_mm, size.depth_mm)
            )
            boxes.append(
                (
                    placement.x_mm,
                    placement.y_mm,
                    placement.x_mm + width,
                    placement.y_mm + depth,
                )
            )
        beds.append(boxes)
    return beds


def _placed(layout: Layout) -> Counter[int]:
    return Counter(placement.item for bed in layout.beds for placement in bed)


def _random_case(seed: int) -> tuple[list[tuple[Footprint, int]], Bed]:
    rng = random.Random(seed)
    bed = Bed(rng.uniform(80, 400), rng.uniform(80, 400), rng.choice([0, 0.4, 4, 11.3]))
    items = [
        (Footprint(rng.uniform(0, 160), rng.uniform(0, 160)), rng.randint(1, 6))
        for _ in range(rng.randint(1, 25))
    ]
    return items, bed


RANDOM_CASES = [pytest.param(seed, id=f"seed-{seed}") for seed in range(60)]


@pytest.mark.parametrize("seed", RANDOM_CASES)
class TestArrangeProperties:
    def test_every_copy_stays_inside_the_bed(self, seed):
        items, bed = _random_case(seed)

        for boxes in _boxes(arrange(items, bed), items):
            for left, front, right, back in boxes:
                assert left >= 0
                assert front >= 0
                assert right <= bed.width_mm + TOLERANCE_MM
                assert back <= bed.depth_mm + TOLERANCE_MM

    def test_copies_keep_the_spacing_between_them(self, seed):
        items, bed = _random_case(seed)
        gap = bed.spacing_mm - TOLERANCE_MM

        for boxes in _boxes(arrange(items, bed), items):
            for index, (left, front, right, back) in enumerate(boxes):
                for other in boxes[index + 1 :]:
                    assert (
                        other[0] - right >= gap
                        or left - other[2] >= gap
                        or other[1] - back >= gap
                        or front - other[3] >= gap
                    )

    def test_every_copy_is_placed_or_reported_too_large(self, seed):
        items, bed = _random_case(seed)

        layout = arrange(items, bed)

        assert _placed(layout) == Counter(
            {
                index: copies
                for index, (_, copies) in enumerate(items)
                if index not in layout.too_large
            }
        )

    def test_the_same_request_gives_the_same_layout(self, seed):
        items, bed = _random_case(seed)

        assert arrange(items, bed) == arrange(list(items), bed)


class TestArrange:
    def test_a_part_as_large_as_the_bed_fits(self):
        layout = arrange([(Footprint(270, 270), 1)], Bed(270, 270, 4))

        assert len(layout.beds) == 1

    def test_float32_noise_does_not_push_a_part_off_the_bed(self):
        layout = arrange([(Footprint(270.00003, 270), 1)], Bed(270, 270, 4))

        assert layout.too_large == ()

    def test_a_part_longer_than_the_bed_is_wide_is_turned(self):
        layout = arrange([(Footprint(250, 90), 1)], Bed(100, 260, 4))

        ((placement,),) = layout.beds
        assert placement.turned

    def test_reports_a_part_larger_than_the_bed_either_way(self):
        layout = arrange(
            [(Footprint(20, 20), 1), (Footprint(300, 20), 2)], Bed(270, 270, 4)
        )

        assert layout.too_large == (1,)
        assert _placed(layout) == {0: 1}

    def test_nothing_that_fits_needs_no_bed(self):
        layout = arrange([(Footprint(300, 300), 1)], Bed(270, 270, 4))

        assert layout == Layout(beds=(), too_large=(0,))

    def test_what_does_not_fit_goes_to_another_bed(self):
        layout = arrange([(Footprint(100, 100), 5)], Bed(210, 210, 4))

        assert [len(bed) for bed in layout.beds] == [4, 1]

    def test_the_pieces_stand_in_the_middle_of_the_bed(self):
        layout = arrange([(Footprint(20, 40), 1)], Bed(100, 100, 4))

        ((placement,),) = layout.beds
        assert (placement.x_mm, placement.y_mm) == (40, 30)

    def test_the_requested_example_fits_one_bed(self):
        """32 parts on 270 x 270 mm at 4 mm (#1072)."""
        rng = random.Random(1072)
        items = [
            (Footprint(rng.uniform(15, 60), rng.uniform(15, 45)), 1) for _ in range(32)
        ]

        assert len(arrange(items, Bed(270, 270, 4)).beds) == 1

    @pytest.mark.parametrize(
        "size",
        [
            pytest.param((-1, 5), id="negative"),
            pytest.param((float("nan"), 5), id="not-a-number"),
            pytest.param((float("inf"), 5), id="infinite"),
        ],
    )
    def test_refuses_a_footprint_without_a_size(self, size):
        with pytest.raises(ValueError, match="finite"):
            Footprint(*size)

    @pytest.mark.parametrize(
        "bed",
        [
            pytest.param((0, 100, 4), id="no-width"),
            pytest.param((100, 0, 4), id="no-depth"),
            pytest.param((100, 100, -1), id="negative-spacing"),
        ],
    )
    def test_refuses_an_impossible_bed(self, bed):
        with pytest.raises(ValueError, match="positive"):
            Bed(*bed)
