"""The statechart of a Print Job, from the queue to its result.

A printer report, the printer's own history and an operator can each finish the
same print, so most ends have more than one way in. ``FAILED`` is not an end: a
job without an answer stays there until somebody learns what the printer did.
"""

from app.core.lifecycle import Lifecycle, Step
from app.db.models.types import PrintJobState as State

_ON_THE_PRINTER = frozenset({State.STARTED, State.PRINTING, State.PAUSED})
_SENT = _ON_THE_PRINTER | {State.UPLOADING}

PRINT_JOB = Lifecycle(
    "Print Job",
    starts={
        State.QUEUED: "queued",
        State.UPLOADING: "sent directly",
        State.STARTED: "found on the printer",
        State.COMPLETED: "recorded afterwards",
        State.CANCELLED: "recorded afterwards",
        State.FAILED: "recorded afterwards",
    },
    ends={State.COMPLETED, State.CANCELLED},
    groups={"On the printer": _ON_THE_PRINTER},
    steps=(
        Step("claimed for a printer", frozenset({State.QUEUED}), State.UPLOADING),
        Step("removed from the queue", frozenset({State.QUEUED}), State.CANCELLED),
        Step("start refused or held", frozenset({State.UPLOADING}), State.QUEUED),
        Step("start confirmed", frozenset({State.UPLOADING}), State.STARTED),
        Step("sent without a start", frozenset({State.UPLOADING}), State.COMPLETED),
        Step(
            "reported printing",
            frozenset({State.UPLOADING, State.STARTED, State.PAUSED, State.FAILED}),
            State.PRINTING,
        ),
        Step(
            "reported paused",
            frozenset({State.UPLOADING, State.STARTED, State.PRINTING, State.FAILED}),
            State.PAUSED,
        ),
        Step(
            "report was another print",
            frozenset({State.PRINTING, State.PAUSED}),
            State.STARTED,
        ),
        Step("finished", _SENT, State.COMPLETED),
        Step("cancelled", _SENT, State.CANCELLED),
        Step("failed or no answer", _SENT, State.FAILED),
        Step("retried", frozenset({State.FAILED}), State.QUEUED),
        Step("found printing", frozenset({State.FAILED}), State.STARTED),
        Step("found finished", frozenset({State.FAILED}), State.COMPLETED),
        Step("found cancelled", frozenset({State.FAILED}), State.CANCELLED),
    ),
)
