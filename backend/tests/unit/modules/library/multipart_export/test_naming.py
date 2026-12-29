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


class TestFilename:
    @pytest.mark.parametrize(
        ("name", "number", "count", "expected"),
        [
            pytest.param("Rocket", 1, 1, "Rocket.3mf", id="one-bed"),
            pytest.param("Rocket", 2, 3, "Rocket 2 of 3.3mf", id="several-beds"),
            pytest.param("a/b\\c: d", 1, 1, "a b c d.3mf", id="path-characters"),
            pytest.param("...", 1, 1, "Export.3mf", id="nothing-left"),
            pytest.param("x" * 255, 1, 1, "x" * 120 + ".3mf", id="long"),
        ],
    )
    def test_names_the_download_after_the_set(self, name, number, count, expected):
        assert naming.filename(name, number, count) == expected
