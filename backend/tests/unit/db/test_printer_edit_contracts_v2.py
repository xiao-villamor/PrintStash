"""The LAN settings trigger supports offline DDL on both database engines."""

import io
from collections.abc import Callable

import pytest
from alembic.migration import MigrationContext
from sqlalchemy import create_mock_engine
from sqlalchemy.engine.mock import MockConnection

from app.db import printer_edit_contracts_v2 as contract


class TestPrinterEditContracts:
    @pytest.mark.parametrize("operation", [contract.install, contract.uninstall])
    def test_rejects_an_unsupported_dialect(
        self, operation: Callable[[MockConnection], None]
    ) -> None:
        statements: list[str] = []
        connection = create_mock_engine(
            "mysql://",
            lambda statement, *args, **kwargs: statements.append(str(statement)),
        )
        with pytest.raises(
            ValueError, match="^printer_edit_contract_dialect_unsupported$"
        ):
            operation(connection)
        assert statements == []

    @pytest.mark.parametrize("dialect", ["sqlite", "postgresql"])
    def test_renders_native_edit_protection(self, dialect: str) -> None:
        output = io.StringIO()
        context = MigrationContext.configure(
            dialect_name=dialect, opts={"as_sql": True, "output_buffer": output}
        )
        connection = context.connection
        assert connection is not None
        contract.install(connection)
        installation = output.getvalue()
        assert "CREATE TRIGGER" in installation
        assert "ps_printer_edit_v2" in installation
        assert "edit_version + 1" in installation
        assert 'NEW."name"' in installation
        assert 'NEW."duet_url"' in installation
        assert 'NEW."flashforge_check_code"' in installation

        output.seek(0)
        output.truncate()
        contract.uninstall(connection)
        removal = output.getvalue()
        assert "DROP TRIGGER IF EXISTS ps_printer_edit_v2" in removal
        assert "ps_printer_edit_v1" not in removal
        assert ("DROP FUNCTION" in removal) == (dialect == "postgresql")
