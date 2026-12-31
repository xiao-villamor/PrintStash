"""Spoolman evidence maps to one receipt reason without touching the database.

These rows pin the pure decisions: how a native tracking status, an unavailable
controller or a component identity at start and finish name the reason a
receipt waits for review.
"""

from uuid import uuid4

import pytest
from printstash_core.printers.moonraker_spoolman import (
    SpoolmanComponentAbsent,
    SpoolmanNativeStatus,
    SpoolmanUnavailable,
    SpoolmanUnavailableReason,
)

from app.core.time import utcnow
from app.db.models import PrintJob, SpoolConsumptionReceipt
from app.db.models.spool_consumption import SpoolConsumptionReason as Reason
from app.modules.printing import spool_consumption

NOW = utcnow()
ABSENT = SpoolmanComponentAbsent(NOW, uuid4())
OFFLINE = SpoolmanUnavailable(NOW, SpoolmanUnavailableReason.TIMEOUT)


def _native(active: int | None, pending: frozenset[int] = frozenset()):
    return SpoolmanNativeStatus(NOW, True, active, pending)


class TestInspect:
    @pytest.mark.asyncio
    async def test_reports_a_controller_that_never_answers(self) -> None:
        class _Silent:
            async def inspect_spoolman(self):
                raise TimeoutError

        observation = await spool_consumption.inspect(_Silent())

        assert isinstance(observation, SpoolmanUnavailable)
        assert observation.reason == SpoolmanUnavailableReason.TIMEOUT


class TestNativeReason:
    def test_unselected_spool_waits_on_a_pending_switch(self) -> None:
        reason = spool_consumption.native_reason(_native(None, frozenset({4})), None)

        assert reason == Reason.NATIVE_PENDING

    def test_unselected_spool_without_tracking_is_inactive(self) -> None:
        assert spool_consumption.native_reason(_native(None), None) == (
            Reason.NATIVE_INACTIVE
        )


class TestDecision:
    @pytest.mark.parametrize(
        ("start", "finish", "reason"),
        [
            (OFFLINE, ABSENT, Reason.PROVIDER_TIMEOUT),
            (_native(None), ABSENT, Reason.CONFIGURATION_CHANGED),
            (
                SpoolmanComponentAbsent(NOW, uuid4()),
                ABSENT,
                Reason.CONTROLLER_IDENTITY_UNAVAILABLE,
            ),
        ],
        ids=["unavailable-start", "native-start", "replaced-controller"],
    )
    def test_names_why_a_dispatch_cannot_proceed(
        self, start, finish, reason: Reason
    ) -> None:
        assert spool_consumption._decision(start, finish, 23) == (reason, None)

    def test_dispatches_against_the_same_controller(self) -> None:
        assert spool_consumption._decision(ABSENT, ABSENT, 23) == (
            Reason.DISPATCH_OUTCOME_UNKNOWN,
            ABSENT.instance_id,
        )


class TestMeasurement:
    def test_receipt_without_a_material_basis_has_no_weight(self) -> None:
        receipt = SpoolConsumptionReceipt(observed_diameter_mm=1.75)

        assert spool_consumption._observed_basis(receipt) is None

    def test_unsaved_job_stages_nothing(self) -> None:
        assert spool_consumption.stage_import_completion(None, PrintJob(), 10) is False  # pyright: ignore[reportArgumentType]


class TestDispatch:
    @pytest.mark.asyncio
    async def test_stale_completion_sends_nothing(self) -> None:
        result = await spool_consumption.dispatch_once(
            None,  # pyright: ignore[reportArgumentType]
            None,  # pyright: ignore[reportArgumentType]
            ABSENT,
            lambda: False,
        )

        assert result is None
