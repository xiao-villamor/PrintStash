"""Exercise the companion's NFC parser without a USB device or ESP32 toolchain."""

import shutil
import subprocess
from pathlib import Path

import pytest

from tests.paths import REPO_ROOT


def test_spool_label_records(tmp_path: Path) -> None:
    compiler = shutil.which("g++")
    if compiler is None:
        pytest.skip("The native tag test needs g++")
    reader = REPO_ROOT / "integrations/esp32-nfc"
    executable = tmp_path / "reader-test"
    subprocess.run(
        [
            compiler,
            "-std=c++11",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-pedantic",
            "-Iinclude",
            "tests/reader_test.cpp",
            "-o",
            str(executable),
        ],
        cwd=reader,
        check=True,
    )
    subprocess.run([str(executable)], check=True)
