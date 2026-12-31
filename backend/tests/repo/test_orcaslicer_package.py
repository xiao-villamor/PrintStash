"""The plugin people download is complete, and replaces the one they have.

OrcaSlicer names a plugin after its file. A versioned file name would install a second
plugin beside the first, without its connection, and that is how credentials were lost.
"""

from __future__ import annotations

import ast
import re
import subprocess
import zipfile
from collections.abc import Iterator
from email.parser import Parser

import pytest

from tests.paths import REPO_ROOT

PROJECT = REPO_ROOT / "integrations/orcaslicer"
PACKAGE = PROJECT / "printstash"
ORCA_PYTHON = (3, 12)
"""The interpreter inside OrcaSlicer 2.5."""


@pytest.fixture(scope="module")
def wheel(tmp_path_factory) -> Iterator[zipfile.ZipFile]:
    folder = tmp_path_factory.mktemp("wheel")
    subprocess.run(
        ["uv", "build", "--quiet", "--wheel", "--out-dir", str(folder), str(PROJECT)],
        check=True,
        cwd=folder,
    )
    with zipfile.ZipFile(next(folder.glob("*.whl"))) as archive:
        yield archive


class TestOrcaSlicerPackage:
    def test_ships_every_file_of_the_plugin(self, wheel):
        files = {
            f"printstash/{path.name}" for path in PACKAGE.iterdir() if path.is_file()
        }

        assert files <= set(wheel.namelist())

    def test_needs_nothing_orca_would_have_to_install(self, wheel):
        metadata = next(n for n in wheel.namelist() if n.endswith("/METADATA"))

        described = Parser().parsestr(wheel.read(metadata).decode())

        assert described.get_all("Requires-Dist") is None

    @pytest.mark.parametrize(
        "module", sorted(PACKAGE.glob("*.py")), ids=lambda module: module.stem
    )
    def test_is_written_for_the_python_inside_orca(self, module):
        ast.parse(module.read_text(), feature_version=ORCA_PYTHON)

    def test_is_released_under_the_name_settings_links_to(self):
        workflow = REPO_ROOT / ".github/workflows/orcaslicer-plugin.yml"
        link = (REPO_ROOT / "frontend/src/lib/slicer-address.ts").read_text()
        name = re.search(r"releases/latest/download/([\w.]+)", link)

        assert name is not None
        assert f'gh release upload "$TAG" {name[1]} ' in workflow.read_text()
