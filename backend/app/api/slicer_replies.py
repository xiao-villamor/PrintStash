"""Answer slicers in the only forms their OctoPrint clients can show.

The Slic3r family prints the raw body after the status. Cura prints it only for
an exact ``text/plain`` type and only 100 characters of it.
"""

from __future__ import annotations

from collections.abc import Callable, Coroutine

from fastapi import HTTPException, Request, Response
from fastapi.routing import APIRoute

from app.core.errors import ErrorKind, OperationError

LONGEST_MESSAGE = 100

_MESSAGES = {
    "invalid_api_key": "PrintStash does not accept this API key. Create one in Settings, API.",
    "api_key_permission_denied": "This API key cannot upload. Use an upload key or an account key.",
    "rate_limited": "Too many attempts with a wrong API key. Wait a minute and try again.",
    "printer_not_found": "This printer address does not exist, or you cannot see the printer.",
    "slicer_file_missing": "No file arrived. Send the G-code again.",
    "slicer_file_unsupported": "PrintStash takes .gcode, .gco, .bgcode and .gcode.3mf files here.",
    "slicer_path_invalid": "This folder name cannot be used. Type a Collection, as in Parts/cube.gcode.",
    "slicer_plate_invalid": "The plate number is not valid.",
    "slicer_sources_invalid": "Not saved. The list of source files is not valid.",
    "slicer_note_too_long": "Not saved. The revision label or its notes are too long.",
    "collection_required": "Not saved. Type a Collection before the name, as in Parts/cube.gcode.",
    "collection_permission_denied": "Not saved. You cannot add files to this Collection.",
    "empty_file": "Not saved. The file is empty.",
    "upload_too_large": "Not saved. The file is larger than PrintStash allows.",
    "staging_capacity_exceeded": "Not saved. PrintStash is short of space for uploads.",
}
_UNKNOWN = "Not saved. PrintStash could not take this file."

NOT_QUEUED_LIBRARY = (
    "Saved to PrintStash but NOT queued. To print, use the address of a printer."
)
NOT_QUEUED_KEY = (
    "Saved to PrintStash but NOT queued. Printing needs a key that can print."
)
NOT_QUEUED_ROLE = (
    "Saved to PrintStash but NOT queued. You cannot print on this printer."
)

_STATUS = {
    "collection_required": 422,
    "collection_permission_denied": 422,
}
_KIND_STATUS = {
    ErrorKind.FORBIDDEN: 403,
    ErrorKind.NOT_FOUND: 404,
    ErrorKind.TOO_LARGE: 413,
    ErrorKind.CAPACITY: 507,
    ErrorKind.UNAVAILABLE: 503,
}


def plain(status_code: int, message: str) -> Response:
    if not message.isascii() or len(message) > LONGEST_MESSAGE:
        raise ValueError("slicer_message_unshowable")
    return Response(
        message, status_code=status_code, headers={"Content-Type": "text/plain"}
    )


def refusal(status_code: int, code: str) -> Response:
    return plain(_STATUS.get(code, status_code), _MESSAGES.get(code, _UNKNOWN))


class SlicerRoute(APIRoute):
    """Turn every refusal below the route into a message a slicer displays."""

    def get_route_handler(
        self,
    ) -> Callable[[Request], Coroutine[object, object, Response]]:
        handle = super().get_route_handler()

        async def handle_for_slicer(request: Request) -> Response:
            try:
                return await handle(request)
            except HTTPException as exc:
                return refusal(exc.status_code, str(exc.detail))
            except OperationError as exc:
                return refusal(_KIND_STATUS.get(exc.kind, 422), exc.code)

        return handle_for_slicer
