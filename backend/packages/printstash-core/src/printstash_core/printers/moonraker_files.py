"""Name the files of a Klipper printer as Moonraker's file API does."""

from __future__ import annotations

from urllib.parse import quote

GCODE_FILES_PATH = "/server/files/list?root=gcodes"


def gcode_path(remote_filename: str) -> str:
    encoded = "/".join(quote(part, safe="") for part in remote_filename.split("/"))
    return "/server/files/gcodes/" + encoded.lstrip("/")
