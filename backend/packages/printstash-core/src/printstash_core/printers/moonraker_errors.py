"""The error that every Moonraker module raises for a failed request."""

from __future__ import annotations


class MoonrakerError(RuntimeError):
    """Raised when a Moonraker request fails."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        invalid_response: bool = False,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.invalid_response = invalid_response
