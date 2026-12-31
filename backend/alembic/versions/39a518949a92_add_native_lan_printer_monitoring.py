"""Add native LAN monitoring and migrate native printer enum names to stored values.

The previous printer enum used uppercase member names. Preserve existing settings
versions and references, and block downgrades that would discard connection or
production data.

Revision ID: 39a518949a92
Revises: af2f6fec2d5c
Create Date: 2026-12-25 17:13:20.577385

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op
from app.db import (
    analytics_statistics_capture_v2,
    library_browse_v6,
    library_contracts_v1,
    printer_edit_contracts_v1,
    printer_edit_contracts_v2,
)

revision: str = "39a518949a92"
down_revision: Union[str, Sequence[str], None] = "af2f6fec2d5c"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_LEGACY = sa.Enum(
    "MOONRAKER",
    "BAMBU_LAN",
    "PRUSALINK",
    "ELEGOO_CENTAURI",
    "OCTOPRINT",
    name="printerprovider",
)
_ORIGINAL = "provider IN ('moonraker', 'bambu_lan', 'prusalink', 'elegoo_centauri', 'octoprint')"


def _suspend_triggers() -> None:
    connection = op.get_bind()
    if connection.dialect.name == "sqlite":
        analytics_statistics_capture_v2.uninstall(connection)
    else:
        library_browse_v6.uninstall(connection)


def _restore_triggers() -> None:
    connection = op.get_bind()
    if connection.dialect.name == "sqlite":
        library_contracts_v1.install_sqlite_browse_triggers(connection, "printers")
        analytics_statistics_capture_v2.install(connection)
    library_browse_v6.install(connection)


def _check_downgrade() -> None:
    if op.get_context().as_sql:
        return
    if op.get_bind().scalar(
        sa.text("""
        SELECT 1 WHERE EXISTS (
            SELECT 1 FROM printers WHERE provider IN ('flashforge','duet','creality_lan','ultimaker','raise3d') OR
            creality_url IS NOT NULL OR duet_url IS NOT NULL OR duet_password IS NOT NULL OR
            flashforge_url IS NOT NULL OR flashforge_serial IS NOT NULL OR
            flashforge_check_code IS NOT NULL OR ultimaker_url IS NOT NULL OR
            raise3d_url IS NOT NULL OR raise3d_password IS NOT NULL
        ) OR EXISTS (
            SELECT 1 FROM production_attempts WHERE provider IN ('flashforge','duet','creality_lan','ultimaker','raise3d')
        )
    """)
    ):
        raise RuntimeError(
            "Cannot downgrade while Flashforge, Creality LAN, Duet, UltiMaker or Raise3D data exists"
        )


def upgrade() -> None:
    """Upgrade schema."""
    printer_edit_contracts_v1.uninstall(op.get_bind())
    _suspend_triggers()
    with op.batch_alter_table("printer_history_syncs", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("cursor_run_id", sa.String(length=255), nullable=True)
        )

    with op.batch_alter_table("printers", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("creality_url", sa.String(length=512), nullable=True)
        )
        batch_op.add_column(sa.Column("duet_url", sa.String(length=512), nullable=True))
        batch_op.add_column(sa.Column("duet_password", sa.Text(), nullable=True))
        batch_op.add_column(
            sa.Column("ultimaker_url", sa.String(length=512), nullable=True)
        )
        batch_op.add_column(
            sa.Column("raise3d_url", sa.String(length=512), nullable=True)
        )
        batch_op.add_column(sa.Column("raise3d_password", sa.Text(), nullable=True))
        batch_op.add_column(
            sa.Column("flashforge_url", sa.String(length=512), nullable=True)
        )
        batch_op.add_column(
            sa.Column("flashforge_serial", sa.String(length=128), nullable=True)
        )
        batch_op.add_column(
            sa.Column("flashforge_check_code", sa.Text(), nullable=True)
        )
        batch_op.alter_column(
            "provider",
            existing_type=_LEGACY,
            postgresql_using="provider::text",
            type_=sa.Text(),
            existing_nullable=False,
        )
    op.execute("UPDATE printers SET provider = lower(provider)")
    op.execute(
        """
        UPDATE printers SET provider_variant = NULL
        WHERE provider_variant <> 'generic'
          AND NOT (
            (provider = 'moonraker' AND provider_variant = 'elegoo_neptune4')
            OR (provider = 'elegoo_centauri' AND provider_variant IN (
              'elegoo_centauri_carbon', 'elegoo_centauri_carbon_2'
            ))
          )
        """
    )
    with op.batch_alter_table("printers", schema=None) as batch_op:
        batch_op.create_check_constraint(
            batch_op.f("ck_printers_provider_values"),
            "provider IN ('moonraker', 'bambu_lan', 'prusalink', 'elegoo_centauri', 'octoprint', 'flashforge', 'creality_lan', 'duet', 'ultimaker', 'raise3d')",
        )

    with op.batch_alter_table("production_attempts", schema=None) as batch_op:
        batch_op.drop_constraint(
            batch_op.f("ck_production_attempts_provider_values"), type_="check"
        )
        batch_op.create_check_constraint(
            batch_op.f("ck_production_attempts_provider_values"),
            "provider IN ('moonraker', 'bambu_lan', 'prusalink', 'elegoo_centauri', 'octoprint', 'flashforge', 'creality_lan', 'duet', 'ultimaker', 'raise3d')",
        )

    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP TYPE IF EXISTS printerprovider")
    _restore_triggers()
    printer_edit_contracts_v2.install(op.get_bind())


def downgrade() -> None:
    """Downgrade schema."""
    _check_downgrade()
    printer_edit_contracts_v2.uninstall(op.get_bind())
    _suspend_triggers()
    if op.get_bind().dialect.name == "postgresql":
        _LEGACY.create(op.get_bind(), checkfirst=not op.get_context().as_sql)
    with op.batch_alter_table("production_attempts", schema=None) as batch_op:
        batch_op.drop_constraint(
            batch_op.f("ck_production_attempts_provider_values"), type_="check"
        )
        batch_op.create_check_constraint(
            batch_op.f("ck_production_attempts_provider_values"), _ORIGINAL
        )

    with op.batch_alter_table("printers", schema=None) as batch_op:
        batch_op.drop_constraint(
            batch_op.f("ck_printers_provider_values"), type_="check"
        )
    op.execute("UPDATE printers SET provider = upper(provider)")
    with op.batch_alter_table("printers", schema=None) as batch_op:
        batch_op.alter_column(
            "provider",
            existing_type=sa.Text(),
            type_=_LEGACY,
            postgresql_using="provider::printerprovider",
            existing_nullable=False,
        )
        batch_op.drop_column("flashforge_check_code")
        batch_op.drop_column("flashforge_serial")
        batch_op.drop_column("flashforge_url")
        batch_op.drop_column("raise3d_password")
        batch_op.drop_column("raise3d_url")
        batch_op.drop_column("ultimaker_url")
        batch_op.drop_column("duet_password")
        batch_op.drop_column("duet_url")
        batch_op.drop_column("creality_url")

    with op.batch_alter_table("printer_history_syncs", schema=None) as batch_op:
        batch_op.drop_column("cursor_run_id")

    _restore_triggers()
    printer_edit_contracts_v1.install(op.get_bind())
