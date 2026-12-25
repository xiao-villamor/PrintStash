"""Check the types of endpoint permissions and decorated callables with ty.

ApiKeyOperation.READ and McpPrinterOperation.READ compare equal at runtime.
Each temporary module exercises the real declarations so a permission from
the wrong enum is caught when the caller is type-checked.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from tests.paths import BACKEND_DIR

PREAMBLE = """\
from fastapi import Request
from starlette.requests import HTTPConnection

from app.core import security
from app.core.security import ApiKeyOperation, McpPrinterOperation


def endpoint(value: int) -> int:
    return value


"""


def _check(tmp_path: Path, usage: str) -> subprocess.CompletedProcess[str]:
    module = tmp_path / "usage.py"
    module.write_text(PREAMBLE + usage)
    return subprocess.run(
        [sys.executable, "scripts/check_ty.py", str(module)],
        cwd=BACKEND_DIR,
        capture_output=True,
        text=True,
        timeout=120,
    )


class TestSecurityTypes:
    def test_accepts_matching_declarations(self, tmp_path: Path) -> None:
        result = _check(
            tmp_path,
            """\
library = security.allow_scoped_api_key(ApiKeyOperation.READ)(endpoint)
printer = security.allow_mcp_printer_operation(McpPrinterOperation.READ)(endpoint)
administration = security.allow_mcp_administration(endpoint)
results: list[int] = [library(1), printer(1), administration(1)]


async def credential(connection: HTTPConnection) -> str | None:
    return await security.oauth2_scheme(connection)
""",
        )

        assert result.returncode == 0, result.stdout + result.stderr

    @pytest.mark.parametrize(
        ("usage", "rule"),
        [
            pytest.param(
                "security.allow_scoped_api_key(McpPrinterOperation.READ)\n",
                "invalid-argument-type",
                id="printer-operation-on-a-library-route",
            ),
            pytest.param(
                "security.allow_mcp_printer_operation(ApiKeyOperation.READ)\n",
                "invalid-argument-type",
                id="library-operation-on-a-printer-route",
            ),
            pytest.param(
                "security._API_KEY_OPERATION.declare("
                "endpoint, McpPrinterOperation.READ)\n",
                "invalid-argument-type",
                id="incompatible-attribute-written",
            ),
            pytest.param(
                "operation: McpPrinterOperation | None = "
                "security._API_KEY_OPERATION.declared_by(endpoint)\n",
                "invalid-assignment",
                id="incompatible-attribute-read",
            ),
            pytest.param(
                "security.allow_scoped_api_key(ApiKeyOperation.READ)(endpoint)('1')\n",
                "invalid-argument-type",
                id="library-declaration-keeps-the-signature",
            ),
            pytest.param(
                "security.allow_mcp_printer_operation(McpPrinterOperation.READ)"
                "(endpoint)('1')\n",
                "invalid-argument-type",
                id="printer-declaration-keeps-the-signature",
            ),
            pytest.param(
                "security.allow_mcp_administration(endpoint)('1')\n",
                "invalid-argument-type",
                id="administration-declaration-keeps-the-signature",
            ),
            pytest.param(
                "class Narrower(security.BearerToken):\n"
                "    async def __call__(self, request: Request) -> str | None:\n"
                "        return None\n",
                "incompatible-method-override",
                id="narrower-connection",
            ),
        ],
    )
    def test_reports_an_incompatible_use(
        self, tmp_path: Path, usage: str, rule: str
    ) -> None:
        result = _check(tmp_path, usage)

        assert result.returncode == 1, result.stdout + result.stderr
        assert f"error[{rule}]" in result.stdout
        assert "Found 1 diagnostic" in result.stdout
