"""The plugin people download is complete, and replaces the one they have.

OrcaSlicer names a plugin after its file. A versioned file name would install a second
plugin beside the first, without its connection, and that is how credentials were lost.
The Plugin Hub offers an update when its version is newer than the installed one, so both
come from the release tag. The steps of the release workflow run here as written.
"""

from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
import zipfile
from collections.abc import Iterator
from email.message import Message
from email.parser import Parser
from pathlib import Path

import pytest
import yaml
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from tests.fakes.server import start_server
from tests.paths import REPO_ROOT

PROJECT = REPO_ROOT / "integrations/orcaslicer"
PACKAGE = PROJECT / "printstash"
WORKFLOW = REPO_ROOT / ".github/workflows/orcaslicer-plugin.yml"
LISTING = PROJECT / "README.md"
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


def _described(wheel: zipfile.ZipFile) -> Message:
    metadata = next(n for n in wheel.namelist() if n.endswith("/METADATA"))
    return Parser().parsestr(wheel.read(metadata).decode())


def _run_step(
    job: str, name: str, cwd: Path, **env: str
) -> subprocess.CompletedProcess[str]:
    steps = yaml.safe_load(WORKFLOW.read_text())["jobs"][job]["steps"]
    [script] = [step["run"] for step in steps if step.get("name") == name]
    return subprocess.run(
        ["bash", "-e", "-c", script],
        cwd=cwd,
        env={**os.environ, **env},
        capture_output=True,
        text=True,
    )


class TestOrcaSlicerPackage:
    def test_ships_every_file_of_the_plugin(self, wheel):
        files = {
            f"printstash/{path.name}" for path in PACKAGE.iterdir() if path.is_file()
        }

        assert files <= set(wheel.namelist())

    def test_needs_nothing_orca_would_have_to_install(self, wheel):
        assert _described(wheel).get_all("Requires-Dist") is None

    def test_declares_the_license_it_ships(self, wheel):
        [text] = [n for n in wheel.namelist() if n.endswith("/licenses/LICENSE")]

        assert wheel.read(text) == (REPO_ROOT / "LICENSE").read_bytes()
        assert _described(wheel)["License-Expression"] == "Elastic-2.0"

    @pytest.mark.parametrize(
        "module", sorted(PACKAGE.glob("*.py")), ids=lambda module: module.stem
    )
    def test_is_written_for_the_python_inside_orca(self, module):
        ast.parse(module.read_text(), feature_version=ORCA_PYTHON)

    def test_is_released_under_the_name_settings_links_to(self):
        link = (REPO_ROOT / "frontend/src/lib/slicer-address.ts").read_text()
        name = re.search(r"releases/latest/download/([\w.]+)", link)

        assert name is not None
        assert f'gh release upload "$TAG" {name[1]} ' in WORKFLOW.read_text()

    def test_takes_its_version_from_the_release(self, tmp_path):
        shutil.copytree(PROJECT, tmp_path / "integrations/orcaslicer")

        for name in ("Take the version from the tag", "Build the wheel"):
            done = _run_step("attach", name, tmp_path, TAG="v9.8.7")
            assert done.returncode == 0, done.stderr

        with zipfile.ZipFile(tmp_path / "PrintStash.whl") as built:
            assert _described(built)["Version"] == "9.8.7"


class TestChangedPlugin:
    @pytest.fixture
    def repository(self, tmp_path):
        """A clone whose last stable release is v1.0.0."""

        def git(*arguments: str) -> None:
            identity = ("-c", "user.name=t", "-c", "user.email=t@example.com")
            subprocess.run(
                ["git", *identity, *arguments],
                cwd=tmp_path,
                check=True,
                capture_output=True,
            )

        def release(tag: str, path: str) -> None:
            target = tmp_path / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(tag)
            git("add", ".")
            git("commit", "-m", tag)
            git("tag", tag)

        git("init")
        release("v0.9.0", "README.md")
        release("v1.0.0", "integrations/orcaslicer/printstash/page.py")
        return release

    @pytest.mark.parametrize(
        ("releases", "changed"),
        [
            pytest.param(
                {"v1.1.0": "integrations/orcaslicer/printstash/page.py"},
                "true",
                id="plugin",
            ),
            pytest.param({"v1.1.0": "backend/main.py"}, "false", id="server-only"),
            pytest.param(
                {"v1.1.0": "integrations/orcaslicer/README.md"}, "false", id="listing"
            ),
            pytest.param(
                {
                    "v1.1.0-rc.1": "integrations/orcaslicer/printstash/page.py",
                    "v1.1.0": "backend/main.py",
                },
                "true",
                id="since-a-prerelease",
            ),
        ],
    )
    def test_compares_the_plugin_with_the_last_stable_release(
        self, repository, tmp_path, releases, changed
    ):
        for tag, path in releases.items():
            repository(tag, path)
        output = tmp_path / "output"

        done = _run_step(
            "attach",
            "Compare it with the previous release",
            tmp_path,
            TAG="v1.1.0",
            GITHUB_OUTPUT=str(output),
        )

        assert done.returncode == 0, done.stderr
        assert output.read_text() == f"changed={changed}\n"


class TestPluginHub:
    @pytest.fixture
    def publish(self, tmp_path):
        """Run the publishing step against an Orca Cloud that answers ``status``."""
        received: dict[str, object] = {}
        cloud = FastAPI()

        @cloud.get("/token")
        async def token(request: Request) -> dict[str, str]:
            assert request.headers["authorization"] == "Bearer runner"
            assert request.query_params["audience"] == "orcacloud"
            return {"value": "signed-by-github"}

        @cloud.post("/releases/{status}")
        async def releases(status: int, request: Request) -> JSONResponse:
            form = await request.form()
            file = form["files"]
            assert not isinstance(file, str)
            received.update(
                json.loads(str(form["metadata"])),
                authorization=request.headers["authorization"],
                file=(file.filename, await file.read()),
            )
            return JSONResponse(
                {"error": "version_not_higher", "private": "detail"}, status
            )

        def run(status: int) -> tuple[subprocess.CompletedProcess[str], dict]:
            (tmp_path / "dist").mkdir()
            (tmp_path / "dist/printstash-9.8.7-py3-none-any.whl").write_bytes(b"wheel")
            listing = tmp_path / "integrations/orcaslicer/README.md"
            listing.parent.mkdir(parents=True)
            shutil.copyfile(LISTING, listing)
            server = start_server(cloud)
            try:
                done = _run_step(
                    "publish",
                    "Send it to Orca Cloud",
                    tmp_path,
                    TAG="v9.8.7",
                    PUBLISH_URL=f"{server.base_url}/releases/{status}",
                    DESCRIPTION="integrations/orcaslicer/README.md",
                    NOTES="https://example.com/v9.8.7;type=text/html",
                    ACTIONS_ID_TOKEN_REQUEST_TOKEN="runner",
                    ACTIONS_ID_TOKEN_REQUEST_URL=f"{server.base_url}/token?v=1",
                )
            finally:
                server.stop()
            return done, received

        return run

    def test_receives_the_release(self, publish):
        done, received = publish(201)

        assert done.returncode == 0, done.stderr
        assert received == {
            "version": "9.8.7",
            "changelog": "Released with PrintStash 9.8.7. "
            "[What changed](https://example.com/v9.8.7;type=text/html)",
            "description": LISTING.read_text(),
            "description_path": "integrations/orcaslicer/README.md",
            "authorization": "Bearer signed-by-github",
            "file": ("printstash-9.8.7-py3-none-any.whl", b"wheel"),
        }

    def test_a_refusal_fails_the_run_with_its_reason(self, publish):
        done, _received = publish(422)

        assert done.returncode == 1
        assert "Orca Cloud answered 422" in done.stderr
        assert "version_not_higher" in done.stderr
        assert "detail" not in done.stdout + done.stderr

    def test_waits_for_the_plugin_to_be_connected(self):
        condition = yaml.safe_load(WORKFLOW.read_text())["jobs"]["publish"]["if"]

        assert condition.split(" && ") == [
            "vars.ORCACLOUD_PUBLISH_URL != ''",
            "needs.attach.outputs.changed == 'true'",
            "!github.event.release.prerelease",
        ]

    def test_only_the_publishing_job_can_sign_in(self):
        workflow = yaml.safe_load(WORKFLOW.read_text())
        granted = {
            name: job.get("permissions", workflow["permissions"])
            for name, job in workflow["jobs"].items()
        }

        assert granted == {
            "attach": {"contents": "write"},
            "publish": {"contents": "read", "id-token": "write"},
        }

    def test_shows_a_description_it_accepts(self):
        text = LISTING.read_text()

        assert 100 <= len(text) <= 10_000
        targets = re.findall(r"\]\(([^)]+)\)", text)
        assert targets and all(target.startswith("https://") for target in targets)
