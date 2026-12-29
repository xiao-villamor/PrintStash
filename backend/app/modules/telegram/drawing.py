"""Text and shapes for the pictures the bot sends, on the dark card of the web.

A phone shows a picture as wide as the chat, so everything is one column of large
text. Names, numbers and units arrive written.
"""

import asyncio
import io
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from enum import Enum
from functools import cache
from pathlib import Path
from typing import TypeVar

from PIL import Image, ImageDraw, ImageFont, ImageOps

WIDTH = 900
MARGIN = 40
INSIDE = WIDTH - 2 * MARGIN
_SMOOTH = 4
_ALL = (True, True, True, True)
_LARGEST_PHOTO = 40_000_000
_IN_COLLAGE = (800, 500)
_OPENED = (1280, 1280)
_PEN = ThreadPoolExecutor(max_workers=1, thread_name_prefix="telegram-drawing")
_T = TypeVar("_T")

SURFACE = "#171717"
TILE = "#262626"
GRID = "#404040"
INK = "#fafafa"
QUIET = "#a1a1a1"

_LATIN = Path(__file__).parent / "fonts" / "InterVariable.woff2"
_EAST_ASIAN = (
    Path("/usr/share/fonts/truetype/wqy/wqy-microhei.ttc"),
    Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
)
_FIRST_EAST_ASIAN = "\u2e80"


class Paint(Enum):
    """The colours of the web's charts on a dark card."""

    SERIES = "#4682b8"
    FAILED = "#ba6f51"
    CANCELLED = "#d4d4d4"


class Weight(Enum):
    REGULAR = 420
    STRONG = 620


@cache
def _file(path: Path, size: int, weight: Weight) -> ImageFont.FreeTypeFont:
    font = ImageFont.truetype(path, size)
    if path == _LATIN:
        optical = min(max(size, 14), 32)
        font.set_variation_by_axes([optical, weight.value])
    return font


def _font(text: str, size: int, weight: Weight) -> ImageFont.FreeTypeFont:
    path = _LATIN
    if any(letter >= _FIRST_EAST_ASIAN for letter in text):
        path = next((each for each in _EAST_ASIAN if each.exists()), _LATIN)
    return _file(path, size, weight)


@cache
def _disc(radius: int) -> Image.Image:
    """The mask of a circle. Only this small shape is drawn large to be smooth."""
    side = 2 * radius
    large = Image.new("L", (side * _SMOOTH, side * _SMOOTH))
    ImageDraw.Draw(large).ellipse(
        (0, 0, side * _SMOOTH - 1, side * _SMOOTH - 1), fill=255
    )
    return large.resize((side, side), Image.Resampling.BOX)


def _rounded(
    size: tuple[int, int], radius: int, corners: tuple[bool, bool, bool, bool]
) -> Image.Image:
    mask, disc = Image.new("L", size, 255), _disc(radius)
    across, down = size
    for is_round, at, part in zip(
        corners,
        (
            (0, 0),
            (across - radius, 0),
            (across - radius, down - radius),
            (0, down - radius),
        ),
        ((0, 0), (radius, 0), (radius, radius), (0, radius)),
        strict=True,
    ):
        if is_round:
            quarter = disc.crop((*part, part[0] + radius, part[1] + radius))
            mask.paste(quarter, at)
    return mask


async def drawn(work: Callable[[], _T]) -> _T:
    """Do the work of a picture away from the event loop, one picture at a time."""
    return await asyncio.get_running_loop().run_in_executor(_PEN, work)


class Canvas:
    """A picture drawn at its final size, so that it costs little to make."""

    def __init__(self, height: int) -> None:
        self.image = Image.new("RGB", (WIDTH, height), SURFACE)
        self._draw = ImageDraw.Draw(self.image)

    def box(
        self,
        left: float,
        top: float,
        right: float,
        bottom: float,
        colour: str,
        *,
        radius: int = 0,
        corners: tuple[bool, bool, bool, bool] = _ALL,
    ) -> None:
        """A filled box. ``corners`` are the round ones, clockwise from the top left."""
        x, y, end, floor = (round(each) for each in (left, top, right, bottom))
        size = (end - x, floor - y)
        if min(size) <= 0:
            return
        radius = min(radius, *(side // 2 for side in size))
        if radius == 0:
            self.image.paste(colour, (x, y, end, floor))
        else:
            self.image.paste(colour, (x, y), _rounded(size, radius, corners))

    def text(
        self,
        x: float,
        middle: float,
        text: str,
        size: int,
        *,
        colour: str = INK,
        weight: Weight = Weight.REGULAR,
        anchor: str = "lm",
    ) -> None:
        self._draw.text(
            (x, middle),
            text,
            font=_font(text, size, weight),
            fill=colour,
            anchor=anchor,
        )


def measured(text: str, size: int, weight: Weight = Weight.REGULAR) -> float:
    return _font(text, size, weight).getlength(text)


def fitted(text: str, room: float, size: int, weight: Weight = Weight.REGULAR) -> str:
    """``text`` cut with an ellipsis where it has no room left."""
    if measured(text, size, weight) <= room:
        return text
    kept = text
    while kept and measured(f"{kept}…", size, weight) > room:
        kept = kept[:-1]
    return f"{kept.rstrip()}…"


def lines(text: str, room: float, size: int) -> list[str]:
    """``text`` in lines, broken at spaces, or anywhere in a script without them."""
    lines = [""]
    for word in text.split(" ") if " " in text else text:
        joined = (
            f"{lines[-1]} {word}" if " " in text and lines[-1] else lines[-1] + word
        )
        if measured(joined, size) <= room or not lines[-1]:
            lines[-1] = joined
        else:
            lines.append(word)
    return lines


def _photo(content: bytes, within: tuple[int, int]) -> Image.Image | None:
    """A photo the right way up, or ``None`` when the bytes are not one."""
    try:
        with Image.open(io.BytesIO(content), formats=("JPEG", "PNG", "WEBP")) as photo:
            if photo.width * photo.height > _LARGEST_PHOTO:
                return None
            photo.draft("RGB", (max(within), max(within)))
            upright = ImageOps.exif_transpose(photo)
            if upright.mode != "RGB":
                clear = upright.convert("RGBA")
                upright = Image.new("RGB", clear.size, TILE)
                upright.paste(clear, mask=clear)
            return upright
    except OSError, SyntaxError, ValueError, Image.DecompressionBombError:
        return None


def _saved(picture: Image.Image) -> bytes:
    kept = io.BytesIO()
    picture.save(kept, "JPEG", quality=88)
    return kept.getvalue()


def portrait(content: bytes) -> bytes | None:
    """A preview of a part as a photo of its own, on the dark card."""
    size = (WIDTH, WIDTH * 3 // 4)
    photo = _photo(content, size)
    if photo is None:
        return None
    return _saved(ImageOps.fit(photo, size, Image.Resampling.BILINEAR))


def labelled(content: bytes, name: str) -> bytes | None:
    """The middle of a photo for a collage, with the name of what it shows."""
    photo = _photo(content, _IN_COLLAGE)
    if photo is None:
        return None
    return _named(ImageOps.fit(photo, _IN_COLLAGE, Image.Resampling.BILINEAR), name)


def whole(content: bytes, name: str) -> bytes | None:
    """All of a photo, to be opened large, with the name of what it shows."""
    photo = _photo(content, _OPENED)
    if photo is None:
        return None
    if photo.width > _OPENED[0] or photo.height > _OPENED[1]:
        photo = ImageOps.contain(photo, _OPENED, Image.Resampling.BILINEAR)
    return _named(photo, name)


def _named(picture: Image.Image, name: str) -> bytes:
    unit = picture.width / _IN_COLLAGE[0]
    size, high, edge = (max(1, round(each * unit)) for each in (34, 60, 16))
    room = picture.width - 2 * edge - high
    shown = fitted(name, room, size, Weight.STRONG)
    tag = (round(measured(shown, size, Weight.STRONG)) + high * 2 // 3, high)
    corner = (edge, picture.height - edge - high)
    picture.paste(SURFACE, corner, _rounded(tag, min(edge, high // 2), _ALL))
    ImageDraw.Draw(picture).text(
        (corner[0] + high // 3, corner[1] + high // 2),
        shown,
        font=_font(shown, size, Weight.STRONG),
        fill=INK,
        anchor="lm",
    )
    return _saved(picture)


def encoded(canvas: Canvas) -> bytes:
    kept = io.BytesIO()
    canvas.image.save(kept, "JPEG", quality=90, subsampling=0)
    return kept.getvalue()


def heading(canvas: Canvas, title: str, aside: str) -> None:
    """The name of the picture, and to its right what it covers."""
    room = INSIDE - measured(aside, 30) - 32
    shown = fitted(title, room, 44, Weight.STRONG)
    canvas.text(MARGIN, 70, shown, 44, weight=Weight.STRONG)
    canvas.text(WIDTH - MARGIN, 72, aside, 30, colour=QUIET, anchor="rm")
