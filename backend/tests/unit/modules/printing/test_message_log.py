"""The message log keeps nothing it would have to hide later."""

import pytest
from printstash_core.printers import ProviderError

from app.modules.printing.connection_problems import ConnectionProblem
from app.modules.printing.message_log import (
    IDENTIFYING_FIELDS,
    MessageLog,
    secrets_of,
)
from app.schemas.printers import PrinterConnectionFields
from tests.factories import printer_config

NOT_IDENTIFYING = {"provider_variant", "prusalink_auth_mode"}


class TestIdentifyingFields:
    def test_every_connection_field_is_a_secret_unless_it_is_a_choice(self):
        assert set(IDENTIFYING_FIELDS) == (
            set(PrinterConnectionFields.model_fields) - NOT_IDENTIFYING
        )

    @pytest.mark.parametrize("field", IDENTIFYING_FIELDS)
    def test_the_value_of_each_one_is_recognised(self, field):
        printer = printer_config("Shelf", **{field: "workshop-secret"})

        assert secrets_of(printer).appear_in("see workshop-secret here")


class TestMessageLog:
    def test_keeps_a_status_without_the_name_of_the_file(self):
        log = MessageLog()

        log.status({"print_stats": {"state": "printing", "filename": "secret.gcode"}})

        assert [(entry.content, entry.withheld) for entry in log.entries()] == [
            ({"print_stats": {"state": "printing"}}, 1)
        ]

    def test_keeps_the_latest_hundred(self):
        log = MessageLog()

        log.problem(TimeoutError())
        for percent in range(100):
            log.status({"fan": {"speed": percent / 100}})

        kept = [entry.content for entry in log.entries()]
        assert (len(kept), kept[0], kept[-1]) == (
            100,
            {"fan": {"speed": 0}},
            {"fan": {"speed": 0.99}},
        )

    @pytest.mark.parametrize(
        ("error", "problem"),
        [
            (
                ProviderError("no", code="provider_authentication_failed"),
                ConnectionProblem.AUTHENTICATION_FAILED,
            ),
            (ConnectionRefusedError("192.0.2.10"), ConnectionProblem.TRANSPORT_ERROR),
            (TimeoutError("192.0.2.10"), ConnectionProblem.TIMEOUT),
            (ProviderError("x", code="31415926"), ConnectionProblem.OTHER),
            (ValueError("01P00A000000001"), ConnectionProblem.OTHER),
        ],
    )
    def test_keeps_the_reason_of_a_failure_without_its_text(self, error, problem):
        log = MessageLog()

        log.problem(error)

        entry = log.entries()[0]
        assert (entry.problem, entry.content) == (problem, None)

    def test_a_client_without_raw_messages_is_not_listened_to(self):
        assert MessageLog().listen_to(object()) is False
