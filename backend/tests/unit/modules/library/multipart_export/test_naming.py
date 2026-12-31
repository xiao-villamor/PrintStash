"""Object and download names survive whatever a part or set is called."""

from __future__ import annotations

import pytest

from app.modules.library.multipart_export import naming


class TestObjectNames:
    def test_keeps_names_that_are_already_distinct(self):
        assert naming.object_names(["Base", "Tapa ñ 盖子"]) == ["Base", "Tapa ñ 盖子"]

    def test_numbers_a_repeated_name(self):
        assert naming.object_names(["Leg", "leg", "Leg"]) == [
            "Leg",
            "leg (2)",
            "Leg (3)",
        ]

    def test_a_number_never_collides_with_a_name_already_used(self):
        assert naming.object_names(["Leg", "Leg (2)", "Leg"]) == [
            "Leg",
            "Leg (2)",
            "Leg (3)",
        ]

    @pytest.mark.parametrize(
        ("name", "expected"),
        [
            pytest.param("a\nb\tc", "a b c", id="line-breaks"),
            pytest.param("a\x00b\x01c", "abc", id="control-characters"),
            pytest.param("a\ud800b\ufffe", "ab", id="not-characters"),
            pytest.param("\x00", "Part", id="nothing-left"),
        ],
    )
    def test_drops_what_xml_cannot_hold(self, name, expected):
        assert naming.object_names([name]) == [expected]


class TestLabel:
    """A partial file never carries the name of the whole set."""

    SET = {1: 3, 2: 1}

    @pytest.mark.parametrize(
        ("placed", "whole_set", "expected"),
        [
            pytest.param({1: 3, 2: 1}, SET, "Rocket", id="whole-set"),
            pytest.param({1: 3}, SET, "Rocket - 1 of 2 parts, 3 pieces", id="fewer"),
            pytest.param({2: 1}, SET, "Rocket - 1 of 2 parts, 1 piece", id="one-piece"),
            pytest.param({1: 2, 2: 1}, SET, "Rocket - 3 pieces", id="fewer-copies"),
            pytest.param({1: 6, 2: 2}, SET, "Rocket - 8 pieces", id="two-sets"),
            pytest.param({1: 3}, {}, "Rocket", id="recorded-before-quantities"),
        ],
    )
    def test_says_what_the_file_holds(self, placed, whole_set, expected):
        assert naming.label("Rocket", placed, whole_set) == expected

    def test_a_long_set_name_keeps_the_quantity(self):
        name = naming.filename(naming.label("x" * 255, {1: 1}, self.SET))

        assert name.endswith("x - 1 of 2 parts, 1 piece.3mf")
        assert len(name) == 124


class TestFilename:
    @pytest.mark.parametrize(
        ("name", "expected"),
        [
            pytest.param("Rocket", "Rocket.3mf", id="plain"),
            pytest.param("a/b\\c: d", "a b c d.3mf", id="path-characters"),
            pytest.param("...", "Export.3mf", id="nothing-left"),
            pytest.param("x" * 255, "x" * 120 + ".3mf", id="long"),
        ],
    )
    def test_names_the_download_after_the_set(self, name, expected):
        assert naming.filename(name) == expected
