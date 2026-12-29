"""Bounded inspection of sliced 3MFs that contain toolpaths but no mesh."""

from __future__ import annotations

import json
import math
import re
import warnings
import zipfile
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal, TypedDict

from app.core.native_settings import settings
from app.modules.media import three_mf_package as package
from app.modules.media.preview_contracts import PreviewImageKind
from app.modules.media.sliced_plate_identity import _fields, _xml
from app.modules.media.three_mf_preview import (
    EmbeddedGcodeError,
    _open_archive,
    _safe_member_name,
    list_embedded_gcode_plates,
    preview_capacity,
)


class SlicedGeometry(StrEnum):
    GCODE_ONLY = "gcode_only"


@dataclass(frozen=True)
class ArchiveImage:
    member: str
    plate: int | None
    media_type: str

    @property
    def image_kind(
        self,
    ) -> Literal[PreviewImageKind.PHOTO, PreviewImageKind.SLICER_RENDER]:
        if self.member.casefold().startswith(_PHOTO_DIRECTORY):
            return PreviewImageKind.PHOTO
        return PreviewImageKind.SLICER_RENDER


type _Metadata = dict[str, int | float | str | None]


class _PlateMetadata(TypedDict):
    number: int
    metadata: _Metadata


@dataclass(frozen=True)
class SlicedArchive:
    geometry: SlicedGeometry
    metadata: _Metadata
    plate_metadata: list[_PlateMetadata]
    images: tuple[ArchiveImage, ...]


_PHOTO_DIRECTORY = "auxiliaries/model pictures/"
_THUMBNAIL_DIRECTORY = "auxiliaries/.thumbnails/"
_PLATE_IMAGE = re.compile(
    r"metadata/(?P<view>plate|top|plate_no_light|pick)_(?P<number>[1-9][0-9]{0,8})(?:_small)?\.png"
)
_PLATE_VIEW_PRIORITY = {"plate": 3, "top": 2, "plate_no_light": 1, "pick": 0}
_MAX_IMAGE_PIXELS = 25_000_000
_MAX_IMAGE_BYTES = 16 * 1024 * 1024
_IMAGES = {
    ".png": "image/png",
    ".webp": "image/webp",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
}


def _archive(path: Path):
    return _open_archive(
        path,
        archive_cap=settings.three_mf_preview_max_archive_mb * 1024 * 1024,
        entry_cap=settings.three_mf_preview_max_entries,
        central_cap=settings.three_mf_preview_max_central_directory_mb * 1024 * 1024,
    )


def _number(value: str | None) -> float | None:
    try:
        number = float(value) if value is not None else None
    except ValueError:
        return None
    return (
        number if number is not None and math.isfinite(number) and number >= 0 else None
    )


def _estimated_seconds(prediction: str | None) -> int | None:
    duration = _number(prediction)
    if duration is None:
        return None
    seconds = round(duration)
    return seconds if seconds < 2**31 else None


def _pixel_area(
    archive: zipfile.ZipFile, item: zipfile.ZipInfo, media_type: str
) -> int:
    from PIL import Image

    try:
        with warnings.catch_warnings(), archive.open(item) as stream:
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(stream) as image:
                area = image.width * image.height
                return (
                    area
                    if 0 < area <= _MAX_IMAGE_PIXELS
                    and Image.MIME.get(image.format) == media_type
                    else 0
                )
    except (
        OSError,
        RuntimeError,
        ValueError,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
        zipfile.BadZipFile,
    ):
        return 0


def _images(
    archive: zipfile.ZipFile, plates: tuple[int, ...]
) -> tuple[ArchiveImage, ...]:
    photos = []
    plate_images = {}
    archive_thumbnails = []
    for item in archive.infolist():
        name = item.filename
        media_type = _IMAGES.get(Path(name).suffix.lower())
        if (
            media_type is None
            or not _safe_member_name(name)
            or not 0 < item.file_size <= _MAX_IMAGE_BYTES
            or item.file_size
            > max(item.compress_size, 1) * package.MAX_COMPRESSION_RATIO
        ):
            continue
        path = name.casefold()
        match = _PLATE_IMAGE.fullmatch(path)
        number = int(match["number"]) if match else None
        image = ArchiveImage(name, number, media_type)
        is_photo = image.image_kind is PreviewImageKind.PHOTO
        is_thumbnail = (
            path.startswith(_THUMBNAIL_DIRECTORY) or path == "metadata/thumbnail.png"
        )
        if not is_photo and not is_thumbnail and number not in plates:
            continue
        area = _pixel_area(archive, item, media_type)
        if area == 0:
            continue
        if is_photo:
            photos.append((area, image))
        elif match and number is not None:
            priority = (area, _PLATE_VIEW_PRIORITY[match["view"]])
            prior = plate_images.get(number)
            if prior is None or priority > prior[0]:
                plate_images[number] = (priority, image)
        elif is_thumbnail:
            archive_thumbnails.append((area, image))
    photos.sort(key=lambda item: (-item[0], item[1].member))
    images = tuple(image for _, image in photos[:6]) + tuple(
        plate_images[number][1] for number in sorted(plate_images)
    )
    if images or not archive_thumbnails:
        return images
    return (max(archive_thumbnails, key=lambda item: (item[0], item[1].member))[1],)


def inspect_sliced_archive(path: Path) -> SlicedArchive | None:
    """Recognize metadata-only model parts and at least one actual G-code member."""
    plates = list_embedded_gcode_plates(path)
    if not plates:
        return None
    with preview_capacity(), _archive(path) as archive:
        try:
            _, parts = package.model_parts(archive, max_model_bytes=16 * 1024 * 1024)
        except package.Ambiguous:
            return None
        for part in parts:
            model = _xml(archive, part)
            if (
                model is None
                or not isinstance(model.tag, str)
                or model.tag.rsplit("}", 1)[-1] != "model"
                or model.find(".//{*}mesh") is not None
            ):
                return None
        sliced = _xml(archive, "Metadata/slice_info.config")
        fields: dict[str, dict[str, str]] = {}
        if sliced is not None:
            for plate in sliced.findall("plate"):
                values = _fields(plate)
                if values and (index := values.get("index")) is not None:
                    fields[index] = values
        metadata: list[_PlateMetadata] = []
        for plate in plates:
            values = fields.get(str(plate), {})
            metadata.append(
                {
                    "number": plate,
                    "metadata": {
                        "estimated_time_s": _estimated_seconds(
                            values.get("prediction")
                        ),
                        "filament_weight_g": _number(values.get("weight")),
                        "printer_model": values.get("printer_model_id"),
                        "nozzle_diameter_mm": _number(values.get("nozzle_diameters")),
                    },
                }
            )
        first = metadata[0]["metadata"]
        summary = {
            key: value
            for key, value in first.items()
            if (len(plates) == 1 or key in {"printer_model", "nozzle_diameter_mm"})
            and all(plate["metadata"][key] == value for plate in metadata)
        }
        return SlicedArchive(
            SlicedGeometry.GCODE_ONLY, summary, metadata, _images(archive, plates)
        )


def read_archive_image(path: Path, image: ArchiveImage) -> bytes:
    with preview_capacity(), _archive(path) as archive:
        try:
            item = archive.getinfo(image.member)
            if not 0 < item.file_size <= _MAX_IMAGE_BYTES:
                raise EmbeddedGcodeError("embedded_gcode_archive_too_large")
            return archive.read(item)
        except (KeyError, RuntimeError, zipfile.BadZipFile) as exc:
            raise EmbeddedGcodeError("embedded_gcode_not_found") from exc


def read_plate_filaments(
    path: Path,
) -> tuple[int | None, dict[int, list[dict[str, Any]]]]:
    """Read project-wide cardinality and plate-local, zero-based filament slots."""
    from app.modules.media.three_mf_profile import (
        PROJECT_SETTINGS,
        SLICE_INFO,
        ProfileError,
        _read,
    )

    with preview_capacity(), _archive(path) as archive:
        settings = [
            entry for entry in archive.infolist() if entry.filename == PROJECT_SETTINGS
        ]
        count = None
        if len(settings) == 1:
            try:
                config = json.loads(_read(archive, settings[0]))
            except ValueError, RecursionError, ProfileError:
                config = None
            if isinstance(config, dict):
                filament_types = config.get("filament_type")
                if isinstance(filament_types, list) and 0 < len(filament_types) <= 256:
                    count = len(filament_types)
        root = _xml(archive, SLICE_INFO)
        if root is None:
            return count, {}
        requirements = {}
        for plate in root.findall("plate"):
            fields = _fields(plate)
            if fields is None or not re.fullmatch(
                r"[1-9][0-9]{0,8}", fields.get("index", "")
            ):
                continue
            number = int(fields["index"])
            if number in requirements:
                requirements[number] = []
                continue
            entries = []
            seen = set()
            for filament in plate.findall("filament"):
                if filament.get("directly_used") in {"0", "false"} and not _number(
                    filament.get("used_g")
                ):
                    continue
                identifier = filament.get("id", "")
                if not re.fullmatch(r"[1-9][0-9]{0,2}", identifier):
                    entries = []
                    break
                index = int(identifier) - 1
                if index in seen or index >= (count or 256):
                    entries = []
                    break
                seen.add(index)
                color = filament.get("color", "").strip().upper()
                entries.append(
                    {
                        "tool_index": index,
                        "material_type": filament.get("type", "").strip()[:128] or None,
                        "color_hex": color[:7]
                        if re.fullmatch(r"#[0-9A-F]{6}(?:[0-9A-F]{2})?", color)
                        else None,
                        "used_g": _number(filament.get("used_g")),
                    }
                )
            requirements[number] = entries
        return count, requirements
