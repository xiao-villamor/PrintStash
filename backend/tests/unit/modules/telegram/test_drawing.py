"""Pictures come out readable from any photo and any name, or do not come out."""

import io

import pytest
from PIL import Image

from app.modules.telegram import charts, drawing
from app.modules.telegram.charts import Bar, Bars, Column, Columns, Key, Note, Picture
from app.modules.telegram.drawing import Paint
from tests.factories import jpeg_bytes

NAMES = ["Voron", "W" * 200, "打印机", "プリンター", "Drucker ß", ""]


def _seen(content: bytes | None) -> Image.Image:
    assert content is not None
    image = Image.open(io.BytesIO(content))
    image.load()
    return image


class TestLabelled:
    @pytest.mark.parametrize("name", NAMES)
    def test_every_photo_of_a_collage_has_the_same_size(self, name: str) -> None:
        for size in ((640, 360), (300, 900)):
            photo = drawing.labelled(jpeg_bytes(size=size), name)
            assert _seen(photo).size == (800, 500)

    def test_the_name_is_in_the_lower_corner(self) -> None:
        photo = _seen(drawing.labelled(jpeg_bytes("white"), "Voron"))
        assert max(photo.getpixel((40, 440))) < 80
        assert min(photo.getpixel((40, 40))) > 200
        assert min(photo.getpixel((760, 440))) > 200


class TestWhole:
    @pytest.mark.parametrize(
        ("size", "shown"),
        [((640, 480), (640, 480)), ((2560, 1440), (1280, 720)), ((64, 48), (64, 48))],
    )
    def test_keeps_all_of_the_photo(
        self, size: tuple[int, int], shown: tuple[int, int]
    ) -> None:
        photo = drawing.whole(jpeg_bytes(size=size), "Voron")
        assert _seen(photo).size == shown


class TestUnreadable:
    @pytest.mark.parametrize("draw", [drawing.labelled, drawing.whole])
    @pytest.mark.parametrize(
        "content", [b"", b"<html>", jpeg_bytes()[:200]], ids=["empty", "html", "cut"]
    )
    def test_is_no_photo(self, draw, content: bytes) -> None:
        assert draw(content, "Voron") is None
        assert drawing.portrait(content) is None

    def test_one_too_large_to_open_is_left_out(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(drawing, "_LARGEST_PHOTO", 100)
        assert drawing.labelled(jpeg_bytes(), "Voron") is None


class TestPortrait:
    def test_a_clear_preview_gets_the_dark_card(self) -> None:
        kept = io.BytesIO()
        Image.new("RGBA", (400, 300), (0, 0, 0, 0)).save(kept, "PNG")
        photo = _seen(drawing.portrait(kept.getvalue()))
        assert photo.getpixel((10, 10)) == pytest.approx((38, 38, 38), abs=3)


class TestText:
    def test_is_cut_where_it_has_no_room(self) -> None:
        shown = drawing.fitted("A very long name of a print", 120, 30)
        assert shown.endswith("…") and drawing.measured(shown, 30) <= 120

    @pytest.mark.parametrize(
        "text", ["one two three four five", "统计数据正在准备中请稍后"]
    )
    def test_breaks_into_lines_that_fit(self, text: str) -> None:
        found = drawing.lines(text, 150, 32)
        assert len(found) > 1
        assert "".join(found).replace(" ", "") == text.replace(" ", "")
        assert all(drawing.measured(line, 32) <= 150 for line in found)


class TestTicks:
    @pytest.mark.parametrize(
        ("top", "whole", "steps"),
        [
            (0, True, [0, 1]),
            (1, True, [0, 1]),
            (3, True, [0, 1, 2, 3]),
            (7, True, [0, 2, 4, 6, 8]),
            (100, False, [0, 25, 50, 75, 100]),
            (0.4, False, [0, 0.1, 0.2, 0.3, 0.4]),
        ],
    )
    def test_are_round_steps_that_reach_the_top(
        self, top: float, whole: bool, steps: list[float]
    ) -> None:
        assert charts.ticks(top, whole=whole) == pytest.approx(steps)


class TestDraw:
    KEYS = [Key(paint, paint.name.title()) for paint in Paint]

    def _picture(self, chart: Columns | Bars | Note) -> Image.Image:
        return _seen(charts.draw(Picture("Title", "7 days", [], [chart])))

    @pytest.mark.parametrize("count", [1, 7, 30, 36])
    def test_columns_take_the_same_room_however_many(self, count: int) -> None:
        columns = [Column(f"{n}/12", [n, 1, 0]) for n in range(count)]
        chart = Columns("Prints", self.KEYS, columns, lambda value: f"{value:g}")
        picture = self._picture(chart)
        assert (picture.width, picture.height) == (900, 670)

    def test_nothing_printed_is_an_empty_chart(self) -> None:
        chart = Columns("Prints", self.KEYS[:1], [Column("1", [0])], str)
        assert self._picture(chart).width == 900

    @pytest.mark.parametrize("name", NAMES)
    def test_a_ranking_takes_any_name(self, name: str) -> None:
        bars = [Bar(name, [3, 0, 1], "4"), Bar(name, [0, 0, 0.001], "0")]
        assert self._picture(Bars("By printer", self.KEYS, bars)).width == 900

    def test_a_long_note_makes_the_picture_taller(self) -> None:
        short, long = Note("Nothing."), Note("Nothing was printed. " * 12)
        assert self._picture(long).height > self._picture(short).height
