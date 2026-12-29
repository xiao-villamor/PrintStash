"""The statechart of a Pending Import, from its capture to its Model."""

from app.core.lifecycle import Lifecycle, Step
from app.db.models.types import InboxItemState as State

PENDING_IMPORT = Lifecycle(
    "Pending Import",
    starts={State.CAPTURED: "captured", State.RESOLVING: "file received"},
    ends={State.DISMISSED},
    steps=(
        Step(
            "resolution starts",
            frozenset({State.CAPTURED, State.FAILED}),
            State.RESOLVING,
        ),
        Step("resolution interrupted", frozenset({State.RESOLVING}), State.CAPTURED),
        Step(
            "contents known",
            frozenset({State.CAPTURED, State.RESOLVING}),
            State.REVIEW,
        ),
        Step("import accepted", frozenset({State.REVIEW}), State.IMPORTING),
        Step("imported", frozenset({State.IMPORTING}), State.COMPLETED),
        Step(
            "failed or expired",
            frozenset({State.CAPTURED, State.RESOLVING, State.REVIEW, State.IMPORTING}),
            State.FAILED,
        ),
        Step(
            "retried with its contents",
            frozenset({State.FAILED, State.COMPLETED}),
            State.REVIEW,
        ),
        Step(
            "retried from the start",
            frozenset({State.FAILED, State.COMPLETED}),
            State.CAPTURED,
        ),
        Step(
            "repaired by an audit",
            frozenset({State.RESOLVING, State.IMPORTING}),
            State.REVIEW,
        ),
        Step(
            "repaired by an audit",
            frozenset({State.RESOLVING, State.IMPORTING}),
            State.CAPTURED,
        ),
        Step(
            "dismissed",
            frozenset({State.CAPTURED, State.REVIEW, State.COMPLETED, State.FAILED}),
            State.DISMISSED,
        ),
    ),
)
