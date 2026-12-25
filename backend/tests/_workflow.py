"""APP-MAP selects individual tests. Every collected variant must run."""

import pytest


def pytest_deselected(items: list[pytest.Item]) -> None:
    if items:
        names = "\n".join(item.nodeid for item in items)
        raise pytest.UsageError(f"APP-MAP variants excluded by the test lane:\n{names}")
