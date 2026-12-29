"""The statechart of a durable Artifact upload session."""

from app.core.lifecycle import Lifecycle, Step
from app.db.models.types import ArtifactUploadState as State


class ArtifactUploadTransitionError(ValueError):
    """A caller attempted a transition the upload protocol cannot produce."""


_TRANSFER = frozenset({State.CREATED, State.UPLOADING, State.VERIFYING})
_DISPOSABLE = _TRANSFER | {State.FAILED}

ARTIFACT_UPLOAD = Lifecycle(
    "Artifact upload",
    starts={State.CREATED: "requested"},
    ends={State.COMPLETED, State.ABORTED, State.EXPIRED},
    groups={"Transfer": _TRANSFER},
    steps=(
        Step("first part", frozenset({State.CREATED}), State.UPLOADING),
        Step("all parts sent", frozenset({State.UPLOADING}), State.VERIFYING),
        Step("contents verified", frozenset({State.VERIFYING}), State.INGESTING),
        Step("ingested", frozenset({State.INGESTING}), State.COMPLETED),
        Step("failed", _TRANSFER | {State.INGESTING}, State.FAILED),
        Step("resumed", frozenset({State.FAILED}), State.UPLOADING),
        Step("cancelled", _DISPOSABLE, State.ABORTED),
        Step("expired", _DISPOSABLE, State.EXPIRED),
    ),
)


def require_transition(
    current: State,
    target: State,
    *,
    retryable: bool = False,
) -> None:
    """Accept idempotency and legal edges; reject resurrection of terminal rows."""

    current = State(current)
    target = State(target)
    if current is target:
        return
    if current is State.FAILED and target is State.UPLOADING and not retryable:
        raise ArtifactUploadTransitionError("artifact_upload_not_retryable")
    if not ARTIFACT_UPLOAD.allows(current, target):
        raise ArtifactUploadTransitionError(
            f"artifact_upload_transition_invalid:{current.value}:{target.value}"
        )
