"""Pure printer-provider catalog shared by product adapters and code generation."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Any, Mapping

from .models import (
    Capability,
    PrintArtifactFormat,
    PrinterControl,
    ProviderCapabilities,
    ProviderId,
)


class ConfigValueKind(StrEnum):
    """UI-neutral input kinds for provider configuration."""

    URL = "url"
    HOST = "host"
    TEXT = "text"
    SECRET = "secret"
    CHOICE = "choice"


@dataclass(frozen=True)
class ConfigField:
    """One neutral provider configuration field."""

    name: str
    value_kind: ConfigValueKind
    required: bool = True
    choices: tuple[str, ...] = ()


@dataclass(frozen=True)
class SetupOption:
    """A user-facing setup option mapped to a transport and optional variant."""

    kind: str
    provider_id: ProviderId
    label: str
    description: str
    variant: str | None = None


@dataclass(frozen=True)
class ProviderDefinition:
    """Capabilities and configuration vocabulary for one shared provider."""

    provider_id: ProviderId
    capabilities: ProviderCapabilities
    config_fields: tuple[ConfigField, ...]


def _capabilities(
    *supported: Capability,
    controls: tuple[PrinterControl, ...] = (),
    support_notes: tuple[str, ...] = (),
    requires_ready_before_send: bool = False,
    refuses_start_over_print: bool = False,
    accepted_print_formats: tuple[PrintArtifactFormat, ...] = (),
) -> ProviderCapabilities:
    return ProviderCapabilities(
        supported=frozenset(supported),
        controls=frozenset(controls),
        support_notes=support_notes,
        requires_ready_before_send=requires_ready_before_send,
        refuses_start_over_print=refuses_start_over_print,
        accepted_print_formats=frozenset(accepted_print_formats),
    )


_CONTROL_AND_STATUS = (
    Capability.START,
    Capability.PAUSE,
    Capability.RESUME,
    Capability.CANCEL,
    Capability.LIVE_STATUS,
)


PROVIDER_DEFINITIONS: Mapping[ProviderId, ProviderDefinition] = MappingProxyType(
    {
        ProviderId.MOONRAKER: ProviderDefinition(
            provider_id=ProviderId.MOONRAKER,
            capabilities=_capabilities(
                *Capability,
                controls=(PrinterControl.SKIP_OBJECT,),
                accepted_print_formats=(PrintArtifactFormat.GCODE_TEXT,),
            ),
            config_fields=(
                ConfigField("base_url", ConfigValueKind.URL),
                ConfigField("api_key", ConfigValueKind.SECRET, required=False),
                ConfigField("variant", ConfigValueKind.TEXT, required=False),
            ),
        ),
        ProviderId.BAMBU_LAN: ProviderDefinition(
            provider_id=ProviderId.BAMBU_LAN,
            capabilities=_capabilities(
                *_CONTROL_AND_STATUS,
                Capability.UPLOAD,
                Capability.LIST_FILES,
                Capability.DELETE_FILE,
                Capability.MATERIAL_STATE,
                controls=(PrinterControl.LIGHT, PrinterControl.SPEED_PROFILE),
                support_notes=(
                    "Raw G-code controls and measured filament consumption are unavailable.",
                ),
                requires_ready_before_send=True,
                accepted_print_formats=(PrintArtifactFormat.GCODE_TEXT,),
            ),
            config_fields=(
                ConfigField("host", ConfigValueKind.HOST),
                ConfigField("serial", ConfigValueKind.TEXT),
                ConfigField("access_code", ConfigValueKind.SECRET),
            ),
        ),
        ProviderId.PRUSALINK: ProviderDefinition(
            provider_id=ProviderId.PRUSALINK,
            capabilities=_capabilities(
                *_CONTROL_AND_STATUS,
                Capability.UPLOAD,
                Capability.LIST_FILES,
                Capability.DELETE_FILE,
                Capability.SERVER_INFO,
                support_notes=(
                    "Raw G-code controls and measured filament consumption are unavailable.",
                ),
                accepted_print_formats=(
                    PrintArtifactFormat.GCODE_TEXT,
                    PrintArtifactFormat.BGCODE_BINARY,
                ),
                refuses_start_over_print=True,
            ),
            config_fields=(
                ConfigField("base_url", ConfigValueKind.URL),
                ConfigField(
                    "auth_mode",
                    ConfigValueKind.CHOICE,
                    choices=("digest", "api_key"),
                ),
                ConfigField("username", ConfigValueKind.TEXT, required=False),
                ConfigField("password", ConfigValueKind.SECRET, required=False),
                ConfigField("api_key", ConfigValueKind.SECRET, required=False),
            ),
        ),
        ProviderId.OCTOPRINT: ProviderDefinition(
            provider_id=ProviderId.OCTOPRINT,
            capabilities=_capabilities(
                *_CONTROL_AND_STATUS,
                Capability.UPLOAD,
                Capability.LIST_FILES,
                Capability.DELETE_FILE,
                Capability.SERVER_INFO,
                Capability.PRINT_HISTORY,
                support_notes=(
                    "Raw G-code controls and measured filament consumption are unavailable.",
                    "Print history keeps only the latest run of each file, and counts a "
                    "cancel as a failure.",
                ),
                refuses_start_over_print=True,
                accepted_print_formats=(PrintArtifactFormat.GCODE_TEXT,),
            ),
            config_fields=(
                ConfigField("base_url", ConfigValueKind.URL),
                ConfigField("api_key", ConfigValueKind.SECRET),
            ),
        ),
        ProviderId.ULTIMAKER: ProviderDefinition(
            provider_id=ProviderId.ULTIMAKER,
            capabilities=_capabilities(
                Capability.LIVE_STATUS, Capability.PRINT_HISTORY
            ),
            config_fields=(ConfigField("base_url", ConfigValueKind.URL),),
        ),
        ProviderId.RAISE3D: ProviderDefinition(
            provider_id=ProviderId.RAISE3D,
            capabilities=_capabilities(Capability.LIVE_STATUS),
            config_fields=(
                ConfigField("base_url", ConfigValueKind.URL),
                ConfigField("password", ConfigValueKind.SECRET),
            ),
        ),
        ProviderId.DUET: ProviderDefinition(
            provider_id=ProviderId.DUET,
            capabilities=_capabilities(Capability.LIVE_STATUS),
            config_fields=(
                ConfigField("base_url", ConfigValueKind.URL),
                ConfigField("password", ConfigValueKind.SECRET, required=False),
            ),
        ),
        ProviderId.CREALITY_LAN: ProviderDefinition(
            provider_id=ProviderId.CREALITY_LAN,
            capabilities=_capabilities(
                Capability.LIVE_STATUS, Capability.PRINT_HISTORY
            ),
            config_fields=(ConfigField("base_url", ConfigValueKind.URL),),
        ),
        ProviderId.FLASHFORGE: ProviderDefinition(
            provider_id=ProviderId.FLASHFORGE,
            capabilities=_capabilities(Capability.LIVE_STATUS),
            config_fields=(
                ConfigField("base_url", ConfigValueKind.URL),
                ConfigField("serial", ConfigValueKind.TEXT),
                ConfigField("check_code", ConfigValueKind.SECRET),
            ),
        ),
        ProviderId.ELEGOO_CENTAURI: ProviderDefinition(
            provider_id=ProviderId.ELEGOO_CENTAURI,
            capabilities=_capabilities(
                *_CONTROL_AND_STATUS,
                Capability.SERVER_INFO,
                Capability.UPLOAD,
                Capability.PRINT_HISTORY,
                support_notes=(
                    "Centauri Carbon uses local SDCP; Carbon 2 uses local authenticated MQTT.",
                    "Upload runs over plain HTTP, independent of the SDCP/MQTT control channel.",
                    "Print history is read only while the printer is not printing.",
                    "File inventory and deletion remain unavailable.",
                ),
                accepted_print_formats=(PrintArtifactFormat.GCODE_TEXT,),
            ),
            config_fields=(
                ConfigField("host", ConfigValueKind.HOST),
                ConfigField(
                    "model",
                    ConfigValueKind.CHOICE,
                    choices=(
                        "elegoo_centauri_carbon",
                        "elegoo_centauri_carbon_2",
                    ),
                ),
                ConfigField("access_code", ConfigValueKind.SECRET, required=False),
                ConfigField("mainboard_id", ConfigValueKind.TEXT, required=False),
            ),
        ),
    }
)


SETUP_OPTIONS: tuple[SetupOption, ...] = (
    SetupOption(
        kind="moonraker",
        provider_id=ProviderId.MOONRAKER,
        label="Moonraker / Klipper",
        description="Generic Klipper printer using Moonraker.",
    ),
    SetupOption(
        kind="anycubic_rinkhals",
        provider_id=ProviderId.MOONRAKER,
        variant="anycubic_rinkhals",
        label="Anycubic with Rinkhals",
        description="Kobra printers with Rinkhals installed. Stock firmware cannot connect.",
    ),
    SetupOption(
        kind="bambu_lan",
        provider_id=ProviderId.BAMBU_LAN,
        label="Bambu LAN",
        description="Local-network connection using serial and access code.",
    ),
    SetupOption(
        kind="creality_k2",
        provider_id=ProviderId.MOONRAKER,
        variant="creality_k2",
        label="Creality K2 family",
        description="K2, K2 Pro and K2 Plus with stock firmware, no root. Port 7125 or 4408.",
    ),
    SetupOption(
        kind="creality_lan",
        provider_id=ProviderId.CREALITY_LAN,
        label="Creality LAN",
        description="Local monitoring with stock firmware for K1, K1 Max, K1C, K2, K2 Pro, K2 Plus, K3, Hi and Ender-3 V3 KE.",
    ),
    SetupOption(
        kind="duet",
        provider_id=ProviderId.DUET,
        label="Duet 3 SBC",
        description="Local monitoring through Duet Software Framework in SBC mode.",
    ),
    SetupOption(
        kind="elegoo_centauri_carbon",
        provider_id=ProviderId.ELEGOO_CENTAURI,
        variant="elegoo_centauri_carbon",
        label="Elegoo Centauri Carbon",
        description="Local SDCP monitoring, controls and file upload.",
    ),
    SetupOption(
        kind="elegoo_centauri_carbon_2",
        provider_id=ProviderId.ELEGOO_CENTAURI,
        variant="elegoo_centauri_carbon_2",
        label="Elegoo Centauri Carbon 2",
        description="Local MQTT monitoring and controls; enable LAN Only on printer first.",
    ),
    SetupOption(
        kind="elegoo_neptune4",
        provider_id=ProviderId.MOONRAKER,
        variant="elegoo_neptune4",
        label="Elegoo Neptune 4 family",
        description="Neptune 4, Pro, Plus, or Max using its Moonraker service.",
    ),
    SetupOption(
        kind="flashforge",
        provider_id=ProviderId.FLASHFORGE,
        label="Flashforge",
        description="Local monitoring for Adventurer 5M, 5M Pro, AD5X, Creator 5 and Creator 5 Pro.",
    ),
    SetupOption(
        kind="octoprint",
        provider_id=ProviderId.OCTOPRINT,
        label="OctoPrint",
        description="Local OctoPrint/OctoPi instance using an API key.",
    ),
    SetupOption(
        kind="prusalink",
        provider_id=ProviderId.PRUSALINK,
        label="PrusaLink",
        description="Local Prusa FDM connection.",
    ),
    SetupOption(
        kind="qidi",
        provider_id=ProviderId.MOONRAKER,
        variant="qidi",
        label="QIDI",
        description="QIDI printers with stock firmware. Choose the printer model below.",
    ),
    SetupOption(
        kind="raise3d",
        provider_id=ProviderId.RAISE3D,
        label="Raise3D",
        description="Local monitoring for Pro2 with the RaiseTouch developer API enabled.",
    ),
    SetupOption(
        kind="ratrig_ratos",
        provider_id=ProviderId.MOONRAKER,
        variant="ratrig_ratos",
        label="RatRig with RatOS",
        description="Connect to Moonraker on a RatOS printer.",
    ),
    SetupOption(
        kind="snapmaker_u1",
        provider_id=ProviderId.MOONRAKER,
        variant="snapmaker_u1",
        label="Snapmaker U1",
        description="Moonraker connection with total filament use across tools.",
    ),
    SetupOption(
        kind="sovol_sv06_ace",
        provider_id=ProviderId.MOONRAKER,
        variant="sovol_sv06_ace",
        label="Sovol SV06 ACE family",
        description="SV06 ACE and SV06 Plus ACE using Moonraker.",
    ),
    SetupOption(
        kind="sovol_sv08",
        provider_id=ProviderId.MOONRAKER,
        variant="sovol_sv08",
        label="Sovol SV08 family",
        description="SV08 and SV08 MAX using Moonraker.",
    ),
    SetupOption(
        kind="sovol_zero",
        provider_id=ProviderId.MOONRAKER,
        variant="sovol_zero",
        label="Sovol Zero",
        description="Connect to the Sovol Zero Moonraker service.",
    ),
    SetupOption(
        kind="ultimaker",
        provider_id=ProviderId.ULTIMAKER,
        label="UltiMaker",
        description="Local monitoring for UltiMaker 3, 3 Extended and S5.",
    ),
    SetupOption(
        kind="voron_moonraker",
        provider_id=ProviderId.MOONRAKER,
        variant="voron_moonraker",
        label="Voron with Moonraker",
        description="Requires a running Moonraker service.",
    ),
)


def catalog_document() -> dict[str, Any]:
    """Return a deterministic JSON-compatible representation of the catalog."""

    providers: dict[str, Any] = {}
    for provider_id in ProviderId:
        definition = PROVIDER_DEFINITIONS[provider_id]
        providers[provider_id.value] = {
            "capabilities": [
                capability.value
                for capability in Capability
                if definition.capabilities.supports(capability)
            ],
            "controls": [
                control.value
                for control in PrinterControl
                if definition.capabilities.offers(control)
            ],
            "supportNotes": list(definition.capabilities.support_notes),
            "requiresReadyBeforeSend": (
                definition.capabilities.requires_ready_before_send
            ),
            "refusesStartOverPrint": definition.capabilities.refuses_start_over_print,
            "acceptedPrintFormats": [
                artifact_format.value
                for artifact_format in PrintArtifactFormat
                if definition.capabilities.accepts_format(artifact_format)
            ],
            "configFields": [
                {
                    "name": config.name,
                    "kind": config.value_kind.value,
                    "required": config.required,
                    "choices": list(config.choices),
                }
                for config in definition.config_fields
            ],
        }

    return {
        "schemaVersion": 1,
        "capabilities": [capability.value for capability in Capability],
        "controls": [control.value for control in PrinterControl],
        "printArtifactFormats": [
            artifact_format.value for artifact_format in PrintArtifactFormat
        ],
        "providers": providers,
        "setupOptions": [
            {
                "value": option.kind,
                "provider": option.provider_id.value,
                "variant": option.variant,
                "label": option.label,
                "description": option.description,
            }
            for option in SETUP_OPTIONS
        ],
    }
