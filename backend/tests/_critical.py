"""Require a real passing result for each manifested node in the selected partition."""

import json
import sys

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


def pytest_configure(config: pytest.Config) -> None:
    suite = config.getoption("critical_suite")
    if not suite:
        return
    required = {
        (
            f"{test['path'].removeprefix('backend/')}::{test['node']}",
            partition,
        ): capability["id"]
        for capability in json.loads(MANIFEST.read_text())["capabilities"]
        for test in capability["tests"]
        if test["runtime"] == "pytest"
        for partition in test["suites"]
        if _selected(suite, partition)
    }
    if required:
        config.pluginmanager.register(CriticalResults(required))


class CriticalResults:
    def __init__(self, required: dict[tuple[str, str], str]) -> None:
        self.required = required
        self.nodes = {node for node, _ in required}
        self.passed: set[tuple[str, str]] = set()
        self.invalid: set[str] = set()

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_makereport(self, item: pytest.Item):
        report = yield
        if report.when == "call" and item.get_closest_marker("critical") is not None:
            service = "ordinary"
            if item.get_closest_marker("s3") is not None:
                service = "services-s3"
            elif item.get_closest_marker("remote_storage") is not None:
                service = "services-remote-storage"
            report.user_properties.append(("printstash_critical", service))
        return report

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        node = report.nodeid.partition("[")[0]
        if node not in self.nodes:
            return
        if not report.passed or hasattr(report, "wasxfail"):
            self.invalid.add(node)
        elif report.when == "call":
            service = dict(report.user_properties).get("printstash_critical")
            if service is None:
                self.invalid.add(node)
            else:
                self.passed.add((node, service))

    def pytest_sessionfinish(self, session: pytest.Session) -> None:
        if hasattr(session.config, "workerinput"):
            return
        for (node, partition), capability in sorted(self.required.items()):
            service = partition if partition.startswith("services-") else "ordinary"
            if node not in self.invalid and (node, service) in self.passed:
                continue
            print(
                f"Missing critical pass for {capability}: {node} [{partition}]",
                file=sys.stderr,
            )
            if session.exitstatus == pytest.ExitCode.OK:
                session.exitstatus = pytest.ExitCode.TESTS_FAILED
