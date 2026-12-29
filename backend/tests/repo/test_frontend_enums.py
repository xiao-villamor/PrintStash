"""The frontend's closed sets match the backend's enums.

The client switches over a Job's kind, a lane, a derivative kind and a Library
source kind. Each is a TypeScript union spelling out the backend enum by hand;
if one drifts, the client either rejects a real value at the type level or
keeps a branch for one that no longer exists.
"""

from __future__ import annotations

import json
import re
from enum import Enum
from pathlib import Path

import pytest
from printstash_core.printers import PrintStage
from printstash_core.printers.bambu_ams import AmsModel
from printstash_core.printers.bambu_device import SpeedProfile
from printstash_core.printers.bambu_faults import (
    FaultCause,
    FaultPart,
    FaultSeverity,
    MaintenanceTask,
)
from printstash_core.printers.bambu_nozzles import NozzleSide
from printstash_core.printers.bambu_start_options import StartOption
from printstash_core.printers.bambu_storage import CardFolder

from app.db.models import (
    DerivativeKind,
    DesignVersionOrigin,
    JobKind,
    LaneName,
    LibrarySourceKind,
    MaterialPresenceBasis,
    MaterialSource,
    NotificationFailure,
    NotificationTarget,
)
from app.modules.printing.connection_problems import ConnectionProblem
from tests.paths import REPO_ROOT

MODELS_TS = REPO_ROOT / "frontend/src/types/models.ts"
CONFIG_TS = REPO_ROOT / "frontend/src/types/config.ts"
NOTIFICATIONS_TS = REPO_ROOT / "frontend/src/types/notifications.ts"
PRINTERS_TS = REPO_ROOT / "frontend/src/types/printers.ts"
OBSERVED = REPO_ROOT / "frontend/src/features/printers/observed/messages/en.json"


def _union(name: str, source_file: Path = MODELS_TS) -> set[str]:
    source = re.sub(r"//[^\n]*|/\*.*?\*/", " ", source_file.read_text(), flags=re.S)
    match = re.search(rf"^\s*export type {name}\s*=\s*\|?([^;]*);", source, re.M)
    assert match is not None, f"{name} is not declared in {source_file.name}"
    values: set[str] = set()
    for member in match.group(1).split("|"):
        literal = re.fullmatch(r"""(["'])([a-zA-Z0-9_.-]+)\1""", member.strip())
        assert literal is not None, (
            f"{name}: expected a string literal, got {member.strip()!r}"
        )
        value = literal.group(2)
        assert value not in values, f"{name}: duplicate value {value!r}"
        values.add(value)
    return values


class TestUnions:
    @pytest.mark.parametrize(
        "enum", [JobKind, LaneName, DerivativeKind, DesignVersionOrigin], ids=str
    )
    def test_lists_exactly_the_enums_values(self, enum: type[Enum]) -> None:
        assert _union(enum.__name__) == {member.value for member in enum}

    def test_library_source_kind_lists_exactly_the_enums_values(self) -> None:
        # ``frontend/src/lib/storage-transports.ts`` is exhaustive over this
        # union, so a new transport also needs its picker label there.
        assert _union("LibrarySourceKind", CONFIG_TS) == {
            member.value for member in LibrarySourceKind
        }

    @pytest.mark.parametrize(
        "enum",
        [
            PrintStage,
            AmsModel,
            FaultSeverity,
            FaultPart,
            FaultCause,
            MaintenanceTask,
            NozzleSide,
            MaterialSource,
            MaterialPresenceBasis,
        ],
        ids=str,
    )
    def test_lists_exactly_what_a_printer_reports(self, enum: type[Enum]) -> None:
        assert _union(enum.__name__, PRINTERS_TS) == {member.value for member in enum}

    @pytest.mark.parametrize("enum", [StartOption, SpeedProfile, CardFolder], ids=str)
    def test_lists_exactly_what_a_printer_can_be_asked(self, enum: type[Enum]) -> None:
        assert _union(enum.__name__, PRINTERS_TS) == {member.value for member in enum}

    @pytest.mark.parametrize("enum", [NotificationTarget, NotificationFailure], ids=str)
    def test_lists_exactly_what_a_channel_can_be(self, enum: type[Enum]) -> None:
        assert _union(enum.__name__, NOTIFICATIONS_TS) == {
            member.value for member in enum
        }

    def test_every_connection_problem_has_its_advice(self) -> None:
        advice = {key for key in json.loads(OBSERVED.read_text()) if "remedy." in key}
        assert advice == {
            f"remedy.{problem.value}" for problem in ConnectionProblem
        } | {"remedy.bambu_access_code"}

    def test_every_maintenance_task_has_its_words(self) -> None:
        words = {
            key for key in json.loads(OBSERVED.read_text()) if "maintenance." in key
        }
        assert words == {f"maintenance.{task.value}" for task in MaintenanceTask} | {
            "maintenance.title"
        }

    def test_reads_only_literal_members(self, tmp_path: Path) -> None:
        source = tmp_path / "types.ts"
        source.write_text(
            """// export type Example = "stale";
            export type Example =
              | "a" /* | "unused"; */
              | 'b';"""
        )

        assert _union("Example", source) == {"a", "b"}

    @pytest.mark.parametrize(
        "body",
        [
            '"a" | string',
            'Other | "a"',
            '"a" | `prefix.${string}`',
            '"a" & Other',
            '"a" /* ; */ | string',
            '"a" // ;\n | string',
            '"a" || "b"',
            '"a" |',
            "\"a'",
            "",
        ],
    )
    def test_rejects_invalid_members(self, tmp_path: Path, body: str) -> None:
        source = tmp_path / "types.ts"
        source.write_text(f"export type Example = {body};")

        with pytest.raises(AssertionError, match="Example.*literal"):
            _union("Example", source)

    def test_rejects_duplicate_values(self, tmp_path: Path) -> None:
        source = tmp_path / "types.ts"
        source.write_text("""export type Example = "a" | 'a';""")

        with pytest.raises(AssertionError, match="Example.*duplicate.*'a'"):
            _union("Example", source)
