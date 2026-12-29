"""PrintStash may not claim more about a printer than somebody has seen.

Most machines in the catalog have only met an emulator. The registry is the one
place that says so, for the public table and for the settings of a printer, and
it also names the machines PrintStash can send to when the firmware reports a
model. A code nobody listed must stay unknown, because the answer decides whether
a start command may leave for that machine.
"""

from __future__ import annotations

import pytest

from printstash_core.printers.catalog import PROVIDER_DEFINITIONS, SETUP_OPTIONS
from printstash_core.printers.evidence import (
    LAN_QUEUE_PROVIDERS,
    MACHINES,
    RAISED_EVIDENCE,
    EvidenceLevel,
    Machine,
    actions,
    evidence,
    evidence_table,
    identify,
    queue_machines,
    weakest_evidence,
)
from printstash_core.printers.models import Capability, ProviderId

CONTROLS = {
    Capability.UPLOAD,
    Capability.START,
    Capability.PAUSE,
    Capability.RESUME,
    Capability.CANCEL,
}


def machine(key: str) -> Machine:
    return next(item for item in MACHINES if item.key == key)


class TestEvidenceRegistry:
    def test_starts_with_emulators_only(self) -> None:
        assert not RAISED_EVIDENCE
        assert {
            evidence(item, action) for item in MACHINES for action in actions(item)
        } == {EvidenceLevel.EMULATOR_ONLY}

    def test_every_setup_option_has_a_machine(self) -> None:
        covered = {(item.provider_id, item.variant) for item in MACHINES}

        assert {
            (option.provider_id, option.variant) for option in SETUP_OPTIONS
        } == covered

    def test_machine_keys_are_unique(self) -> None:
        assert len({item.key for item in MACHINES}) == len(MACHINES)

    def test_raises_one_action_of_one_machine(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setitem(
            RAISED_EVIDENCE,
            ("flashforge_5m", Capability.START),
            EvidenceLevel.USER_REPORT,
        )

        assert (
            evidence(machine("flashforge_5m"), Capability.START)
            is EvidenceLevel.USER_REPORT
        )
        assert (
            evidence(machine("flashforge_5m"), Capability.PAUSE)
            is EvidenceLevel.EMULATOR_ONLY
        )
        assert (
            evidence(machine("flashforge_5m_pro"), Capability.START)
            is EvidenceLevel.EMULATOR_ONLY
        )

    def test_refuses_evidence_for_an_absent_action(self) -> None:
        with pytest.raises(ValueError, match="flashforge_ad5x"):
            evidence(machine("flashforge_ad5x"), Capability.START)


class TestActions:
    @pytest.mark.parametrize(
        "item",
        [
            item
            for provider in sorted(LAN_QUEUE_PROVIDERS)
            for item in queue_machines(provider)
        ],
        ids=lambda item: item.key,
    )
    def test_queue_machine_accepts_controls(self, item: Machine) -> None:
        assert set(actions(item)) == {Capability.LIVE_STATUS, *CONTROLS}

    def test_status_machine_accepts_no_control(self) -> None:
        assert actions(machine("creality_lan_k2")) == (Capability.LIVE_STATUS,)

    def test_other_providers_follow_the_catalog(self) -> None:
        supported = PROVIDER_DEFINITIONS[ProviderId.PRUSALINK].capabilities.supported

        assert set(actions(machine("prusalink"))) == supported & {
            Capability.LIVE_STATUS,
            *CONTROLS,
        }


class TestQueueMachines:
    @pytest.mark.parametrize(
        ("provider_id", "labels"),
        [
            pytest.param(
                ProviderId.FLASHFORGE,
                ["Flashforge Adventurer 5M", "Flashforge Adventurer 5M Pro"],
                id="flashforge",
            ),
            pytest.param(
                ProviderId.CREALITY_LAN,
                ["Creality K1", "Creality K1 Max", "Creality K1C"],
                id="creality",
            ),
            pytest.param(ProviderId.DUET, ["Duet 3 SBC"], id="duet"),
            pytest.param(ProviderId.RAISE3D, ["Raise3D Pro2"], id="raise3d"),
            pytest.param(
                ProviderId.ULTIMAKER,
                ["UltiMaker 3", "UltiMaker 3 Extended", "UltiMaker S5"],
                id="ultimaker",
            ),
            pytest.param(ProviderId.PRUSALINK, [], id="queue-without-permission"),
        ],
    )
    def test_names_machines_that_need_permission(
        self, provider_id: ProviderId, labels: list[str]
    ) -> None:
        assert [item.label for item in queue_machines(provider_id)] == labels

    def test_covers_every_status_only_provider(self) -> None:
        assert LAN_QUEUE_PROVIDERS == {
            provider_id
            for provider_id, definition in PROVIDER_DEFINITIONS.items()
            if not definition.capabilities.supports(Capability.START)
        }


class TestIdentify:
    @pytest.mark.parametrize(
        ("provider_id", "code", "key"),
        [
            pytest.param(ProviderId.FLASHFORGE, "0023", "flashforge_5m", id="5m"),
            pytest.param(
                ProviderId.FLASHFORGE, "0024", "flashforge_5m_pro", id="5m-pro"
            ),
            pytest.param(ProviderId.FLASHFORGE, "0026", "flashforge_ad5x", id="ad5x"),
            pytest.param(ProviderId.CREALITY_LAN, "K1 Max", "creality_k1_max", id="k1"),
            pytest.param(
                ProviderId.CREALITY_LAN, "F008", "creality_lan_k2_plus", id="k2"
            ),
        ],
    )
    def test_recognises_a_reported_model(
        self, provider_id: ProviderId, code: str, key: str
    ) -> None:
        found = identify(provider_id, code)

        assert found is not None
        assert found.key == key

    @pytest.mark.parametrize(
        ("provider_id", "code"),
        [
            pytest.param(ProviderId.FLASHFORGE, "0099", id="unlisted"),
            pytest.param(ProviderId.CREALITY_LAN, "K1 SE", id="similar-name"),
            pytest.param(ProviderId.FLASHFORGE, "K1", id="other-provider"),
        ],
    )
    def test_leaves_an_unlisted_model_unknown(
        self, provider_id: ProviderId, code: str
    ) -> None:
        assert identify(provider_id, code) is None


class TestEvidenceTable:
    def test_lists_every_machine_once(self) -> None:
        rows = evidence_table().splitlines()

        assert len(rows) == len(MACHINES) + 2
        assert (
            "| Flashforge Adventurer 5M | Emulator | Emulator | Emulator "
            "| Emulator | Emulator | Emulator |" in rows
        )
        assert "| Flashforge AD5X | Emulator | No | No | No | No | No |" in rows

    def test_shows_a_raised_level(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setitem(
            RAISED_EVIDENCE,
            ("raise3d_pro2", Capability.LIVE_STATUS),
            EvidenceLevel.HARDWARE_VALIDATED,
        )

        assert (
            "| Raise3D Pro2 | Real printer | Emulator | Emulator "
            "| Emulator | Emulator | Emulator |" in evidence_table().splitlines()
        )


class TestWeakestEvidence:
    def test_keeps_the_lowest_level(self, monkeypatch: pytest.MonkeyPatch) -> None:
        machines = queue_machines(ProviderId.FLASHFORGE)
        for item, level in zip(
            machines,
            (EvidenceLevel.HARDWARE_VALIDATED, EvidenceLevel.USER_REPORT),
            strict=True,
        ):
            monkeypatch.setitem(RAISED_EVIDENCE, (item.key, Capability.START), level)

        assert weakest_evidence(machines, Capability.START) is EvidenceLevel.USER_REPORT
