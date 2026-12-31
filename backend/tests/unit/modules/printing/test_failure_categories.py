"""Stable provider evidence determines a failure category."""

import pytest

from app.db.models import FailureCategory, PrinterProvider
from app.modules.printing.failure_categories import from_provider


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
