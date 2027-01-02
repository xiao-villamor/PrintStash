"""Stable provider evidence determines a failure category.

``BARE_FAILURE`` declares what a failed report with no reason proves, for every
provider, and ``FAILED_IN_HISTORY`` does it for every ending a history reports as
failed. Only a protocol that names a cancellation apart from a failure proves a
failure this way; docs/provider-support.md says what each one reports.
"""

import pytest

from app.db.models import FailureCategory, PrinterProvider
from app.db.models.types import PRINT_END_UNEXPLAINED
from app.modules.printing.failure_categories import (
    from_provider,
    history_error,
    reported_error,
)
from app.modules.printing.printer_provider import (
    Capability,
    capabilities_for_provider,
)

BARE_FAILURE: dict[PrinterProvider, str | None] = {
    PrinterProvider.MOONRAKER: None,
    PrinterProvider.BAMBU_LAN: PRINT_END_UNEXPLAINED,
    PrinterProvider.PRUSALINK: None,
    PrinterProvider.OCTOPRINT: None,
    PrinterProvider.CREALITY_LAN: None,
    PrinterProvider.RAISE3D: None,
    PrinterProvider.ULTIMAKER: None,
    PrinterProvider.DUET: None,
    PrinterProvider.FLASHFORGE: None,
    PrinterProvider.ELEGOO_CENTAURI: None,
}

FAILED_IN_HISTORY: dict[PrinterProvider, dict[str, str | None]] = {
    PrinterProvider.MOONRAKER: {
        "error": None,
        "klippy_shutdown": None,
        "klippy_disconnect": None,
        "interrupted": None,
        "server_exit": PRINT_END_UNEXPLAINED,
    },
    PrinterProvider.OCTOPRINT: {"failure": PRINT_END_UNEXPLAINED},
    PrinterProvider.CREALITY_LAN: {"0": PRINT_END_UNEXPLAINED},
    PrinterProvider.ELEGOO_CENTAURI: {"2": None},
    PrinterProvider.ULTIMAKER: {"Failed": None},
}


class TestReportedError:
    def test_every_provider_declares_what_a_bare_failure_proves(self):
        assert set(BARE_FAILURE) == set(PrinterProvider)

    @pytest.mark.parametrize(("provider", "error"), BARE_FAILURE.items())
    def test_reads_a_failure_without_a_reason(self, provider, error):
        assert reported_error(provider, {"state": "error", "message": ""}) == error

    @pytest.mark.parametrize("provider", list(PrinterProvider))
    def test_keeps_the_reason_a_printer_gives(self, provider):
        assert reported_error(provider, {"message": "clog"}) == "clog"


class TestHistoryError:
    def test_every_provider_with_a_history_declares_its_failed_endings(self):
        assert set(FAILED_IN_HISTORY) == {
            provider
            for provider in PrinterProvider
            if capabilities_for_provider(provider).supports(Capability.PRINT_HISTORY)
        }

    @pytest.mark.parametrize(
        ("provider", "status", "error"),
        [
            (provider, status, error)
            for provider, endings in FAILED_IN_HISTORY.items()
            for status, error in endings.items()
        ],
    )
    def test_reads_a_failed_ending(self, provider, status, error):
        assert history_error(provider, status) == error

    def test_keeps_each_word_to_its_own_provider(self):
        assert history_error(PrinterProvider.ULTIMAKER, "failure") is None


class TestProviderFailureCategory:
    @pytest.mark.parametrize(
        ("provider", "message", "category"),
        [
            (PrinterProvider.BAMBU_LAN, 0x07008011, FailureCategory.FILAMENT_RUNOUT),
            (PrinterProvider.BAMBU_LAN, 0x18078011, FailureCategory.FILAMENT_RUNOUT),
            (PrinterProvider.BAMBU_LAN, 0x07008010, FailureCategory.UNKNOWN),
            (PrinterProvider.BAMBU_LAN, "07008011", FailureCategory.UNKNOWN),
            (PrinterProvider.OCTOPRINT, 0x07008011, FailureCategory.UNKNOWN),
            (
                PrinterProvider.MOONRAKER,
                "Heater extruder not heating at expected rate\nHint",
                FailureCategory.FIRMWARE_ERROR,
            ),
            (
                PrinterProvider.MOONRAKER,
                "user report: thermal runaway?",
                FailureCategory.UNKNOWN,
            ),
            (
                PrinterProvider.MOONRAKER,
                "MCU 'mcu' shutdown: Timer too close\nThis often indicates the host "
                "computer is overloaded.",
                FailureCategory.FIRMWARE_ERROR,
            ),
            (
                PrinterProvider.MOONRAKER,
                "Previous MCU 'toolhead' shutdown: ADC out of range",
                FailureCategory.FIRMWARE_ERROR,
            ),
            (
                PrinterProvider.MOONRAKER,
                "Lost communication with MCU 'mcu'",
                FailureCategory.FIRMWARE_ERROR,
            ),
            (
                PrinterProvider.MOONRAKER,
                "MCU 'mcu' shutdown: Command request",
                FailureCategory.UNKNOWN,
            ),
            (
                PrinterProvider.MOONRAKER,
                "Previous MCU 'mcu' shutdown: Command request",
                FailureCategory.UNKNOWN,
            ),
            (
                PrinterProvider.MOONRAKER,
                "note: MCU 'mcu' shutdown: Timer too close",
                FailureCategory.UNKNOWN,
            ),
            (
                PrinterProvider.OCTOPRINT,
                "MCU 'mcu' shutdown: Timer too close",
                FailureCategory.UNKNOWN,
            ),
            (PrinterProvider.PRUSALINK, None, FailureCategory.UNKNOWN),
            (None, None, FailureCategory.UNKNOWN),
        ],
    )
    def test_classifies_evidence(self, provider, message, category):
        assert from_provider(provider, {"message": message}) is category
