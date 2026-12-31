"""Tests outside the image run the same verified Rustic release the image ships.

The installer reads its version and digests from the backend Dockerfile, so CI cannot
prove recovery with another release than the one an installation runs. It runs here
against a local stand-in for the release host.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest
import yaml

from tests.paths import BACKEND_DIR, REPO_ROOT

MACHINES = {"x86_64": "AMD64", "aarch64": "ARM64"}


def _executable(path: Path, body: str) -> None:
    path.write_text(f"#!/bin/sh\n{body}\n")
    path.chmod(0o755)


def _archive() -> bytes:
    program = b"#!/bin/sh\necho stand-in\n"
    packed = io.BytesIO()
    with tarfile.open(fileobj=packed, mode="w:gz") as archive:
        member = tarfile.TarInfo("rustic")
        member.size = len(program)
        archive.addfile(member, io.BytesIO(program))
    return packed.getvalue()


class Checkout:
    """The installer beside a Dockerfile whose digests match a stand-in release."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.dockerfile = root / "backend/Dockerfile"
        self.served = root / "served.tar.gz"
        self.requests = root / "requests"
        self.installed = root / "installed"
        self.github_path = root / "github-path"
        for directory in ("scripts", "backend", "bin", "tmp"):
            (root / directory).mkdir()
        shutil.copy(REPO_ROOT / "scripts/install-rustic.sh", root / "scripts")
        self.served.write_bytes(_archive())
        self.dockerfile.write_text((BACKEND_DIR / "Dockerfile").read_text())
        _executable(
            root / "bin/curl",
            'while [ "$1" != --output ]; do shift; done\n'
            f'echo "$3" >> {self.requests}\ncp {self.served} "$2"',
        )

    def pin(self, name: str, value: str) -> None:
        text, found = re.subn(
            rf"^ARG {name}=.*$",
            f"ARG {name}={value}",
            self.dockerfile.read_text(),
            flags=re.M,
        )
        assert found == 1, f"Dockerfile pins {name} {found} times"
        self.dockerfile.write_text(text)

    def install(self, machine: str) -> subprocess.CompletedProcess[str]:
        _executable(
            self.root / "bin/uname",
            f'case "$1" in -s) echo Linux ;; -m) echo {machine} ;; esac',
        )
        return subprocess.run(
            ["bash", str(self.root / "scripts/install-rustic.sh"), str(self.installed)],
            env={
                "PATH": f"{self.root}/bin:{os.environ['PATH']}",
                "TMPDIR": str(self.root / "tmp"),
                "GITHUB_PATH": str(self.github_path),
            },
            capture_output=True,
            text=True,
            timeout=30,
        )


@pytest.fixture
def checkout(tmp_path: Path) -> Checkout:
    return Checkout(tmp_path)


class TestInstallRustic:
    @pytest.mark.parametrize(("machine", "pin"), MACHINES.items(), ids=str)
    def test_installs_the_release_the_image_pins(
        self, checkout: Checkout, machine: str, pin: str
    ) -> None:
        checkout.pin("RUSTIC_VERSION", "9.8.7")
        checkout.pin(
            f"RUSTIC_{pin}_SHA256",
            hashlib.sha256(checkout.served.read_bytes()).hexdigest(),
        )

        result = checkout.install(machine)

        assert result.returncode == 0, result.stderr
        assert result.stdout == "stand-in\n"
        assert checkout.requests.read_text() == (
            "https://github.com/rustic-rs/rustic/releases/download/"
            f"v9.8.7/rustic-v9.8.7-{machine}-unknown-linux-musl.tar.gz\n"
        )
        assert checkout.github_path.read_text() == f"{checkout.installed}\n"
        assert list((checkout.root / "tmp").iterdir()) == []

    @pytest.mark.parametrize("machine", MACHINES, ids=str)
    def test_refuses_a_download_with_other_bytes(
        self, checkout: Checkout, machine: str
    ) -> None:
        result = checkout.install(machine)

        assert result.returncode != 0
        assert "does not match its pinned digest" in result.stderr
        assert not checkout.installed.exists()
        assert not checkout.github_path.exists()

    def test_refuses_an_architecture_without_a_pin(self, checkout: Checkout) -> None:
        result = checkout.install("riscv64")

        assert result.returncode != 0
        assert "no pinned release for Linux-riscv64" in result.stderr
        assert not checkout.requests.exists()

    def test_refuses_an_image_that_pins_no_release(self, checkout: Checkout) -> None:
        checkout.dockerfile.write_text("FROM scratch\n")

        result = checkout.install("x86_64")

        assert result.returncode != 0
        assert "does not pin RUSTIC_VERSION" in result.stderr
        assert not checkout.requests.exists()


class TestInstallerSelection:
    def test_a_changed_installer_selects_every_job_that_runs_it(
        self, tmp_path: Path
    ) -> None:
        workflow = yaml.safe_load((REPO_ROOT / ".github/workflows/ci.yml").read_text())
        users = {
            name
            for name, job in workflow["jobs"].items()
            if any("install-rustic.sh" in step.get("run", "") for step in job["steps"])
        }
        output = tmp_path / "output"

        subprocess.run(
            [
                sys.executable,
                str(REPO_ROOT / "scripts/ci_selection.py"),
                "--explain",
                "scripts/install-rustic.sh",
            ],
            env={**os.environ, "GITHUB_OUTPUT": str(output)},
            capture_output=True,
            check=True,
        )

        selected = dict(line.split("=", 1) for line in output.read_text().splitlines())
        suites = {row["suite"] for row in json.loads(selected["backend"])}
        assert {"backend", "browser-smoke"} <= users
        assert users - {"first-tests"} <= set(json.loads(selected["jobs"]))
        assert {"contract", "e2e-a", "e2e-b"} <= suites
