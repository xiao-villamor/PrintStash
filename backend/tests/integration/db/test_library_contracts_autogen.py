"""Autogeneration adds the Library database contract once per schema."""

import pytest
from alembic.autogenerate.api import AutogenContext
from alembic.migration import MigrationContext
from alembic.operations.ops import UpgradeOps
from sqlalchemy import create_engine, text

from app.db import (
    library_authorization_v2,
    library_browse_v2,
    library_browse_v3,
    library_browse_v4,
    library_browse_v5,
    library_browse_v6,
)
from app.db.library_contracts_autogen import compare_library_contracts


class TestCompareLibraryContracts:
    @pytest.mark.parametrize(
        "installed,expected",
        [
            (
                (),
                [
                    ("library_contracts_v1", True),
                    ("library_authorization_v2", True),
                    ("library_browse_v2", True),
                    ("library_browse_v3", True),
                    ("library_browse_v4", True),
                    ("library_browse_v5", True),
                    ("library_browse_v6", True),
                ],
            ),
            (
                ("v1",),
                [
                    ("library_authorization_v2", True),
                    ("library_browse_v2", True),
                    ("library_browse_v3", True),
                    ("library_browse_v4", True),
                    ("library_browse_v5", True),
                    ("library_browse_v6", True),
                ],
            ),
            (
                ("v1", "v2"),
                [
                    ("library_browse_v2", True),
                    ("library_browse_v3", True),
                    ("library_browse_v4", True),
                    ("library_browse_v5", True),
                    ("library_browse_v6", True),
                ],
            ),
            (
                ("v1", "v2", "browse"),
                [
                    ("library_browse_v3", True),
                    ("library_browse_v4", True),
                    ("library_browse_v5", True),
                    ("library_browse_v6", True),
                ],
            ),
            (
                ("v1", "v2", "browse", "browse-v3"),
                [
                    ("library_browse_v4", True),
                    ("library_browse_v5", True),
                    ("library_browse_v6", True),
                ],
            ),
            (
                ("v1", "v2", "browse", "browse-v3", "browse-v4"),
                [("library_browse_v5", True), ("library_browse_v6", True)],
            ),
            (
                ("v1", "v2", "browse", "browse-v3", "browse-v4", "browse-v5"),
                [("library_browse_v6", True)],
            ),
            (
                (
                    "v1",
                    "v2",
                    "browse",
                    "browse-v3",
                    "browse-v4",
                    "browse-v5",
                    "browse-v6",
                ),
                [],
            ),
        ],
        ids=[
            "absent",
            "v1-only",
            "authorization-only",
            "browse-v2",
            "browse-v3",
            "browse-v4",
            "browse-v5",
            "installed",
        ],
    )
    def test_generates_only_the_absent_contracts(
        self, installed: tuple[str, ...], expected: list
    ) -> None:
        engine = create_engine("sqlite://")
        try:
            with engine.begin() as connection:
                if "v1" in installed:
                    connection.execute(
                        text("CREATE TABLE library_revision (id INTEGER PRIMARY KEY)")
                    )
                if "v2" in installed:
                    connection.execute(
                        text(
                            f"CREATE TRIGGER {library_authorization_v2.MARKER} "
                            "AFTER DELETE ON library_revision BEGIN SELECT 1; END"
                        )
                    )
                markers = {
                    "browse": library_browse_v2.MARKER,
                    "browse-v3": library_browse_v3.MARKER,
                    "browse-v4": library_browse_v4.MARKER,
                    "browse-v5": library_browse_v5.MARKER,
                    "browse-v6": library_browse_v6.MARKER,
                }
                for version, marker in markers.items():
                    if version not in installed:
                        continue
                    connection.execute(
                        text(
                            f"CREATE TRIGGER {marker} "
                            "AFTER DELETE ON library_revision BEGIN SELECT 1; END"
                        )
                    )
                context = AutogenContext(MigrationContext.configure(connection))
                operations = UpgradeOps([])
                compare_library_contracts(context, operations, set())
                assert operations.as_diffs() == expected
        finally:
            engine.dispose()
