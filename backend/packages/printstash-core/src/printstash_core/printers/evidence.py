"""What has been tried on each machine, and which machines accept a LAN queue."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Literal, get_args

from .catalog import PROVIDER_DEFINITIONS, SETUP_OPTIONS
from .models import Capability, ProviderId


class EvidenceLevel(StrEnum):
    """Who has seen an action work, from the weakest claim to the strongest."""

    EMULATOR_ONLY = "emulator_only"
    USER_REPORT = "user_report"
    HARDWARE_VALIDATED = "hardware_validated"


@dataclass(frozen=True)
class Machine:
    """One row of the evidence registry: a machine or a generic connection.

    ``codes`` are the models its firmware reports. ``lan_queue`` marks a machine
    that receives commands only after somebody allows them for that printer.
    """

    key: str
    provider_id: ProviderId
    label: str
    variant: str | None = None
    codes: frozenset[str] = frozenset()
    lan_queue: bool = False


TrackedAction = Literal[
    Capability.LIVE_STATUS,
    Capability.UPLOAD,
    Capability.START,
    Capability.PAUSE,
    Capability.RESUME,
    Capability.CANCEL,
]
ACTIONS: tuple[TrackedAction, ...] = get_args(TrackedAction)

LAN_QUEUE_PROVIDERS = frozenset(
    {
        ProviderId.CREALITY_LAN,
        ProviderId.DUET,
        ProviderId.FLASHFORGE,
        ProviderId.RAISE3D,
        ProviderId.ULTIMAKER,
    }
)


def _lan(
    key: str,
    provider_id: ProviderId,
    label: str,
    *codes: str,
    queue: bool = False,
) -> Machine:
    return Machine(key, provider_id, label, codes=frozenset(codes), lan_queue=queue)


_FLASHFORGE = ProviderId.FLASHFORGE
_CREALITY = ProviderId.CREALITY_LAN
_ULTIMAKER = ProviderId.ULTIMAKER

MACHINES: tuple[Machine, ...] = (
    *(
        Machine(option.kind, option.provider_id, option.label, option.variant)
        for option in SETUP_OPTIONS
        if option.provider_id not in LAN_QUEUE_PROVIDERS
    ),
    _lan("creality_k1", _CREALITY, "Creality K1", "K1", queue=True),
    _lan("creality_k1_max", _CREALITY, "Creality K1 Max", "K1 Max", queue=True),
    _lan("creality_k1c", _CREALITY, "Creality K1C", "K1C", queue=True),
    _lan("creality_lan_k2", _CREALITY, "Creality K2 with Creality LAN", "F021"),
    _lan("creality_lan_k2_pro", _CREALITY, "Creality K2 Pro with Creality LAN", "F012"),
    _lan(
        "creality_lan_k2_plus", _CREALITY, "Creality K2 Plus with Creality LAN", "F008"
    ),
    _lan("creality_k3", _CREALITY, "Creality K3", "F039"),
    _lan("creality_hi", _CREALITY, "Creality Hi", "F018"),
    _lan("creality_ender3_v3_ke", _CREALITY, "Creality Ender-3 V3 KE", "F005"),
    _lan("duet3_sbc", ProviderId.DUET, "Duet 3 SBC", queue=True),
    _lan("flashforge_5m", _FLASHFORGE, "Flashforge Adventurer 5M", "0023", queue=True),
    _lan(
        "flashforge_5m_pro",
        _FLASHFORGE,
        "Flashforge Adventurer 5M Pro",
        "0024",
        queue=True,
    ),
    _lan("flashforge_ad5x", _FLASHFORGE, "Flashforge AD5X", "0026"),
    _lan("flashforge_creator5", _FLASHFORGE, "Flashforge Creator 5", "0028"),
    _lan("flashforge_creator5_pro", _FLASHFORGE, "Flashforge Creator 5 Pro", "0029"),
    _lan("ultimaker_3", _ULTIMAKER, "UltiMaker 3", queue=True),
    _lan("ultimaker_3_extended", _ULTIMAKER, "UltiMaker 3 Extended", queue=True),
    _lan("ultimaker_s5", _ULTIMAKER, "UltiMaker S5", queue=True),
    _lan("raise3d_pro2", ProviderId.RAISE3D, "Raise3D Pro2", queue=True),
)

RAISED_EVIDENCE: dict[tuple[str, Capability], EvidenceLevel] = {}
"""Actions with more than an emulator behind them, by machine key.

``HARDWARE_VALIDATED`` needs a row for the machine in the hardware validation
log of ``docs/provider-support.md``.
"""

_TABLE_CELLS = {
    EvidenceLevel.EMULATOR_ONLY: "Emulator",
    EvidenceLevel.USER_REPORT: "User report",
    EvidenceLevel.HARDWARE_VALIDATED: "Real printer",
}


def actions(machine: Machine) -> tuple[Capability, ...]:
    """The tracked actions PrintStash can perform on a machine."""
    if machine.lan_queue:
        return ACTIONS
    capabilities = PROVIDER_DEFINITIONS[machine.provider_id].capabilities
    return tuple(action for action in ACTIONS if capabilities.supports(action))


def evidence(machine: Machine, action: Capability) -> EvidenceLevel:
    if action not in actions(machine):
        raise ValueError(f"{machine.key} has no {action.value} action")
    return RAISED_EVIDENCE.get((machine.key, action), EvidenceLevel.EMULATOR_ONLY)


def weakest_evidence(
    machines: tuple[Machine, ...], action: Capability
) -> EvidenceLevel:
    """The level that holds for all of them, when the exact machine is unknown."""
    levels = list(EvidenceLevel)
    return min((evidence(item, action) for item in machines), key=levels.index)


def queue_machines(provider_id: ProviderId) -> tuple[Machine, ...]:
    """The machines of a provider that need permission before a command."""
    return tuple(
        item for item in MACHINES if item.provider_id is provider_id and item.lan_queue
    )


def identify(provider_id: ProviderId, code: str) -> Machine | None:
    """The machine a firmware model code names, or ``None`` when nobody listed it."""
    return next(
        (
            item
            for item in MACHINES
            if item.provider_id is provider_id and code in item.codes
        ),
        None,
    )


def evidence_table() -> str:
    """Render the public Markdown table of ``docs/provider-support.md``."""
    rows = [
        "| Printer or connection | Status | Send | Start | Pause | Resume | Cancel |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for item in MACHINES:
        available = actions(item)
        cells = [
            _TABLE_CELLS[evidence(item, action)] if action in available else "No"
            for action in ACTIONS
        ]
        rows.append(f"| {' | '.join([item.label, *cells])} |")
    return "\n".join(rows)
