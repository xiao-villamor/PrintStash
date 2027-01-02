"""Tell a print someone cancelled at a Bambu printer from one that failed."""

from __future__ import annotations

import threading

_CANCEL_CODES = frozenset({0x0300400C, 0x0500400E})
_OVER = frozenset({"idle", "finish", "failed"})
FAILURE_GRACE_S = 20.0


def _code(error: object) -> int | None:
    try:
        return int(str(error)) or None
    except ValueError:
        return None


def cancelled_at_the_printer(error: object) -> bool:
    return _code(error) in _CANCEL_CODES


def _run_state(reported: object) -> str | None:
    return str(reported).lower() if reported not in (None, "") else None


class RunEnding:
    """Remember a cancellation until the next run starts, and wait for a late one.

    The printer sends the code apart from the FAILED state, in either order,
    and clears it seconds later. Until then every full report repeats it, also
    those of the next run, so only a code that changed says something new. One
    already there on connecting may be the last run's: it goes when the run
    outlives it. A run seen printing that fails without a code is held for
    ``grace`` seconds: ``follow`` reports no state for it until a code or the time
    decides. The owner tells the failure when ``settle`` or ``leaves_failure``
    says so. Reports and the clock may come from two threads.
    """

    def __init__(self, grace: float = FAILURE_GRACE_S) -> None:
        self._grace = grace
        self._lock = threading.RLock()
        self._state: str | None = None
        self._error: int | None = None
        self._cancelled = False
        self._found = False
        self._told_at: float | None = None

    def follow(self, reported: object, error: object, *, now: float) -> str | None:
        """The run state this report establishes, or None when it carries none."""
        state = _run_state(reported)
        with self._lock:
            code = _code(error)
            news = code if code != self._error else None
            if error is not None:
                self._error = code
            outlived = error is not None and (state or self._state) not in _OVER
            if self._found and outlived and code not in _CANCEL_CODES:
                self._cancelled = self._found = False
            was_over = self._state is None or self._state in _OVER
            restarted = (
                self._state in _OVER and state is not None and state not in _OVER
            )
            cancelled_now = not restarted and news in _CANCEL_CODES
            if restarted:
                self._cancelled = False
            elif cancelled_now:
                self._cancelled = True
                self._found = self._state is None and state not in _OVER
            if state is not None:
                self._state = state
            if self._state != "failed":
                self._told_at = None
                return state
            if self._cancelled:
                self._told_at = None
                return "cancelled" if state is not None or cancelled_now else None
            if not was_over:
                self._told_at = now + self._grace
            if self._told_at is None:
                return state
            if news is None and now < self._told_at:
                return None
            self._told_at = None
            return "failed"

    def next_run(self) -> None:
        """Forget the last run's cancellation when the next one never began."""
        with self._lock:
            self._cancelled = self._found = False

    def held_for(self, now: float) -> float | None:
        """Seconds until a held failure is told, or None when none is held."""
        with self._lock:
            return None if self._told_at is None else max(0.0, self._told_at - now)

    def settle(self) -> bool:
        """End the wait. True when a failure was held and must be told now."""
        with self._lock:
            held, self._told_at = self._told_at is not None, None
            return held

    def leaves_failure(self, reported: object) -> bool:
        """Settle a held failure when the printer already shows another state.

        A finish is the result of the same run, so it takes the failure's place.
        """
        return _run_state(reported) not in (None, "failed", "finish") and self.settle()
