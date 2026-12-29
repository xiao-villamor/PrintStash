"""Tell a print someone cancelled at a Bambu printer from one that failed."""

from __future__ import annotations

_CANCEL_CODES = frozenset({0x0300400C, 0x0500400E})
_OVER = frozenset({"idle", "finish", "failed"})


def cancelled_at_the_printer(error: object) -> bool:
    try:
        return int(str(error)) in _CANCEL_CODES
    except ValueError:
        return False


class RunEnding:
    """Remember a cancellation until the next run starts.

    The printer sends the code apart from the FAILED state, in either order,
    and clears it seconds later.
    """

    def __init__(self) -> None:
        self._state: str | None = None
        self._cancelled = False

    def follow(self, reported: object, error: object) -> str | None:
        """The run state this report establishes, or None when it carries none."""
        state = str(reported).lower() if reported not in (None, "") else None
        restarted = self._state in _OVER and state is not None and state not in _OVER
        cancelled_now = not restarted and cancelled_at_the_printer(error)
        if restarted:
            self._cancelled = False
        elif cancelled_now:
            self._cancelled = True
        if state is not None:
            self._state = state
        if self._state == "failed" and self._cancelled:
            return "cancelled" if state is not None or cancelled_now else None
        return state
