"""The recovery point index is rebuilt from what a repository holds, never guessed.

An entry with doubtful tags is left out, and one that contradicts what was already
recorded stops the rebuild.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime

import pytest
from sqlmodel import Session, select

from app.db.models.rustic import RusticSnapshot
from app.modules.backups.rustic import catalog
from app.modules.backups.rustic.cli import RusticError, Snapshot
from tests.factories.credentials import build_rustic_repository

RUN = "b" * 32
DIGEST = "d" * 64
SNAPSHOT = "a" * 64


def _listed(identifier: str = SNAPSHOT, digest: str = DIGEST) -> Snapshot:
    return Snapshot(
        identifier,
        datetime(2026, 1, 1),
        catalog.tags(RUN, digest, scheduled=False),
        identifier,
        1000,
        100,
        0,
    )


class TestInventory:
    @pytest.mark.parametrize(
        "extra",
        [
            pytest.param("ps-backup-" + "c" * 32, id="two-runs"),
            pytest.param("ps-sha256-" + "c" * 64, id="two-digests"),
        ],
    )
    def test_leaves_out_a_snapshot_with_doubtful_tags(self, extra: str) -> None:
        listed = _listed()

        assert (
            catalog.inventory("r" * 32, [replace(listed, tags=(*listed.tags, extra))])
            == []
        )

    def test_refuses_a_repository_that_lists_one_id_twice(self) -> None:
        with pytest.raises(RusticError, match="rustic_ambiguous_snapshot"):
            catalog.inventory("r" * 32, [_listed(), _listed()])


class TestReplace:
    def test_forgets_what_the_repository_no_longer_holds(
        self, db_session: Session
    ) -> None:
        row = build_rustic_repository(db_session)
        catalog.replace(
            db_session,
            row.id,
            catalog.inventory(row.id, [_listed(), _listed("f" * 64)]),
        )
        db_session.commit()

        catalog.replace(db_session, row.id, catalog.inventory(row.id, [_listed()]))
        db_session.commit()

        kept = db_session.exec(select(RusticSnapshot)).all()
        assert [entry.snapshot_id for entry in kept] == [SNAPSHOT]

    def test_refuses_an_entry_whose_contents_changed(self, db_session: Session) -> None:
        row = build_rustic_repository(db_session)
        catalog.replace(db_session, row.id, catalog.inventory(row.id, [_listed()]))
        db_session.commit()

        with pytest.raises(RusticError, match="rustic_catalog_conflict"):
            catalog.replace(
                db_session,
                row.id,
                catalog.inventory(row.id, [_listed(digest="c" * 64)]),
            )
        db_session.rollback()

        assert db_session.exec(select(RusticSnapshot)).one().manifest_sha256 == DIGEST
