"""Smoke the images a release builds and record the digests that may be tagged.

    python scripts/container_images.py names
    python scripts/container_images.py verify --metadata bake.json --arch amd64 --into digests

`docker-bake.hcl` is the only list of images: its `publish` group says what a release
holds. `names` prints that list for the job that tags each image. `verify` reads what
`docker buildx bake publish --metadata-file` wrote, smokes every image by digest, all at
once, and then writes one empty file per image, `<image>/<arch>--<digest>`.
"""

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import IO

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
STARTUP_SECONDS = 120

type References = Mapping[str, str]
"""The image reference of every published target, by target."""

type Smoke = Callable[[References, IO[str]], None]
"""Raises when the image does not work. Its commands write to the given log."""


def run(*command: str, log: IO[str], cwd: Path = ROOT) -> None:
    subprocess.run(command, cwd=cwd, check=True, stdout=log, stderr=subprocess.STDOUT)


def docker(*arguments: str, log: IO[str]) -> str:
    result = subprocess.run(
        ["docker", *arguments],
        stdout=subprocess.PIPE,
        stderr=log,
        check=True,
        text=True,
    )
    return result.stdout.strip()


def smoke_api(target: str, variant: str) -> Smoke:
    def smoke(references: References, log: IO[str]) -> None:
        image = ["--image", references[target], "--variant", variant]
        run("./scripts/test.sh", "image", *image, cwd=BACKEND, log=log)

    return smoke


def smoke_unified(references: References, log: IO[str]) -> None:
    script = ["bash", "scripts/test-unified-image.sh"]
    run(*script, references["unified"], cwd=BACKEND, log=log)


def answers(url: str) -> bytes | None:
    """The body of a successful response, or None while the server is not ready."""
    try:
        with urllib.request.urlopen(url, timeout=5) as response:
            return response.read()
    except urllib.error.URLError, ConnectionError, TimeoutError:
        return None


def serves_the_api(base: str) -> bool:
    page = answers(f"{base}/")
    health = answers(f"{base}/api/v1/health")
    if page is None or health is None or b"<html" not in page:
        return False
    return json.loads(health).get("status") == "ok"


def smoke_frontend(references: References, log: IO[str]) -> None:
    """The proxy finds the API by the name `api`."""
    network = f"printstash-smoke-{time.time_ns()}"
    containers: list[str] = []
    docker("network", "create", network, log=log)
    try:
        api = ["--network-alias", "api", "-e", "VAULT_SETUP_MODE=trusted_network"]
        containers.append(
            docker("run", "-d", "--network", network, *api, references["api"], log=log)
        )
        web = ["-p", "127.0.0.1::3000", references["frontend"]]
        containers.append(docker("run", "-d", "--network", network, *web, log=log))
        address = docker("port", containers[-1], "3000/tcp", log=log).splitlines()[0]
        deadline = time.monotonic() + STARTUP_SECONDS
        while not serves_the_api(f"http://{address}"):
            if time.monotonic() > deadline:
                for container in containers:
                    run("docker", "logs", container, log=log)
                raise RuntimeError("The web image did not reach the API")
            time.sleep(1)
    finally:
        for container in containers:
            docker("rm", "-f", "-v", container, log=log)
        docker("network", "rm", network, log=log)


SMOKES: dict[str, Smoke] = {
    "api": smoke_api("api", "full"),
    "api-lite": smoke_api("api-lite", "lite"),
    "frontend": smoke_frontend,
    "unified": smoke_unified,
}
"""How to check each published target. A target without an entry cannot be released."""


def repositories() -> dict[str, str]:
    """The repository of every target in the `publish` group, without its tag."""
    printed = subprocess.run(
        ["docker", "buildx", "bake", "-f", "docker-bake.hcl", "publish", "--print"],
        cwd=ROOT,
        stdout=subprocess.PIPE,
        check=True,
        text=True,
    )
    plan = json.loads(printed.stdout)
    found: dict[str, str] = {}
    for target in plan["group"]["publish"]["targets"]:
        tag = plan["target"][target]["tags"][0]
        head, _, name = tag.rpartition("/")
        found[target] = "/".join(filter(None, (head, name.split(":")[0])))
    return found


def image_name(repository: str) -> str:
    return repository.rpartition("/")[2]


def built(images: Mapping[str, str], metadata: Mapping[str, dict]) -> dict[str, str]:
    """The digest of every image, refusing a build that left one out."""
    digests: dict[str, str] = {}
    for target in images:
        digest = metadata.get(target, {}).get("containerimage.digest", "")
        if not DIGEST.fullmatch(digest):
            raise SystemExit(f"The build reported no digest for {target}: {digest!r}")
        digests[target] = digest
    return digests


def smoke_all(references: References) -> None:
    """Smoke every image at once, and let each finish so one run names every fault."""
    started = time.monotonic()
    failed: set[str] = set()
    with ThreadPoolExecutor(len(references)) as pool:
        logs = {
            target: tempfile.TemporaryFile("w+", errors="replace")
            for target in references
        }
        running = {
            pool.submit(SMOKES[target], references, logs[target]): target
            for target in references
        }
        for smoke in as_completed(running):
            target = running[smoke]
            error = smoke.exception()
            seconds = time.monotonic() - started
            with logs[target] as log:
                log.seek(0)
                print(f"== {target} ({references[target]}), {seconds:.0f} s")
                shutil.copyfileobj(log, sys.stdout)
            print(f"== {target}: {error or 'passed'}", flush=True)
            if error:
                failed.add(target)
    if failed:
        raise SystemExit(f"Smoke test failed for: {', '.join(sorted(failed))}")


def verify(metadata: Mapping[str, dict], arch: str, into: Path) -> None:
    images = repositories()
    if unchecked := sorted(images.keys() - SMOKES.keys()):
        raise SystemExit(f"No smoke test in SMOKES for: {', '.join(unchecked)}")
    digests = built(images, metadata)
    references = {target: f"{images[target]}@{digests[target]}" for target in images}
    for reference in references.values():
        run("docker", "pull", "--quiet", reference, log=sys.stdout)
    smoke_all(references)
    for target, digest in digests.items():
        directory = into / image_name(images[target])
        directory.mkdir(parents=True, exist_ok=True)
        (directory / f"{arch}--{digest.removeprefix('sha256:')}").touch()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("names", help="print the image names as JSON")
    check = commands.add_parser("verify", help="smoke the images one build pushed")
    check.add_argument(
        "--metadata", required=True, help="file, or - to read standard input"
    )
    check.add_argument("--arch", required=True)
    check.add_argument("--into", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "names":
        print(json.dumps([image_name(name) for name in repositories().values()]))
    else:
        source = "/dev/stdin" if args.metadata == "-" else args.metadata
        verify(json.loads(Path(source).read_text()), args.arch, args.into)
    return 0


if __name__ == "__main__":
    sys.exit(main())
