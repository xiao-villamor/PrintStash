"""The full image carries one verified Rustic release and the lite image none.

Incremental backups run the pinned executable as a child process of the API, the
worker and the single container, which all share the full dependency stage. The
download script runs here against a local stand-in for the release host.
"""

from __future__ import annotations

import hashlib
import io
import os
import re
import subprocess
import tarfile
from pathlib import Path

import pytest
import yaml

from tests.paths import BACKEND_DIR, REPO_ROOT

MACHINES = {"amd64": "x86_64", "arm64": "aarch64"}
LICENSES = ("LICENSE-MIT", "LICENSE-APACHE")
VERSION_PRINTED = {"amd64": "rustic v{}", "arm64": "rustic {}"}


def _dockerfile() -> str:
    return (BACKEND_DIR / "Dockerfile").read_text()


def _arg(name: str) -> str:
    (value,) = re.findall(rf"^ARG {name}=(\S+)$", _dockerfile(), re.M)
    return value


def _stage(name: str) -> str:
    match = re.search(
        rf"^FROM \S+ AS {name}\n(.*?)(?=^FROM |\Z)", _dockerfile(), re.M | re.S
    )
    assert match is not None, f"Dockerfile has no {name} stage"
    return match.group(1)


def _script(stage: str, containing: str) -> str:
    commands = re.findall(r"^RUN ((?:.*\\\n)*.*)$", _stage(stage), re.M)
    (command,) = [command for command in commands if containing in command]
    return command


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


class ReleaseHost:
    """Serves the pinned release to the build script through a stand-in curl."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.requests = root / "requests"
        self.installed = root / "opt/rustic"
        self.files = {"rustic.tar.gz": _archive()} | {
            name: f"{name} text".encode() for name in LICENSES
        }
        self.digests = {
            name: hashlib.sha256(body).hexdigest() for name, body in self.files.items()
        }
        (root / "bin").mkdir()
        (root / "served").mkdir()
        (root / "tmp").mkdir()
        _executable(
            root / "bin/curl",
            'echo "$2" >> requests\ncp served/"${4##*/}" "$4"',
        )

    def build(self, architecture: str) -> subprocess.CompletedProcess[str]:
        for name, body in self.files.items():
            (self.root / "served" / name).write_bytes(body)
        script = _script("rustic-builder", "sha256sum")
        script = script.replace("/opt/rustic", "opt/rustic").replace("/tmp/", "tmp/")
        digests = {
            "RUSTIC_AMD64_SHA256": "0" * 64,
            "RUSTIC_ARM64_SHA256": "0" * 64,
            f"RUSTIC_{architecture.upper()}_SHA256": self.digests["rustic.tar.gz"],
            "RUSTIC_LICENSE_MIT_SHA256": self.digests["LICENSE-MIT"],
            "RUSTIC_LICENSE_APACHE_SHA256": self.digests["LICENSE-APACHE"],
        }
        return subprocess.run(
            ["sh", "-c", script],
            cwd=self.root,
            env=digests
            | {
                "PATH": f"{self.root}/bin:{os.environ['PATH']}",
                "RUSTIC_VERSION": _arg("RUSTIC_VERSION"),
                "TARGETARCH": architecture,
            },
            capture_output=True,
            text=True,
            timeout=30,
        )


@pytest.fixture
def host(tmp_path: Path) -> ReleaseHost:
    root = tmp_path / "tmp" / "runner"
    root.mkdir(parents=True)
    return ReleaseHost(root)


def _check_image(
    tmp_path: Path, variant: str, printed: str | None
) -> subprocess.CompletedProcess[str]:
    commands = tmp_path / "bin"
    commands.mkdir()
    _executable(
        commands / "setpriv",
        '[ "$1 $2 $3" = "--reuid=printstash --regid=printstash --clear-groups" ]'
        ' || exit 9\nshift 3\nexec "$@"',
    )
    if printed is not None:
        _executable(commands / "rustic", f'echo "{printed}"')
    return subprocess.run(
        ["/bin/sh", "-c", _script("runtime", "rustic --version")],
        env={
            "PATH": str(commands),
            "PRINTSTASH_VARIANT": variant,
            "RUSTIC_VERSION": _arg("RUSTIC_VERSION"),
        },
        capture_output=True,
        text=True,
        timeout=30,
    )


class TestRusticDownload:
    def test_declares_one_exact_release(self) -> None:
        assert _arg("RUSTIC_VERSION") == "0.12.1"

    def test_pins_a_different_digest_for_each_architecture(self) -> None:
        digests = {_arg(f"RUSTIC_{name.upper()}_SHA256") for name in MACHINES}

        assert len(digests) == len(MACHINES)
        assert all(re.fullmatch(r"[0-9a-f]{64}", digest) for digest in digests)

    @pytest.mark.parametrize(("architecture", "machine"), MACHINES.items(), ids=str)
    def test_installs_the_static_build_of_the_architecture(
        self, host: ReleaseHost, architecture: str, machine: str
    ) -> None:
        result = host.build(architecture)

        assert result.returncode == 0, result.stderr
        version = _arg("RUSTIC_VERSION")
        assert host.requests.read_text().splitlines()[0] == (
            "https://github.com/rustic-rs/rustic/releases/download/"
            f"v{version}/rustic-v{version}-{machine}-unknown-linux-musl.tar.gz"
        )
        assert (host.installed / "bin/rustic").stat().st_mode & 0o777 == 0o755

    def test_refuses_an_architecture_without_a_pin(self, host: ReleaseHost) -> None:
        result = host.build("riscv64")

        assert result.returncode != 0
        assert "no pinned release for riscv64" in result.stderr
        assert not host.requests.exists()

    @pytest.mark.parametrize("name", ["rustic.tar.gz", *LICENSES], ids=str)
    def test_refuses_a_download_with_other_bytes(
        self, host: ReleaseHost, name: str
    ) -> None:
        host.files[name] += b"changed"

        result = host.build("amd64")

        assert result.returncode != 0
        assert not (host.installed / "bin/rustic").exists()

    @pytest.mark.parametrize("name", LICENSES, ids=str)
    def test_keeps_the_license_notices(self, host: ReleaseHost, name: str) -> None:
        result = host.build("amd64")

        assert result.returncode == 0, result.stderr
        notice = host.installed / "share/licenses/rustic" / name
        assert notice.read_bytes() == host.files[name]


class TestRusticImage:
    def test_installs_the_executable_in_the_full_image(self) -> None:
        full = _stage("dependencies-full")

        assert (
            "COPY --from=rustic-builder /opt/rustic/bin/rustic /usr/local/bin/rustic\n"
            in full
        )
        assert (
            "COPY --from=rustic-builder /opt/rustic/share/licenses/rustic "
            "/usr/local/share/licenses/rustic\n" in full
        )

    @pytest.mark.parametrize(
        "stage",
        ["base", "dependencies-common", "dependencies-lite", "runtime"],
        ids=str,
    )
    def test_copies_nothing_into_a_stage_of_the_lite_image(self, stage: str) -> None:
        assert "--from=rustic-builder" not in _stage(stage)

    @pytest.mark.parametrize("architecture", MACHINES, ids=str)
    def test_accepts_the_pinned_release_as_the_runtime_user(
        self, tmp_path: Path, architecture: str
    ) -> None:
        printed = VERSION_PRINTED[architecture].format(_arg("RUSTIC_VERSION"))

        result = _check_image(tmp_path, "full", printed)

        assert result.returncode == 0, result.stderr

    @pytest.mark.parametrize(
        "printed",
        [None, "rustic v0.12.0", "rustic v10.12.1", "rustic v0.12.1-dev"],
        ids=["absent", "older", "longer", "development"],
    )
    def test_refuses_a_full_image_without_the_pinned_release(
        self, tmp_path: Path, printed: str | None
    ) -> None:
        assert _check_image(tmp_path, "full", printed).returncode != 0

    def test_accepts_a_lite_image_without_the_executable(self, tmp_path: Path) -> None:
        result = _check_image(tmp_path, "lite", None)

        assert result.returncode == 0, result.stderr

    def test_refuses_a_lite_image_with_the_executable(self, tmp_path: Path) -> None:
        assert _check_image(tmp_path, "lite", "rustic v0.12.1").returncode != 0

    def test_runs_the_same_image_in_the_api_as_in_the_worker(self) -> None:
        compose = yaml.safe_load(
            (REPO_ROOT / "docker-compose.advanced.yml").read_text()
        )
        images = {
            name: service["image"]
            for name, service in compose["services"].items()
            if "printstash-api" in service.get("image", "")
        }

        assert len(images) == 2, images
        assert len(set(images.values())) == 1
        assert "printstash-api-lite" not in next(iter(images.values()))
