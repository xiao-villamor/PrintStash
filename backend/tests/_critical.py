"""Require a real passing result for each manifested node in the selected partition."""

import json
import sys
from dataclasses import dataclass

import pytest

from tests.paths import REPO_ROOT

MANIFEST = REPO_ROOT / "critical-capabilities.json"


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--critical-suite", help="Require critical results for this CI partition"
    )


def _selected(suite: str, partition: str) -> bool:
    if suite in ("ordinary", "resources"):
        return partition.startswith("services-") == (suite == "resources")
    return suite == "all" or suite == partition


@dataclass(frozen=True)
class Requirement:
    capability: str
    variants: frozenset[tuple[str, str]]


def pytest_configure(config: pytest.Config) -> None:
    suite = config.getoption("critical_suite")
    if not suite:
        return
    required = {
        (
            f"{test['path'].removeprefix('backend/')}::{test['node']}",
            partition,
        ): Requirement(
            capability["id"],
            frozenset(
                (name, value)
                for name, values in test.get("required_variants", {})
                .get(partition, {})
                .items()
                for value in values
            ),
        )
        for capability in json.loads(MANIFEST.read_text())["capabilities"]
        for test in capability["tests"]
        if test["runtime"] == "pytest"
        for partition in test["suites"]
        if _selected(suite, partition)
    }
    if required:
        config.pluginmanager.register(CriticalResults(required))


class CriticalResults:
    def __init__(self, required: dict[tuple[str, str], Requirement]) -> None:
        self.required = required
        self.parameters: dict[str, set[str]] = {}
        for (node, _), requirement in required.items():
            self.parameters.setdefault(node, set()).update(
                name for name, _ in requirement.variants
            )
        self.passed: dict[tuple[str, str], set[tuple[str, str]]] = {}
        self.invalid: set[str] = set()

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_makereport(self, item: pytest.Item):
        report = yield
        if not isinstance(item, pytest.Function):
            return report
        node = f"{item.parent.nodeid}::{item.originalname}"
        if node not in self.parameters:
            return report
        report.user_properties.append(("printstash_node", node))
        if report.when == "call" and item.get_closest_marker("critical") is not None:
            service = "ordinary"
            if item.get_closest_marker("s3") is not None:
                service = "services-s3"
            elif item.get_closest_marker("remote_storage") is not None:
                service = "services-remote-storage"
            params = item.callspec.params if hasattr(item, "callspec") else {}
            variants = {
                name: params[name]
                for name in self.parameters[node]
                if isinstance(params.get(name), str)
            }
            report.user_properties.append(("printstash_critical", (service, variants)))
        return report

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        properties = dict(report.user_properties)
        node = properties.get("printstash_node")
        if node is None:
            return
        if not report.passed or hasattr(report, "wasxfail"):
            self.invalid.add(node)
        elif report.when == "call":
            evidence = properties.get("printstash_critical")
            if evidence is None:
                self.invalid.add(node)
            else:
                service, variants = evidence
                self.passed.setdefault((node, service), set()).update(variants.items())

    def pytest_sessionfinish(self, session: pytest.Session) -> None:
        if hasattr(session.config, "workerinput"):
            return
        for (node, partition), requirement in sorted(self.required.items()):
            service = partition if partition.startswith("services-") else "ordinary"
            passed = self.passed.get((node, service))
            missing = requirement.variants.difference(passed or ())
            if node not in self.invalid and passed is not None and not missing:
                continue
            message = f"Missing critical pass for {requirement.capability}: {node} [{partition}]"
            if missing:
                for name, value in sorted(missing):
                    print(f"{message} {name}={value}", file=sys.stderr)
            else:
                print(message, file=sys.stderr)
            if session.exitstatus == pytest.ExitCode.OK:
                session.exitstatus = pytest.ExitCode.TESTS_FAILED
