"""Bundle only the native executable, service scripts and public metadata."""

import hashlib
import platform
import shutil
import subprocess
import tempfile
from pathlib import Path


def main():
    system = platform.system().lower()
    arch = (
        platform.machine()
        .lower()
        .replace("amd64", "x86_64")
        .replace("arm64", "aarch64")
    )
    windows = system == "windows"
    name = f"printstash-connect-{system}-{arch}"
    out = Path("target/dist").resolve()
    out.mkdir(parents=True, exist_ok=True)
    package = "windows" if windows else "unix"
    exe = "printstash-connect.exe" if windows else "printstash-connect"
    binary = Path("target/release") / exe
    with tempfile.TemporaryDirectory() as work:
        root = Path(work) / name
        scripts = root / "packaging" / package
        scripts.mkdir(parents=True)
        for file in [binary, Path("README.md"), Path("Cargo.lock"), Path("../LICENSE")]:
            shutil.copy2(file, root)
        for service in ["install", "uninstall"]:
            script = service + (".ps1" if windows else ".sh")
            shutil.copy2(Path("packaging") / package / script, scripts)
        archive = Path(
            shutil.make_archive(
                str(out / name), "zip" if windows else "gztar", work, name
            )
        )

    with archive.open("rb") as stream:
        checksum = hashlib.file_digest(stream, "sha256").hexdigest()
    (out / f"{archive.name}.sha256").write_text(
        f"{checksum}  {archive.name}\n", encoding="ascii"
    )
    with tempfile.TemporaryDirectory() as test:
        shutil.unpack_archive(archive, test, **({} if windows else {"filter": "data"}))
        restored = Path(test) / name / exe
        if restored.read_bytes() != binary.read_bytes():
            raise ValueError("archive binary differs from tested binary")
        subprocess.run([restored, "--help"], check=True, stdout=subprocess.DEVNULL)


if __name__ == "__main__":
    main()
