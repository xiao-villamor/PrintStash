"""Render and validate the historical Vault configuration edit triggers."""

import io
from types import ModuleType

import pytest
from alembic.migration import MigrationContext
from sqlalchemy import create_mock_engine

from app.db import (
    config_edit_contracts_v2,
    config_edit_contracts_v4,
    config_edit_contracts_v5,
    config_edit_contracts_v6,
)
from app.db import config_edit_contracts_v3 as contract

VERSIONS = [
    (3, contract),
    (4, config_edit_contracts_v4),
    (5, config_edit_contracts_v5),
    (6, config_edit_contracts_v6),
]


@pytest.mark.parametrize("version, schema", VERSIONS)
class TestInstall:
    def test_rejects_unsupported_dialect(
        self, version: int, schema: ModuleType
    ) -> None:
        statements: list[str] = []
        connection = create_mock_engine(
            "mysql://",
            lambda statement, *args, **kwargs: statements.append(str(statement)),
        )
        with pytest.raises(
            ValueError, match="^config_edit_contract_dialect_unsupported$"
        ):
            schema.install(connection)
        assert statements == []


@pytest.mark.parametrize("version, schema", VERSIONS)
class TestUninstall:
    def test_rejects_unsupported_dialect(
        self, version: int, schema: ModuleType
    ) -> None:
        statements: list[str] = []
        connection = create_mock_engine(
            "mysql://",
            lambda statement, *args, **kwargs: statements.append(str(statement)),
        )
        with pytest.raises(
            ValueError, match="^config_edit_contract_dialect_unsupported$"
        ):
            schema.uninstall(connection)
        assert statements == []


@pytest.mark.parametrize("version, schema", VERSIONS)
class TestOfflineRendering:
    @pytest.mark.parametrize("dialect", ["sqlite", "postgresql"])
    def test_renders_contract_installation(
        self, dialect: str, version: int, schema: ModuleType
    ) -> None:
        output = io.StringIO()
        context = MigrationContext.configure(
            dialect_name=dialect, opts={"as_sql": True, "output_buffer": output}
        )
        schema.install(context.connection)
        rendered = output.getvalue()
        assert "CREATE TRIGGER" in rendered
        assert f"ps_vault_config_edit_v{version}" in rendered
        assert "vault_edit_version + 1" in rendered

    @pytest.mark.parametrize("dialect", ["sqlite", "postgresql"])
    def test_renders_contract_removal(
        self, dialect: str, version: int, schema: ModuleType
    ) -> None:
        output = io.StringIO()
        context = MigrationContext.configure(
            dialect_name=dialect, opts={"as_sql": True, "output_buffer": output}
        )
        schema.uninstall(context.connection)
        rendered = output.getvalue()
        assert f"DROP TRIGGER IF EXISTS ps_vault_config_edit_v{version}" in rendered
        if dialect == "postgresql":
            assert (
                f"DROP FUNCTION IF EXISTS ps_vault_config_edit_v{version}()" in rendered
            )

    def test_create_hook_leaves_offline_metadata_unchanged(
        self, version: int, schema: ModuleType
    ) -> None:
        statements: list[str] = []
        connection = create_mock_engine(
            "postgresql://",
            lambda statement, *args, **kwargs: statements.append(str(statement)),
        )

        schema._fresh_contract(None, connection)

        assert statements == []


class TestFields:
    def test_extends_version_two_with_the_preview_control(self) -> None:
        assert contract.EDIT_FIELDS == (
            *config_edit_contracts_v2.EDIT_FIELDS,
            "derivatives_previews_include_poles",
        )

    def test_version_six_adds_the_pricing_defaults(self) -> None:
        assert config_edit_contracts_v6.EDIT_FIELDS == (
            *config_edit_contracts_v5.EDIT_FIELDS,
            "pricing_defaults",
        )
