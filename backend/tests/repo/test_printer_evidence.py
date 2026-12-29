"""The public guide claims about each printer only what the registry holds.

People decide from that table whether to let PrintStash heat a machine. A table
written by hand drifts, and "Real printer" must point at a recorded test.
"""

from __future__ import annotations

import re

import pytest
from printstash_core.printers import Capability
from printstash_core.printers.evidence import (
    MACHINES,
    EvidenceLevel,
    evidence_table,
)
from printstash_core.printers.evidence import (
    RAISED_EVIDENCE as RAISED,
)

from tests.paths import REPO_ROOT

GUIDE = REPO_ROOT / "docs/provider-support.md"
LOG_HEADER = "| Provider | Model | Firmware | Date | Tester | Result | Notes |"


def _published_table(guide: str) -> str:
    blocks = re.findall(
        r"<!-- evidence:start -->\n\n(.*?)\n\n<!-- evidence:end -->", guide, re.DOTALL
    )
    assert len(blocks) == 1, "The guide needs exactly one evidence block"
    return blocks[0]


def _logged_models(guide: str) -> set[str]:
    assert guide.count(LOG_HEADER) == 1, "The hardware validation log was not found"
    rows = guide.split(LOG_HEADER, 1)[1].lstrip("\n").split("\n\n", 1)[0]
    return {row.split("|")[2].strip() for row in rows.splitlines()[1:]} - {""}


def _unlogged(
    raised: dict[tuple[str, Capability], EvidenceLevel], guide: str
) -> set[str]:
    labels = {machine.key: machine.label for machine in MACHINES}
    claimed = {
        labels[key]
        for (key, _action), level in raised.items()
        if level is EvidenceLevel.HARDWARE_VALIDATED
    }
    return claimed - _logged_models(guide)


class TestPublishedEvidence:
    def test_guide_repeats_the_registry(self) -> None:
        published = _published_table(GUIDE.read_text(encoding="utf-8"))

        assert published == evidence_table(), (
            "Paste the output of printstash_core.printers.evidence.evidence_table() "
            "between the evidence markers of docs/provider-support.md"
        )

    def test_real_printer_claims_are_logged(self) -> None:
        assert _unlogged(RAISED, GUIDE.read_text(encoding="utf-8")) == set()

    @pytest.mark.parametrize(
        ("level", "logged", "expected"),
        [
            (EvidenceLevel.HARDWARE_VALIDATED, "Raise3D Pro2 Plus", {"Raise3D Pro2"}),
            (EvidenceLevel.HARDWARE_VALIDATED, "Raise3D Pro2", set()),
            (EvidenceLevel.USER_REPORT, "", set()),
        ],
        ids=["another-model-logged", "logged", "user-report"],
    )
    def test_only_a_claim_without_its_entry_is_found(
        self, level: EvidenceLevel, logged: str, expected: set[str]
    ) -> None:
        guide = (
            f"{LOG_HEADER}\n| --- | --- | --- | --- | --- | --- | --- |\n"
            f"| Raise3D | {logged} | 1.0 | 2030-01-01 | Tester | Pass | |\n\nAfter\n"
        )

        found = _unlogged({("raise3d_pro2", Capability.START): level}, guide)

        assert found == expected
