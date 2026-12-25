"""The frontend's closed sets match the backend's enums.

The client switches over a Job's kind, a lane, a derivative kind and a Library
source kind. Each is a TypeScript union spelling out the backend enum by hand;
if one drifts, the client either rejects a real value at the type level or
keeps a branch for one that no longer exists.
"""

from __future__ import annotations

import re
from enum import Enum
from pathlib import Path

import pytest

from app.db.models import (
    DerivativeKind,
    DesignVersionOrigin,
    JobKind,
    LaneName,
    LibrarySourceKind,
)
from tests.paths import REPO_ROOT

MODELS_TS = REPO_ROOT / "frontend/src/types/models.ts"
CONFIG_TS = REPO_ROOT / "frontend/src/types/config.ts"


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
