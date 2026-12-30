"""The record of which test runs which code comes whole, or not at all."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from tests.paths import REPO_ROOT


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    for directory in ("scripts", "backend", "bin"):
        (tmp_path / directory).mkdir()
    shutil.copy(REPO_ROOT / "scripts/test_map.py", tmp_path / "scripts")
    (tmp_path / "backend/.testmondata").write_text("old")
    (tmp_path / "backend/.testmondata-wal").write_text("old")
    return tmp_path


def _fetch(checkout: Path, runs: str, download: str) -> int:
    gh = checkout / "bin/gh"
    gh.write_text(
        "#!/bin/sh\n"
        f"if [ \"$2\" = list ]; then echo '{runs}'; exit 0; fi\n"
        f"for last; do :; done\n{download}\n"
    )
    gh.chmod(0o755)
    return subprocess.run(
        [sys.executable, "scripts/test_map.py"],
        cwd=checkout,
        env={**os.environ, "PATH": f"{checkout / 'bin'}{os.pathsep}/bin:/usr/bin"},
        capture_output=True,
    ).returncode


class TestFetch:
    def test_replaces_the_record_of_the_checkout(self, checkout):
        status = _fetch(
            checkout, '[{"databaseId": 7}]', 'printf new > "$last/.testmondata"'
        )

        assert status == 0
        assert (checkout / "backend/.testmondata").read_text() == "new"
        assert [path.name for path in (checkout / "backend").iterdir()] == [
            ".testmondata"
        ]

    @pytest.mark.parametrize(
        ("runs", "download"),
        [("[]", "exit 0"), ('[{"databaseId": 7}]', "exit 1")],
        ids=["never-recorded", "failed-download"],
    )
    def test_keeps_the_old_record_without_a_new_one(self, checkout, runs, download):
        assert _fetch(checkout, runs, download) == 1
        assert (checkout / "backend/.testmondata").read_text() == "old"


class TestWorkflow:
    def test_publishes_what_the_script_downloads(self):
        source = (REPO_ROOT / ".github/workflows/test-map.yml").read_text()
        steps = yaml.safe_load(source)["jobs"]["record"]["steps"]
        script = (REPO_ROOT / "scripts/test_map.py").read_text()
        published = steps[-1]["with"]

        assert f'ARTIFACT = "{published["name"]}"' in script
        assert published["path"] == "backend/.testmondata"
        assert published["include-hidden-files"] is True
        assert any("test.sh affected" in step.get("run", "") for step in steps)
