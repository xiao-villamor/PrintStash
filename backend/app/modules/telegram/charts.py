"""Draw the figures and charts of the statistics as one picture."""

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from app.modules.telegram.drawing import (
    GRID,
    INSIDE,
    MARGIN,
    QUIET,
    TILE,
    WIDTH,
    Canvas,
    Paint,
    Weight,
    encoded,
    fitted,
    heading,
    lines,
    measured,
)


@dataclass(frozen=True)
class Tile:
    label: str
    value: str


@dataclass(frozen=True)
class Key:
    """What one colour of a chart stands for."""

    paint: Paint
    name: str


@dataclass(frozen=True)
class Column:
    """One bucket of time: its label and its parts, from the bottom up."""

    label: str
    parts: Sequence[float]


@dataclass(frozen=True)
class Columns:
    title: str
    keys: Sequence[Key]
    columns: Sequence[Column]
    reading: Callable[[float], str]
    whole: bool = False


@dataclass(frozen=True)
class Bar:
    """One name of a ranking, its parts and the number at its end."""

    name: str
    parts: Sequence[float]
    reading: str


@dataclass(frozen=True)
class Bars:
    title: str
    keys: Sequence[Key]
    bars: Sequence[Bar]


@dataclass(frozen=True)
class Note:
    """A sentence where a chart would have nothing to draw."""

    text: str


@dataclass(frozen=True)
class Picture:
    title: str
    aside: str
    tiles: Sequence[Tile]
    charts: Sequence[Columns | Bars | Note]


def ticks(top: float, *, whole: bool, count: int = 4) -> list[float]:
    """Round steps from zero to at least ``top``, as the web's charts have."""
    if top <= 0:
        return [0, 1]
    rough = top / count
    power = 10 ** math.floor(math.log10(rough))
    step = next(each * power for each in (1, 2, 2.5, 5, 10) if each * power >= rough)
    if whole:
        step = max(1, math.ceil(step))
    return [step * n for n in range(math.ceil(round(top / step, 9)) + 1)]


_HEAD = 110
_TILES = 148
_GAP = 40
_TITLE = 60
_KEYS = 56
_KEY = 34
_PLOT = 360
_LABELS = 56
_AXIS = 32
_ROW = 84
_NOTE_LINE = 48


def _height(chart: Columns | Bars | Note) -> int:
    match chart:
        case Note():
            return 72 + _NOTE_LINE * len(lines(chart.text, INSIDE, 32))
        case Columns():
            return _TITLE + _keys_height(chart.keys) + _PLOT + _LABELS
        case Bars():
            return _TITLE + _keys_height(chart.keys) + _ROW * len(chart.bars)


def _keys_height(keys: Sequence[Key]) -> int:
    return _KEYS if len(keys) > 1 else 0


def _key_width(key: Key, size: int) -> float:
    return 36 + measured(key.name, size) + 32


def _draw_tiles(canvas: Canvas, top: float, tiles: Sequence[Tile]) -> None:
    gap = 16
    width = (INSIDE - gap * (len(tiles) - 1)) / len(tiles)
    room = width - 40
    size = 48
    while size > 28 and any(
        measured(tile.value, size, Weight.STRONG) > room for tile in tiles
    ):
        size -= 2
    small = 32
    while small > 22 and any(measured(tile.label, small) > room for tile in tiles):
        small -= 1
    for number, tile in enumerate(tiles):
        left = MARGIN + number * (width + gap)
        canvas.box(left, top, left + width, top + _TILES, TILE, radius=20)
        label = fitted(tile.label, room, small)
        canvas.text(left + 20, top + 42, label, small, colour=QUIET)
        value = fitted(tile.value, room, size, Weight.STRONG)
        canvas.text(left + 20, top + 98, value, size, weight=Weight.STRONG)


def _draw_title(canvas: Canvas, top: float, title: str, keys: Sequence[Key]) -> float:
    shown = fitted(title, INSIDE, 32, Weight.STRONG)
    canvas.text(MARGIN, top + 22, shown, 32, weight=Weight.STRONG)
    top += _TITLE
    if len(keys) > 1:
        x, size = float(MARGIN), _KEY
        while size > 24 and sum(_key_width(key, size) for key in keys) > INSIDE + 32:
            size -= 1
        for key in keys:
            canvas.box(x, top + 4, x + 24, top + 28, key.paint.value, radius=6)
            canvas.text(x + 36, top + 16, key.name, size, colour=QUIET)
            x += _key_width(key, size)
        top += _KEYS
    return top


def _draw_columns(canvas: Canvas, top: float, chart: Columns) -> None:
    top = _draw_title(canvas, top, chart.title, chart.keys)
    tallest = max(sum(column.parts) for column in chart.columns)
    steps = ticks(tallest, whole=chart.whole)
    written = [chart.reading(step) for step in steps]
    gutter = max(measured(each, _AXIS) for each in written) + 20
    left, right = MARGIN + gutter, WIDTH - MARGIN
    ceiling, floor = top + 14, top + _PLOT
    share = (floor - ceiling) / steps[-1]
    for step, label in zip(steps, written, strict=True):
        y = floor - step * share
        canvas.box(left, y - 1, right, y + 1, GRID)
        canvas.text(left - 20, y, label, _AXIS, colour=QUIET, anchor="rm")
    band = (right - left) / len(chart.columns)
    width = min(band * 0.72, 72)
    longest = max(measured(column.label, _AXIS) for column in chart.columns)
    every = max(1, math.ceil((longest + 24) / band))
    last = len(chart.columns) - 1
    for number, column in enumerate(chart.columns):
        middle = left + band * (number + 0.5)
        bottom = floor - 1.0
        drawn = [at for at, part in enumerate(column.parts) if part > 0]
        for at in drawn:
            height = max(column.parts[at] * share, 4)
            ends = at == drawn[-1]
            canvas.box(
                middle - width / 2,
                bottom - height + (0 if ends else 3),
                middle + width / 2,
                bottom,
                chart.keys[at].paint.value,
                radius=8 if ends else 0,
                corners=(True, True, False, False),
            )
            bottom -= height
        if (last - number) % every == 0:
            half = measured(column.label, _AXIS) / 2
            at_x = min(max(middle, MARGIN + half), WIDTH - MARGIN - half)
            canvas.text(
                at_x, floor + 34, column.label, _AXIS, colour=QUIET, anchor="mm"
            )


def _draw_bars(canvas: Canvas, top: float, chart: Bars) -> None:
    top = _draw_title(canvas, top, chart.title, chart.keys)
    longest = max(sum(bar.parts) for bar in chart.bars)
    for bar in chart.bars:
        room = INSIDE - measured(bar.reading, 30, Weight.STRONG) - 32
        canvas.text(MARGIN, top + 20, fitted(bar.name, room, 30), 30)
        canvas.text(
            WIDTH - MARGIN,
            top + 20,
            bar.reading,
            30,
            weight=Weight.STRONG,
            anchor="rm",
        )
        canvas.box(MARGIN, top + 46, WIDTH - MARGIN, top + 64, TILE, radius=6)
        left = float(MARGIN)
        drawn = [at for at, part in enumerate(bar.parts) if part > 0]
        for at in drawn:
            width = max(bar.parts[at] / longest * INSIDE, 4)
            ends = at == drawn[-1]
            canvas.box(
                left,
                top + 46,
                left + width - (0 if ends else 3),
                top + 64,
                chart.keys[at].paint.value,
                radius=6 if ends else 0,
                corners=(False, True, True, False),
            )
            left += width
        top += _ROW


def draw(picture: Picture) -> bytes:
    """The picture as a JPEG."""
    heights = [_height(chart) for chart in picture.charts]
    height = _HEAD + (_TILES if picture.tiles else 0) + 24
    height += sum(each + _GAP for each in heights)
    canvas = Canvas(height)
    heading(canvas, picture.title, picture.aside)
    top = float(_HEAD)
    if picture.tiles:
        _draw_tiles(canvas, top, picture.tiles)
        top += _TILES
    for chart, each in zip(picture.charts, heights, strict=True):
        top += _GAP
        match chart:
            case Note():
                for number, line in enumerate(lines(chart.text, INSIDE, 32)):
                    middle = top + 36 + number * _NOTE_LINE
                    canvas.text(MARGIN, middle, line, 32, colour=QUIET)
            case Columns():
                _draw_columns(canvas, top, chart)
            case Bars():
                _draw_bars(canvas, top, chart)
        top += each
    return encoded(canvas)
