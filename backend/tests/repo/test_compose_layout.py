"""The Compose files a self-hoster can pick from, and where each one lives.

The repository root carries exactly two: `docker-compose.yml`, the short file a
newcomer downloads and runs with no configuration, and
`docker-compose.advanced.yml`, which wires every documented setting and doubles
as the reference. Maintainer stacks live under `deploy/`. A third root file is
one more choice for someone who only wanted to start the app, so adding one is a
decision this test makes visible rather than something that accumulates.

Moving the maintainer stacks under `deploy/` changed what their relative paths
resolve against, and the docs quote these paths in copy-paste commands; both are
checked here because neither fails anywhere else until someone runs them.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.paths import REPO_ROOT

ADVANCED = REPO_ROOT / "docker-compose.advanced.yml"
MANUAL = REPO_ROOT / "deploy/manual-testing/compose.yml"
MINIO = REPO_ROOT / "deploy/minio-migration/compose.yml"
# The one volume both files mount at /data, so switching files keeps the data.
LOCAL_VOLUMES = {"printstash"}


def _render(*args: str, **environment: str) -> dict[str, Any]:
    result = subprocess.run(
        [
            "docker",
            "compose",
            "--env-file",
            "/dev/null",
            *args,
            "config",
            "--format",
            "json",
        ],
        cwd=REPO_ROOT,
        env={"PATH": os.environ["PATH"], **environment},
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    return json.loads(result.stdout)


def _documented_api_settings() -> set[str]:
    guide = (REPO_ROOT / "docs/deployment.md").read_text()
    section = guide.split("## API settings reference", 1)[1].split("\n## ", 1)[0]
    return set(re.findall(r"^\| `(VAULT_[A-Z0-9_]+)` \|", section, re.MULTILINE))


class TestRootLayout:
    def test_root_offers_exactly_two_compose_files(self) -> None:
        compose_files = {
            path.name
            for pattern in (
                "docker-compose*.yml",
                "docker-compose*.yaml",
                "compose*.y*ml",
            )
            for path in REPO_ROOT.glob(pattern)
        }

        assert compose_files == {"docker-compose.yml", "docker-compose.advanced.yml"}

    def test_both_files_keep_the_same_local_volumes(self) -> None:
        default = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text())
        advanced = yaml.safe_load(ADVANCED.read_text())

        assert LOCAL_VOLUMES <= set(default["volumes"])
        assert LOCAL_VOLUMES <= set(advanced["volumes"])

    @pytest.mark.parametrize(
        "document",
        sorted(
            str(path.relative_to(REPO_ROOT))
            for pattern in (
                "*.md",
                "docs/**/*.md",
                "deploy/**/*.md",
                "unraid/*.md",
                "backend/README.md",
                ".env.example",
                "scripts/*.sh",
                ".agents/skills/**/*.md",
            )
            for path in REPO_ROOT.glob(pattern)
            # Both name retired files on purpose, to tell upgraders what replaced them.
            if path.name not in {"CHANGELOG.md", "UPGRADE.md"}
        ),
    )
    def test_documented_compose_paths_exist(self, document: str) -> None:
        text = (REPO_ROOT / document).read_text()
        referenced = set(re.findall(r"docker-compose[\w.-]*\.yml", text)) - {
            "docker-compose.override.yml"
        }
        referenced |= set(re.findall(r"deploy/[\w-]+/compose\.yml", text))

        assert {
            name for name in referenced if not (REPO_ROOT / name).is_file()
        } == set()


class TestAdvancedCompose:
    def test_wires_every_documented_api_setting(self) -> None:
        environment = yaml.safe_load(ADVANCED.read_text())["services"]["api"][
            "environment"
        ]

        assert _documented_api_settings() - set(environment) == set()

    def test_wires_only_settings_the_api_reads(self) -> None:
        # A knob nothing reads still looks like documentation, and one did.
        from app.core.config import Settings

        environment = yaml.safe_load(ADVANCED.read_text())["services"]["api"][
            "environment"
        ]
        read = {f"VAULT_{name.upper()}" for name in Settings.model_fields}
        wired = {name for name in environment if name.startswith("VAULT_")}

        assert (wired | _documented_api_settings()) - read == set()

    def test_mounts_one_data_volume_for_the_api(self) -> None:
        mounts = _render("-f", str(ADVANCED))["services"]["api"]["volumes"]

        assert [(m["type"], m["source"], m["target"]) for m in mounts] == [
            ("volume", "printstash", "/data")
        ]

    def test_runs_the_app_with_its_camera_gateway_without_profiles(self) -> None:
        config = _render("-f", str(ADVANCED))

        assert set(config["services"]) == {"frontend", "api", "camera-gateway"}

    def test_profiles_add_postgres_with_seaweedfs(self) -> None:
        config = _render(
            "-f", str(ADVANCED), "--profile", "postgres", "--profile", "s3"
        )

        assert set(config["services"]) == {
            "frontend",
            "api",
            "camera-gateway",
            "postgres",
            "seaweedfs",
        }

    def test_rotates_logs_for_every_service(self) -> None:
        services = yaml.safe_load(ADVANCED.read_text())["services"]

        assert {
            name: service.get("logging", {}).get("options")
            for name, service in services.items()
        } == {name: {"max-size": "10m", "max-file": "3"} for name in services}

    def test_pulls_prebuilt_images_by_default(self) -> None:
        services = _render("-f", str(ADVANCED))["services"]

        assert {name: "build" in service for name, service in services.items()} == {
            "frontend": False,
            "api": False,
            "camera-gateway": False,
        }

    def test_accepts_optional_web_port(self) -> None:
        config = _render("-f", str(ADVANCED), PRINTSTASH_HTTP_PORT="8080")

        assert [
            (p["published"], p["target"])
            for p in config["services"]["frontend"]["ports"]
        ] == [("8080", 3000)]


class TestOptionalSlicer:
    def test_forwards_provisioning_to_every_job_process(self) -> None:
        settings = {
            "VAULT_SLICING_PROVIDERS": "/etc/printstash/providers.json",
            "VAULT_SLICING_BROWSER_RUNTIME": "/opt/printstash/wasm",
        }
        services = _render("-f", str(ADVANCED), "--profile", "workers", **settings)[
            "services"
        ]

        for name in ("api", "worker"):
            env = services[name]["environment"]
            assert {key: env[key] for key in settings} == settings

    @pytest.mark.parametrize(
        ("compose", "service"),
        [
            ("docker-compose.yml", "printstash"),
            (str(ADVANCED), "api"),
            (str(ADVANCED), "worker"),
        ],
    )
    def test_keeps_optional_engines_out_of_the_default_stack(
        self, compose, service
    ) -> None:
        services = _render("-f", compose, "--profile", "workers")["services"]

        assert not any(
            value
            for key, value in services[service]["environment"].items()
            if key.startswith("VAULT_SLICING_")
        )

    @pytest.mark.parametrize(
        ("base", "overlay", "service"),
        [
            ("docker-compose.yml", "compose.yml", "printstash"),
            ("docker-compose.advanced.yml", "compose.advanced.yml", "api"),
            ("docker-compose.advanced.yml", "compose.advanced.yml", "worker"),
        ],
    )
    def test_mounts_only_the_local_runner_client(
        self, base: str, overlay: str, service: str
    ) -> None:
        args = ("-f", base, "--profile", "workers")
        ordinary = _render(*args)["services"]
        enabled = _render(*args, "-f", f"integrations/orca-engine/{overlay}")[
            "services"
        ]

        assert set(enabled) == set(ordinary)
        target = enabled[service]
        assert target.get("ports") == ordinary[service].get("ports")
        assert not target.get("privileged")
        assert not target.get("cap_add")
        assert (
            target["environment"]["VAULT_SLICING_RUNNER"]
            == "/opt/printstash-orca/printstash-orca-client"
        )
        assert (
            target["environment"]["VAULT_SLICING_CONFIG"]
            == "/opt/printstash-orca/socket.json"
        )
        assert [mount["source"] for mount in target["volumes"]] == [
            "printstash",
            str(REPO_ROOT / "integrations/orca-engine"),
            "/run/printstash-orca",
        ]
        assert [
            (mount["type"], mount["target"], mount.get("read_only", False))
            for mount in target["volumes"]
        ] == [
            ("volume", "/data", False),
            ("bind", "/opt/printstash-orca", True),
            ("bind", "/run/printstash-orca", True),
        ]


class TestAdvancedCameraGateway:
    """The advanced stack runs, as its own service, the gateway the image bundles.

    Cameras then behave the same whichever deployment an operator picks, and the
    API reaches the gateway with one setting instead of a profile and a URL that
    must agree.
    """

    def test_points_the_api_at_its_gateway_by_default(self) -> None:
        api = _render("-f", str(ADVANCED))["services"]["api"]

        assert (
            api["environment"]["VAULT_CAMERA_GATEWAY_URL"]
            == "http://camera-gateway:1984"
        )

    def test_an_empty_gateway_url_opts_out(self) -> None:
        api = _render("-f", str(ADVANCED), VAULT_CAMERA_GATEWAY_URL="")["services"][
            "api"
        ]

        assert api["environment"]["VAULT_CAMERA_GATEWAY_URL"] == ""

    def test_keeps_the_gateway_private(self) -> None:
        services = _render("-f", str(ADVANCED))["services"]
        gateway = services["camera-gateway"]

        assert not gateway.get("ports")
        assert set(gateway["networks"]) == {"camera_net"}
        assert "camera_net" in services["api"]["networks"]

    def test_needs_no_checkout_for_its_configuration(self) -> None:
        gateway = _render("-f", str(ADVANCED))["services"]["camera-gateway"]

        assert gateway["read_only"] is True
        assert not gateway.get("volumes")
        assert not gateway.get("configs")
        assert gateway["command"][:2] == ["go2rtc", "-config"]

    def test_runs_the_release_the_image_bundles(self) -> None:
        dockerfile = (REPO_ROOT / "backend/unified/Dockerfile").read_text()
        bundled = re.search(r"^FROM (\S+) AS camera-gateway$", dockerfile, re.MULTILINE)
        advanced = yaml.safe_load(ADVANCED.read_text())

        assert bundled, "the unified Dockerfile no longer names its gateway stage"
        assert advanced["services"]["camera-gateway"]["image"] == bundled.group(1)
        assert "@sha256:" in bundled.group(1)

    def test_configures_the_gateway_like_the_image_except_its_listener(
        self,
    ) -> None:
        # The API's transcode options name these FFmpeg templates.
        bundled = yaml.safe_load(
            (REPO_ROOT / "backend/unified/go2rtc.yaml").read_text()
        )
        command = _render("-f", str(ADVANCED))["services"]["camera-gateway"]["command"]
        # go2rtc takes an inline config only as one flow mapping.
        assert command[2].startswith("{")
        advanced = yaml.safe_load(command[2])

        assert advanced["api"].pop("listen") == ":1984"
        assert bundled["api"].pop("listen") == "127.0.0.1:1984"
        assert advanced == bundled


class TestRelocatedStacks:
    def test_manual_stack_builds_from_the_checkout(self) -> None:
        services = _render(
            "-p",
            "printstash-manual",
            "-f",
            str(MANUAL),
            "--profile",
            "emulators",
        )["services"]

        assert {
            name: Path(service["build"]["context"])
            for name, service in services.items()
            if "build" in service
        } == {
            "frontend": REPO_ROOT / "frontend",
            "api": REPO_ROOT / "backend",
            "mock-moonraker": REPO_ROOT,
            "mock-octoprint": REPO_ROOT,
            "mock-prusalink": REPO_ROOT,
            "mock-flashforge": REPO_ROOT,
            "mock-creality": REPO_ROOT,
            "mock-duet": REPO_ROOT,
            "mock-ultimaker": REPO_ROOT,
            "mock-raise3d": REPO_ROOT,
        }

    def test_emulators_are_opt_in(self) -> None:
        services = _render("-f", str(MANUAL))["services"]

        assert not any(name.startswith("mock-") for name in services)

    @pytest.mark.parametrize(
        ("environment", "flashforge", "creality", "duet", "ultimaker", "raise3d"),
        [
            ({}, "8898", "9999", "8081", "8082", "10800"),
            (
                {
                    "FLASHFORGE_PORT": "28898",
                    "CREALITY_PORT": "29999",
                    "DUET_PORT": "28081",
                    "ULTIMAKER_PORT": "28082",
                    "RAISE3D_PORT": "30800",
                },
                "28898",
                "29999",
                "28081",
                "28082",
                "30800",
            ),
        ],
        ids=["defaults", "host-port-overrides"],
    )
    def test_emulator_loopback_ports(
        self,
        environment: dict[str, str],
        flashforge: str,
        creality: str,
        duet: str,
        ultimaker: str,
        raise3d: str,
    ) -> None:
        services = _render("-f", str(MANUAL), "--profile", "emulators", **environment)[
            "services"
        ]

        assert {
            name: [
                (p["host_ip"], p["published"], p["target"]) for p in service["ports"]
            ]
            for name, service in services.items()
            if name.startswith("mock-")
        } == {
            "mock-moonraker": [("127.0.0.1", "7125", 7125)],
            "mock-octoprint": [("127.0.0.1", "5000", 5000)],
            "mock-prusalink": [("127.0.0.1", "8080", 8080)],
            "mock-flashforge": [("127.0.0.1", flashforge, 8898)],
            "mock-creality": [("127.0.0.1", creality, 9999)],
            "mock-duet": [("127.0.0.1", duet, 8080)],
            "mock-ultimaker": [("127.0.0.1", ultimaker, 8080)],
            "mock-raise3d": [("127.0.0.1", raise3d, 10800)],
        }

    @pytest.mark.parametrize(
        "name",
        [
            "mock-flashforge",
            "mock-creality",
            "mock-duet",
            "mock-ultimaker",
            "mock-raise3d",
        ],
    )
    def test_native_emulator_startup(self, name: str) -> None:
        service = _render("-f", str(MANUAL), "--profile", "emulators")["services"][name]

        assert service["restart"] == "no"
        assert not service.get("depends_on")
        port = service["ports"][0]["target"]
        assert f"http://127.0.0.1:{port}/health" in " ".join(
            service["healthcheck"]["test"]
        )

    def test_manual_stack_mounts_checkout_fixtures(self) -> None:
        services = _render(
            "-p", "printstash-manual", "-f", str(MANUAL), "--profile", "identity"
        )["services"]
        binds = [
            Path(mount["source"])
            for name in ("api", "authentik-worker")
            for mount in services[name]["volumes"]
            if mount["type"] == "bind"
        ]

        assert [path for path in binds if not path.exists()] == []

    def test_minio_overlay_extends_the_advanced_stack(self) -> None:
        config = _render(
            "--project-directory",
            str(REPO_ROOT),
            "-f",
            str(ADVANCED),
            "-f",
            str(MINIO),
            "--profile",
            "s3",
            "--profile",
            "minio-migration",
        )
        helper = config["services"]["minio-migrate"]

        assert set(helper["depends_on"]) == {"minio", "seaweedfs"}
        assert all(Path(mount["source"]).is_file() for mount in helper["volumes"])
