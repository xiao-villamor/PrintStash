"""Exercise the companion's NFC parser without a USB device or ESP32 toolchain."""

import shutil
import subprocess
from pathlib import Path

from tests.paths import REPO_ROOT


class TestSpoolReader:
    def test_spool_label_records(self, tmp_path: Path) -> None:
        compiler = shutil.which("g++")
        assert compiler is not None, "Install g++ to run the NFC parser test"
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
