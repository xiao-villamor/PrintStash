"""Unexpected failures must not be disguised as recoverable storage problems."""

import pytest
from starlette.requests import Request

from app.api.errors import (
    external_root_binding_response,
    operation_error_response,
    storage_access_response,
)
from app.modules.sources.root_binding import ExternalRootBindingError


class TestErrorResponses:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "handler",
        [
            external_root_binding_response,
            operation_error_response,
            storage_access_response,
        ],
    )
    async def test_propagates_unrelated_failure(self, handler):
        failure = ValueError("unexpected adapter failure")

        with pytest.raises(ValueError, match="unexpected adapter failure") as raised:
            await handler(Request({"type": "http"}), failure)

        assert raised.value is failure

    @pytest.mark.asyncio
    async def test_reports_changed_source_as_conflict(self):
        response = await external_root_binding_response(
            Request({"type": "http"}), ExternalRootBindingError("changed")
        )
        assert response.status_code == 409
        assert response.body == b'{"detail":"external_root_changed"}'
