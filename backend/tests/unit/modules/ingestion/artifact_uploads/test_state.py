"""Defend the upload state machine's legal and retryable transitions.

A failure here means concurrent or resumed uploads could cross a terminal boundary.
"""

from itertools import pairwise, product

import pytest

from app.db.models import ArtifactUploadState
from app.modules.ingestion.artifact_uploads import (
    ArtifactUploadTransitionError,
    require_transition,
)


class TestRequireTransition:
    @pytest.mark.parametrize("state", list(ArtifactUploadState))
    def test_accepts_idempotency(self, state: ArtifactUploadState) -> None:
        require_transition(state, state)

    @pytest.mark.parametrize(
        ("current", "target"),
        [
            (ArtifactUploadState.CREATED, ArtifactUploadState.UPLOADING),
            (ArtifactUploadState.UPLOADING, ArtifactUploadState.VERIFYING),
            (ArtifactUploadState.VERIFYING, ArtifactUploadState.INGESTING),
            (ArtifactUploadState.INGESTING, ArtifactUploadState.COMPLETED),
            (ArtifactUploadState.CREATED, ArtifactUploadState.ABORTED),
            (ArtifactUploadState.UPLOADING, ArtifactUploadState.EXPIRED),
        ],
    )
    def test_accepts_legal_transition(
        self, current: ArtifactUploadState, target: ArtifactUploadState
    ) -> None:
        require_transition(current, target)

    @pytest.mark.parametrize(
        ("current", "target"),
        [
            (ArtifactUploadState.CREATED, ArtifactUploadState.COMPLETED),
            (ArtifactUploadState.VERIFYING, ArtifactUploadState.CREATED),
            (ArtifactUploadState.COMPLETED, ArtifactUploadState.UPLOADING),
            (ArtifactUploadState.ABORTED, ArtifactUploadState.CREATED),
            (ArtifactUploadState.EXPIRED, ArtifactUploadState.UPLOADING),
        ],
    )
    def test_rejects_illegal_transition(
        self, current: ArtifactUploadState, target: ArtifactUploadState
    ) -> None:
        with pytest.raises(ArtifactUploadTransitionError, match="transition_invalid"):
            require_transition(current, target)

    def test_requires_retryable_failure_for_resume(self) -> None:
        with pytest.raises(ArtifactUploadTransitionError, match="not_retryable"):
            require_transition(
                ArtifactUploadState.FAILED, ArtifactUploadState.UPLOADING
            )

        require_transition(
            ArtifactUploadState.FAILED,
            ArtifactUploadState.UPLOADING,
            retryable=True,
        )

    @pytest.mark.parametrize("retryable", [False, True])
    def test_upload_protocol(self, retryable: bool) -> None:
        state = ArtifactUploadState
        transfer = (state.CREATED, state.UPLOADING, state.VERIFYING)
        active = (*transfer, state.INGESTING)
        disposable = (*transfer, state.FAILED)
        assert set(state) == {
            *active,
            state.COMPLETED,
            state.FAILED,
            state.ABORTED,
            state.EXPIRED,
        }
        allowed = set(pairwise((*active, state.COMPLETED)))
        allowed.update((source, state.FAILED) for source in active)
        allowed.update(product(disposable, (state.ABORTED, state.EXPIRED)))
        if retryable:
            allowed.add((state.FAILED, state.UPLOADING))

        for source, target in product(state, repeat=2):
            if source == target or (source, target) in allowed:
                require_transition(source, target, retryable=retryable)
                continue
            with pytest.raises(ArtifactUploadTransitionError) as refusal:
                require_transition(source, target, retryable=retryable)
            expected = (
                "artifact_upload_not_retryable"
                if (source, target) == (state.FAILED, state.UPLOADING)
                else f"artifact_upload_transition_invalid:{source.value}:{target.value}"
            )
            assert str(refusal.value) == expected
