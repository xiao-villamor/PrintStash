"""Critical capabilities remain executable release blockers.

The manifest is the durable inventory: removing, renaming, or unmarking one of
its tests must fail even when pytest would otherwise silently collect fewer
critical cases.
"""

from __future__ import annotations

import ast
import json
import os
from pathlib import Path

import pytest

from tests.paths import REPO_ROOT

MANIFEST = REPO_ROOT / "critical-capabilities.json"
REQUIRED_CAPABILITY_IDS = {
    "similarity-exact-precision",
    "similarity-surface-recall",
    "similarity-washer-false-exact",
    "similarity-independent-browser",
    "backup-browser-recovery",
    "backup-local-api",
    "backup-remote-only-api",
    "backup-remote-only-browser",
    "backup-restore-interruption",
    "backup-restored-access",
    "backup-restored-queue",
    "backup-s3-only-recovery",
    "critical-lane-governance",
    "document-create-lost-reply",
    "library-scan-local",
    "library-scan-remote",
    "model-gcode-ingestion",
    "model-lifecycle-browser",
    "model-mesh-ingestion",
    "model-organization",
    "printer-lost-start-reply",
    "printer-camera-browser",
    "printer-revision-delivery",
    "printer-chamber-history",
    "remote-storage-lifecycle",
    "trash-purge",
}


def _decorator_name(node: ast.expr) -> str:
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
    return ".".join(reversed(parts))


def _pytest_tests(path: Path) -> dict[str, list[ast.expr]]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: dict[str, list[ast.expr]] = {}
    for group in tree.body:
        if not isinstance(group, ast.ClassDef) or not group.name.startswith("Test"):
            continue
        for node in group.body:
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if not node.name.startswith("test_"):
                continue
            found[f"{group.name}::{node.name}"] = node.decorator_list
    return found


def _declared_values(decorators: list[ast.expr], parameter: str) -> set[str]:
    values = set()
    for mark in decorators:
        if (
            not isinstance(mark, ast.Call)
            or _decorator_name(mark.func) != "pytest.mark.parametrize"
        ):
            continue
        if len(mark.args) < 2:
            continue
        name, cases = mark.args[:2]
        if not isinstance(name, ast.Constant) or name.value != parameter:
            continue
        if not isinstance(cases, (ast.List, ast.Tuple)):
            continue
        for case in cases.elts:
            if (
                isinstance(case, ast.Call)
                and _decorator_name(case.func) == "pytest.param"
                and case.args
            ):
                case = case.args[0]
            if isinstance(case, ast.Constant) and isinstance(case.value, str):
                values.add(case.value)
    return values


class TestCriticalCapabilityManifest:
    def test_ignores_provider_names_used_only_as_display_ids(
        self, tmp_path: Path
    ) -> None:
        path = tmp_path / "test_provider.py"
        path.write_text(
            "class TestProviders:\n"
            "    @pytest.mark.parametrize('provider', [pytest.param('nextcloud', id='sftp'), 'extra'])\n"
            "    def test_materialize(self, provider): pass\n"
        )
        decorators = _pytest_tests(path)["TestProviders::test_materialize"]

        assert _declared_values(decorators, "provider") == {"nextcloud", "extra"}

    @pytest.mark.critical
    def test_every_required_capability_names_a_marked_test(self) -> None:
        document = json.loads(MANIFEST.read_text(encoding="utf-8"))
        assert document["schema_version"] == 1
        assert document["lane"] == "scripts/test-critical.sh"
        lane = REPO_ROOT / document["lane"]
        assert lane.is_file()
        assert os.access(lane, os.X_OK)
        assert (
            "tests/repo/test_critical_capabilities.py::"
            "TestCriticalCapabilityManifest::"
            "test_every_required_capability_names_a_marked_test"
        ) in lane.read_text(encoding="utf-8")
        assert './scripts/test.sh critical-release "$@"' in lane.read_text()
        capabilities = document["capabilities"]
        assert capabilities
        assert len({row["id"] for row in capabilities}) == len(capabilities)
        assert {row["id"] for row in capabilities} == REQUIRED_CAPABILITY_IDS
        targets = {
            (row["id"], target["node"], suite): target.get("required_variants", {}).get(
                suite, {}
            )
            for row in capabilities
            for target in row["tests"]
            if target["runtime"] == "pytest"
            for suite in target["suites"]
        }
        chamber = targets[
            "printer-chamber-history",
            "TestSamplePrinters::test_preserves_chamber_temperature_in_history",
            "integration-administration",
        ]
        assert set(chamber["provider"]) >= {"bambu", "centauri"}
        remote = targets[
            "library-scan-remote",
            "TestRemoteLibrarySource::test_real_provider_content_is_materializable",
            "services-remote-storage",
        ]
        assert set(remote["provider"]) >= {"nextcloud", "sftp"}
        precision = targets[
            "similarity-exact-precision",
            "TestFrozenCorpus::test_meets_exact_class_precision",
            "integration-library-media",
        ]
        assert set(precision["label"]) >= {"identical_geometry", "rescaled"}
        assert (
            "printer-lost-start-reply",
            "TestLostStartReply::test_refuses_to_retry_a_queued_start",
            "e2e-b",
        ) in targets
        frontend_package = json.loads(
            (REPO_ROOT / "frontend/package.json").read_text(encoding="utf-8")
        )
        critical_browser_command = frontend_package["scripts"]["test:e2e:critical"]

        assert "export PRINTSTASH_CRITICAL=release" in critical_browser_command
        assert "pnpm test:e2e:critical" in lane.read_text()

        errors: list[str] = []
        for capability in capabilities:
            if capability.get("required") is not True:
                errors.append(f"{capability['id']}: capability is not required")
            tests = capability.get("tests", [])
            if not tests:
                errors.append(f"{capability['id']}: no tests declared")
            for target in tests:
                path = REPO_ROOT / target["path"]
                if not path.is_file():
                    errors.append(f"{capability['id']}: missing {target['path']}")
                    continue
                if target["runtime"] == "pytest":
                    collected = _pytest_tests(path)
                    node = target["node"]
                    if node not in collected:
                        errors.append(f"{capability['id']}: missing pytest node {node}")
                        continue
                    if "pytest.mark.critical" not in map(
                        _decorator_name, collected[node]
                    ):
                        errors.append(
                            f"{capability['id']}: {node} lost its critical marker"
                        )
                    for suite, variants in target.get("required_variants", {}).items():
                        if not suite.startswith("services-"):
                            continue
                        for name, required in variants.items():
                            declared = _declared_values(collected[node], name)
                            for value in sorted(set(required) - declared):
                                errors.append(
                                    f"{capability['id']}: {node} [{suite}] must declare {name}={value}"
                                )
                elif target["runtime"] == "playwright":
                    title = target["title"]
                    config = target["config"]
                    if not (REPO_ROOT / "frontend" / config).is_file():
                        errors.append(f"{capability['id']}: missing {config}")
                    if f"--config={config}" not in critical_browser_command:
                        errors.append(
                            f"{capability['id']}: critical lane does not run {config}"
                        )
                    if not title.startswith("@critical "):
                        errors.append(
                            f"{capability['id']}: title is not @critical: {title}"
                        )
                    if title not in path.read_text(encoding="utf-8"):
                        errors.append(
                            f"{capability['id']}: missing Playwright test {title}"
                        )
                else:
                    errors.append(
                        f"{capability['id']}: unknown runtime {target['runtime']}"
                    )

        assert not errors, "\n" + "\n".join(errors)
