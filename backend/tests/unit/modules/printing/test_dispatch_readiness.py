"""Which failed starts prove that nothing began.

The answer decides whether a job frees its printer or holds it until a person has
looked. A code that wrongly counts as proof lets a second start reach a printer
that may already be printing.
"""

from __future__ import annotations

import pytest
from printstash_core.printers import FileRefusal, StartRefusal

from app.modules.printing.dispatch_readiness import proves_no_start


class TestProvesNoStart:
    @pytest.mark.parametrize(
        "code", [*StartRefusal, *FileRefusal, "feed_mapping_unsupported"]
    )
    def test_accepts_a_refusal(self, code: str) -> None:
        assert proves_no_start(code)

    @pytest.mark.parametrize(
        "code",
        [
            "dispatch_outcome_unknown",
            "provider_transport_error",
            "provider_invalid_response",
            "provider_error",
        ],
    )
    def test_rejects_a_failure_that_leaves_doubt(self, code: str) -> None:
        assert not proves_no_start(code)
