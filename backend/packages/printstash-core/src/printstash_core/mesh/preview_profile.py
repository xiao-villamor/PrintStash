"""Versioned visual contract shared by every thumbnail renderer."""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from enum import StrEnum
from importlib.resources import files
from typing import Mapping

# Renderer arithmetic participates in derived visual identities independently
# of camera/material settings and immutable encoder asset manifests.
RASTERIZER_RECIPE = "qualified-portable-v8"

Vector = tuple[float, float, float]


def _mapping(value: object, name: str) -> Mapping[str, object]:
    if not isinstance(value, dict):
        raise ValueError(f"preview_profile_invalid_{name}")
    return value


def _number(values: Mapping[str, object], key: str) -> float:
    value = values.get(key)
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise ValueError(f"preview_profile_invalid_{key}")
    return float(value)


def _integer(values: Mapping[str, object], key: str) -> int:
    value = values.get(key)
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError(f"preview_profile_invalid_{key}")
    return value


def _boolean(values: Mapping[str, object], key: str) -> bool:
    value = values.get(key)
    if type(value) is not bool:
        raise ValueError(f"preview_profile_invalid_{key}")
    return value


def _vector(
    values: Mapping[str, object], key: str, *, low: float, high: float
) -> Vector:
    value = values.get(key)
    if (
        not isinstance(value, list)
        or len(value) != 3
        or not all(
            isinstance(component, (float, int))
            and not isinstance(component, bool)
            and low <= component <= high
            for component in value
        )
    ):
        raise ValueError(f"preview_profile_invalid_{key}")
    return (float(value[0]), float(value[1]), float(value[2]))


def _light_number(
    values: Mapping[str, object], key: str, *, positive: bool = False
) -> float:
    value = _number(values, key)
    if not math.isfinite(value) or value < 0 or (positive and value == 0):
        raise ValueError(f"preview_profile_invalid_{key}")
    return value


@dataclass(frozen=True)
class DirectionalLight:
    direction: Vector
    colour: Vector
    strength: float


@dataclass(frozen=True)
class PreviewLighting:
    key: DirectionalLight
    fill: DirectionalLight
    rim_colour: Vector
    rim_strength: float
    rim_power: float
    ambient: float
    specular_strength: float
    specular_power: float


class ThumbnailSupersample(StrEnum):
    """Studio cover supersampling, applied up to the profile's small-output width.

    Larger outputs keep the profile's large factor. ``2x`` is the profile's
    historical small factor and renders byte-identically to the default.
    """

    X1 = "1x"
    X1_5 = "1.5x"
    X2 = "2x"

    @property
    def factor(self) -> float:
        return _SUPERSAMPLE_FACTORS[self]


_SUPERSAMPLE_FACTORS: dict[ThumbnailSupersample, float] = {
    ThumbnailSupersample.X1: 1,
    ThumbnailSupersample.X1_5: 1.5,
    ThumbnailSupersample.X2: 2,
}


@dataclass(frozen=True)
class PreviewProfile:
    version: int
    aspect_ratio: tuple[int, int]
    margin_fraction: float
    material_albedo: tuple[float, float, float]
    hero_azimuth_degrees: float
    hero_elevation_degrees: float
    flat_tilt_degrees: float
    flat_thickness_ratio: float
    supersample_max_output_width: int
    supersample_small_factor: int
    supersample_large_factor: int
    encoding_lossless: bool
    encoding_exact: bool
    encoding_method: int
    encoding_quality: int
    recipe_fingerprint: str

    def supersample_for(self, output_width: int) -> int:
        if output_width <= self.supersample_max_output_width:
            return self.supersample_small_factor
        return self.supersample_large_factor

    def supersampled_size(
        self,
        width: int,
        height: int,
        supersample: ThumbnailSupersample | None = None,
    ) -> tuple[int, int, float]:
        """Raster dimensions and factor for an output.

        ``None`` keeps the profile factor. A chosen factor applies only up to
        the small-output width. Dimensions round to whole pixels; the preset
        outputs (320 × 240, 640 × 480) are exact at every factor.
        """
        factor: float = (
            supersample.factor
            if supersample is not None and width <= self.supersample_max_output_width
            else self.supersample_for(width)
        )
        return round(width * factor), round(height * factor), factor


def _read_profile(filename: str) -> tuple[bytes, Mapping[str, object]]:
    payload = files("printstash_core.mesh").joinpath(filename).read_bytes()
    return payload, _mapping(json.loads(payload), "root")


def _parse_profile(
    payload: bytes, root: Mapping[str, object], albedo: Vector
) -> PreviewProfile:
    aspect = root.get("aspectRatio")
    if (
        not isinstance(aspect, list)
        or len(aspect) != 2
        or not all(isinstance(value, int) for value in aspect)
    ):
        raise ValueError("preview_profile_invalid_aspect_ratio")
    hero = _mapping(root.get("hero"), "hero")
    flat = _mapping(root.get("flat"), "flat")
    supersampling = _mapping(root.get("supersampling"), "supersampling")
    encoding = _mapping(root.get("encoding"), "encoding")
    margin = _number(root, "marginFraction")
    if not 0 < margin < 0.5:
        raise ValueError("preview_profile_invalid_margin")
    method = _integer(encoding, "method")
    quality = _integer(encoding, "quality")
    if not 0 <= method <= 6:
        raise ValueError("preview_profile_invalid_method")
    if not 0 <= quality <= 100:
        raise ValueError("preview_profile_invalid_quality")
    return PreviewProfile(
        version=_integer(root, "version"),
        aspect_ratio=(int(aspect[0]), int(aspect[1])),
        margin_fraction=margin,
        material_albedo=albedo,
        hero_azimuth_degrees=_number(hero, "azimuthDegrees"),
        hero_elevation_degrees=_number(hero, "elevationDegrees"),
        flat_tilt_degrees=_number(flat, "tiltDegrees"),
        flat_thickness_ratio=_number(flat, "thicknessRatio"),
        supersample_max_output_width=_integer(supersampling, "maxOutputWidth"),
        supersample_small_factor=_integer(supersampling, "smallFactor"),
        supersample_large_factor=_integer(supersampling, "largeFactor"),
        encoding_lossless=_boolean(encoding, "lossless"),
        encoding_exact=_boolean(encoding, "exact"),
        encoding_method=method,
        encoding_quality=quality,
        recipe_fingerprint=hashlib.sha256(payload).hexdigest()[:16],
    )


def _directional_light(
    config: Mapping[str, object], strength: float
) -> DirectionalLight:
    direction = _vector(config, "direction", low=-1, high=1)
    if not any(direction):
        raise ValueError("preview_profile_invalid_direction")
    return DirectionalLight(
        direction=direction,
        colour=_vector(config, "colour", low=0, high=1),
        strength=strength,
    )


def _parse_lighting(
    root: Mapping[str, object], look: Mapping[str, object]
) -> PreviewLighting:
    lighting = _mapping(root.get("lighting"), "lighting")
    rim = _mapping(lighting.get("rim"), "rim")
    specular = _mapping(lighting.get("specular"), "specular")
    return PreviewLighting(
        key=_directional_light(
            _mapping(lighting.get("key"), "key"), _light_number(look, "key")
        ),
        fill=_directional_light(
            _mapping(lighting.get("fill"), "fill"), _light_number(look, "fill")
        ),
        rim_colour=_vector(rim, "colour", low=0, high=1),
        rim_strength=_light_number(look, "rim"),
        rim_power=_light_number(rim, "power", positive=True),
        ambient=_light_number(look, "ambient"),
        specular_strength=_light_number(look, "specular"),
        specular_power=_light_number(specular, "power", positive=True),
    )


class PreviewLook(StrEnum):
    SKY = "sky"
    PRINTSTASH_BLUE = "printstash_blue"
    SLATE = "slate"
    GRAPHITE = "graphite"
    SAND = "sand"
    SAGE = "sage"
    CLAY = "clay"
    PLUM = "plum"


@dataclass(frozen=True)
class PreviewAppearance:
    look: PreviewLook = PreviewLook.SKY
    floor_grid: bool = True

    @property
    def fingerprint(self) -> str:
        return f"{PREVIEW_PROFILE.recipe_fingerprint}-{self.look.value}-{int(self.floor_grid)}"


DEFAULT_APPEARANCE = PreviewAppearance()
_appearance: ContextVar[PreviewAppearance] = ContextVar(
    "preview_appearance", default=DEFAULT_APPEARANCE
)


def preview_appearance() -> PreviewAppearance:
    return _appearance.get()


@contextmanager
def appearance_scope(appearance: PreviewAppearance) -> Generator[None]:
    token = _appearance.set(appearance)
    try:
        yield
    finally:
        _appearance.reset(token)


def decode_appearance(value: object) -> PreviewAppearance:
    data = _mapping(value, "appearance")
    grid = data.get("floor_grid")
    if set(data) != {"look", "floor_grid"} or type(grid) is not bool:
        raise ValueError("preview_profile_invalid_appearance")
    return PreviewAppearance(PreviewLook(data["look"]), grid)


@dataclass(frozen=True)
class StudioLook:
    albedo: Vector
    lighting: PreviewLighting


def _parse_studio_profile(
    payload: bytes, root: Mapping[str, object]
) -> tuple[PreviewProfile, dict[PreviewLook, StudioLook]]:
    looks = _mapping(root.get("looks"), "looks")
    if set(looks) != set(PreviewLook):
        raise ValueError("preview_profile_invalid_looks")
    styles = {
        look: StudioLook(
            _vector(config, "albedo", low=0, high=1),
            _parse_lighting(root, config),
        )
        for look in PreviewLook
        for config in (_mapping(looks[look], look),)
    }
    return _parse_profile(payload, root, styles[PreviewLook.SKY].albedo), styles


PREVIEW_PROFILE, STUDIO_LOOKS = _parse_studio_profile(
    *_read_profile("preview_profile.json")
)

# The encoder profiles and their cache identity stay independent of studio lighting.
_reference_bytes, _reference_config = _read_profile("reference_thumbnail_profile.json")
REFERENCE_THUMBNAIL_PROFILE = _parse_profile(
    _reference_bytes,
    _reference_config,
    _vector(
        _mapping(_reference_config.get("material"), "material"), "albedo", low=0, high=1
    ),
)
MATTE_LIGHTING = PreviewLighting(
    key=DirectionalLight((-0.5, 0.65, 1.0), (1.0, 0.98, 0.95), 1.05),
    fill=DirectionalLight((0.55, -0.25, 0.55), (0.55, 0.62, 0.78), 0.30),
    rim_colour=(0.85, 0.92, 1.0),
    rim_strength=0.22,
    rim_power=3.0,
    ambient=0.30,
    specular_strength=0.0,
    specular_power=32.0,
)
REFERENCE_LIGHTING = replace(MATTE_LIGHTING, specular_strength=0.22)


def preview_rasterizer_recipe(*, matte: bool) -> str:
    if matte:
        return RASTERIZER_RECIPE
    return f"{RASTERIZER_RECIPE}-{preview_appearance().fingerprint}"


__all__ = [
    "PREVIEW_PROFILE",
    "REFERENCE_THUMBNAIL_PROFILE",
    "PreviewProfile",
    "ThumbnailSupersample",
]
