"""How far apart a slicer lays a project's plates.

Plates stand a bed plus a fifth of it, ``PLATE_GAP``, apart. Creality Print
sizes that bed from what it draws: once it has rendered the printer's build
plate, a plate model that outgrows the printable area widens the grid, and the
project it saves then does not say which of the two grids it used. This module
knows the plate models and offers every grid a project could have; the build
decides between them. See ``docs/adr/0009-plate-placement.md``.
"""

from __future__ import annotations

from dataclasses import dataclass

PLATE_GAP = 0.2
AXES_PADDING_MM = 1.25


@dataclass(frozen=True)
class Span:
    """An extent along one axis, in millimetres."""

    low: float
    high: float

    @property
    def size(self) -> float:
        return self.high - self.low


@dataclass(frozen=True)
class PlateStride:
    """The distance between neighbouring plates' origins, in millimetres."""

    x: float
    y: float


@dataclass(frozen=True)
class _PlateModel:
    """The extent of a printer's drawn build plate around its own centre."""

    x: Span
    y: Span


_GENERIC = _PlateModel(Span(-117.5, 117.5), Span(-132.5, 117.548))
_ENDER = _PlateModel(Span(-111.5, 112.5), Span(-121.5, 112.5))
_LARGE = _PlateModel(Span(-155.0, 155.0), Span(-172.5, 157.548))
_F022 = _PlateModel(Span(-133.5, 133.5), Span(-150.5, 150.5))

_PLATE_MODELS: dict[str, tuple[_PlateModel, ...]] = {
    "Creality CR-10 SE": (_PlateModel(Span(-135.65, 135.65), Span(-153.4, 133.4)),),
    "Creality CR-20 Pro": (_GENERIC,),
    "Creality CR-30": (_GENERIC,),
    "Creality CR-6 SE": (_PlateModel(Span(-116.775, 116.775), Span(-127.226, 117.36)),),
    "Creality Ender-2 Pro": (_GENERIC,),
    "Creality Ender-3": (_ENDER,),
    "Creality Ender-3 Neo": (_GENERIC,),
    "Creality Ender-3 S1": (_ENDER,),
    "Creality Ender-3 S1 Plus": (
        _PlateModel(Span(-150.0, 150.0), Span(-168.0, 158.0)),
    ),
    "Creality Ender-3 S1 Pro": (_PlateModel(Span(-117.5, 117.5), Span(-132.5, 117.5)),),
    "Creality Ender-3 V2": (_ENDER,),
    "Creality Ender-3 V3": (_GENERIC,),
    "Creality Ender-3 V3 KE": (_GENERIC,),
    "Creality Ender-3 V3 Neo": (_GENERIC,),
    "Creality Ender-3 V3 Plus": (_LARGE,),
    "Creality Ender-3 V3 SE": (_GENERIC,),
    "Creality Ender-3 V4": (_GENERIC,),
    "Creality Ender-5 Plus": (_PlateModel(Span(-176.5, 177.5), Span(-186.5, 177.5)),),
    "Creality Ender-5 S1": (_GENERIC,),
    "Creality GS-02": (_GENERIC,),
    "Creality Hi": (_GENERIC,),
    "Creality K1": (_GENERIC,),
    "Creality K1 Max": (_LARGE,),
    "Creality K1 SE": (_GENERIC,),
    "Creality K1 SE_CFS-C": (_GENERIC,),
    "Creality K1C": (_GENERIC,),
    "Creality K1C 2025_CFS-C": (_GENERIC,),
    "Creality K1C_CFS-C": (_GENERIC,),
    "Creality K1_CFS-C": (_GENERIC,),
    "Creality K2": (
        _PlateModel(Span(-139.05, 139.05), Span(-156.232, 138.232)),
        _GENERIC,
    ),
    "Creality K2 Plus": (
        _PlateModel(Span(-187.775, 187.775), Span(-209.275, 187.275)),
    ),
    "Creality K2 Pro": (_PlateModel(Span(-159.65, 159.65), Span(-181.625, 159.625)),),
    "Creality K2 SE": (_GENERIC,),
    "Creality K3": (_GENERIC,),
    "Creality Sermoon D3": (_GENERIC,),
    "Creality Sermoon D3 Pro": (_GENERIC,),
    "Creality Sermoon V1 Pro": (_GENERIC,),
    "Creality Sonic_Ender-3 S1": (_GENERIC,),
    "Creality Sonic_Ender-5 S1": (_GENERIC,),
    "Creality Z2": (_GENERIC,),
    "Creality mBox": (_GENERIC,),
    "SPARKX i7": (_F022,),
    "SPARKX i8": (_F022,),
}


def possible_strides(x: Span, y: Span, printer: str | None) -> tuple[PlateStride, ...]:
    """Every grid a project for this bed may use, the bed's own first."""
    strides = [PlateStride(x.size * (1 + PLATE_GAP), y.size * (1 + PLATE_GAP))]
    for model in _PLATE_MODELS.get(printer, ()) if printer is not None else ():
        stride = PlateStride(_drawn_stride(x, model.x), _drawn_stride(y, model.y))
        if stride not in strides:
            strides.append(stride)
    return tuple(strides)


def _drawn_stride(bed: Span, model: Span) -> float:
    """The slicer's own arithmetic for a bed drawn with its plate model.

    It pads the bed's near edge for the axes, centres the model on the result
    and takes the padding off the size again.
    """
    padded = Span(bed.low - AXES_PADDING_MM, bed.high)
    centre = (padded.low + padded.high) / 2
    drawn = Span(
        min(padded.low, centre + model.low), max(padded.high, centre + model.high)
    )
    whole_millimetres = int(drawn.size - AXES_PADDING_MM)
    return whole_millimetres * (1 + PLATE_GAP)
