"""Filtering the library by how prints ended, at the cost of one pass.

The filter once asked, for every Model, whether a job in that state existed.
An installed vault has no planner statistics, so SQLite answered through the
index on the state and walked every completed print once per Model. A few
thousand of each took seconds and a large library never answered.

The rows here cover what the rewritten predicate must keep: live jobs only, one
job satisfying every print condition, and nothing outside the reader's folders.
The growth tests hold the cost to the size of the library, with and without
statistics.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta

import pytest
from sqlmodel import Session, col, select

from app.core.time import utcnow
from app.db.models import (
    SENTINEL_FILE_HASH,
    Collection,
    CollectionRole,
    File,
    Model,
    PrintJobState,
    PrintVerdict,
    User,
)
from app.modules.library import outliner
from app.modules.library.model_views import browse, facets, listing
from app.schemas.library_browse import BrowseQuery
from app.schemas.models import ModelFilters
from app.schemas.outliner import OutlinerQuery
from tests.factories import (
    build_collection,
    build_file,
    build_model,
    build_print_job,
    build_printer,
    build_user,
    grant_collection_role,
)
from tests.factories.library_scale import build_library_at_scale
from tests.factories.print_history_scale import build_print_history_at_scale
from tests.factories.print_reviews import build_print_review
from tests.fakes.sqlite_work import sqlite_work

COMPLETED = PrintJobState.COMPLETED
FAILED = PrintJobState.FAILED
CANCELLED = PrintJobState.CANCELLED
QUEUED = PrintJobState.QUEUED
UNEXPLAINED = {"error": "print_end_unexplained"}
AUGUST = datetime(2026, 8, 10)
JULY = datetime(2026, 7, 10)

PRINTED = {
    "completed",
    "failed",
    "cancelled",
    "mixed",
    "twice",
    "queued",
    "private",
    "came-out-bad",
    "stopped-bad",
    "stopped-good",
    "failed-good",
    "failed-bad",
    "unexplained",
    "unexplained-good",
    "unexplained-bad",
}

FILTERED = [
    pytest.param(
        {"print_outcome": [COMPLETED]},
        {
            "completed",
            "mixed",
            "twice",
            "private",
            "stopped-good",
            "failed-good",
            "unexplained-good",
        },
        id="completed",
    ),
    pytest.param(
        {"print_outcome": [FAILED]},
        {
            "failed",
            "mixed",
            "came-out-bad",
            "stopped-bad",
            "failed-bad",
            "unexplained-bad",
        },
        id="failed",
    ),
    pytest.param({"print_outcome": [CANCELLED]}, {"cancelled"}, id="cancelled"),
    pytest.param({"print_outcome": [QUEUED]}, {"queued"}, id="queued"),
    pytest.param(
        {"print_outcome": [PrintJobState.PRINTING]}, set(), id="outcome-nobody-has"
    ),
    pytest.param(
        {"print_outcome": [COMPLETED, FAILED]},
        PRINTED - {"cancelled", "queued", "unexplained"},
        id="two-outcomes",
    ),
    pytest.param(
        {"print_outcome": [COMPLETED, CANCELLED]},
        PRINTED
        - {
            "failed",
            "came-out-bad",
            "stopped-bad",
            "failed-bad",
            "queued",
            "unexplained",
            "unexplained-bad",
        },
        id="all-but-failed",
    ),
    pytest.param(
        {"print_outcome": [FAILED, CANCELLED]},
        {
            "failed",
            "mixed",
            "came-out-bad",
            "stopped-bad",
            "failed-bad",
            "cancelled",
            "unexplained-bad",
        },
        id="all-but-completed",
    ),
    pytest.param(
        {"print_outcome": [COMPLETED, FAILED, CANCELLED]},
        PRINTED - {"queued", "unexplained"},
        id="every-ending",
    ),
    pytest.param(
        {"print_outcome": list(PrintJobState)},
        PRINTED - {"unexplained"},
        id="every-state",
    ),
    pytest.param(
        {"print_outcome": [FAILED], "printed": True},
        {
            "failed",
            "mixed",
            "came-out-bad",
            "stopped-bad",
            "failed-bad",
            "unexplained-bad",
        },
        id="printed-with-an-outcome",
    ),
    pytest.param(
        {"print_outcome": [FAILED], "printed": False},
        set(),
        id="unprinted-with-an-outcome",
    ),
    pytest.param(
        {"print_outcome": [COMPLETED], "printed_after": datetime(2026, 8, 1)},
        {
            "completed",
            "twice",
            "private",
            "stopped-good",
            "failed-good",
            "unexplained-good",
        },
        id="outcome-inside-a-date-range",
    ),
    pytest.param(
        {"print_outcome": [COMPLETED], "print_duration_min_s": 600},
        {"twice"},
        id="outcome-with-a-duration",
    ),
    pytest.param(
        {"printed": True},
        PRINTED - {"queued"},
        id="printed",
    ),
    pytest.param(
        {"printed": False},
        {"never", "queued", "sent", "refused", "job-trashed", "job-absorbed"},
        id="unprinted",
    ),
]


@pytest.fixture
def shared(db_session: Session) -> Collection:
    return build_collection(db_session, "Shared", slug="shared", path="shared")


@pytest.fixture
def workshop(db_session: Session, shared: Collection) -> None:
    private = build_collection(db_session, "Private", slug="private", path="private")

    def printed(name: str, *jobs, collection: Collection = shared, **model) -> None:
        made = build_model(db_session, name, collection=collection, **model)
        record(build_file(db_session, made), *jobs)

    def record(file: File, *jobs) -> None:
        for state, overrides in jobs:
            defaults = {"finished_at": AUGUST, "actual_duration_s": 60}
            build_print_job(db_session, file, state=state, **(defaults | overrides))

    printed("completed", (COMPLETED, {}))
    printed("failed", (FAILED, {}))
    printed("cancelled", (CANCELLED, {}))
    printed("unexplained", (FAILED, UNEXPLAINED))
    printed("queued", (QUEUED, {"finished_at": None, "actual_duration_s": None}))
    printed("sent", (COMPLETED, {"start_requested_at": None}))
    printed("refused", (FAILED, {"start_requested_at": None}))
    printed("mixed", (COMPLETED, {"finished_at": JULY}), (FAILED, {}))
    printed("twice", (COMPLETED, {}), (COMPLETED, {"actual_duration_s": 900}))
    printed("job-trashed", (COMPLETED, {"deleted_at": utcnow()}))
    printed("job-absorbed", (FAILED, {"dedupe_absorbed_at": utcnow()}))
    printed("never")
    judged = {
        "came-out-bad": (COMPLETED, PrintVerdict.BAD, {}),
        "stopped-bad": (CANCELLED, PrintVerdict.BAD, {}),
        "stopped-good": (CANCELLED, PrintVerdict.GOOD, {}),
        "failed-good": (FAILED, PrintVerdict.GOOD, {}),
        "failed-bad": (FAILED, PrintVerdict.BAD, {}),
        "unexplained-good": (FAILED, PrintVerdict.GOOD, UNEXPLAINED),
        "unexplained-bad": (FAILED, PrintVerdict.BAD, UNEXPLAINED),
    }
    for name, (state, verdict, overrides) in judged.items():
        job = build_print_job(
            db_session,
            build_file(db_session, build_model(db_session, name, collection=shared)),
            state=state,
            finished_at=AUGUST,
            actual_duration_s=60,
            **overrides,
        )
        build_print_review(db_session, job, verdict=verdict)
    printed("private", (COMPLETED, {}), collection=private)
    printed("model-trashed", (COMPLETED, {}), (FAILED, {}), trashed=True)
    unattributed = db_session.exec(
        select(File).where(File.sha256 == SENTINEL_FILE_HASH)
    ).one()
    record(unattributed, (COMPLETED, {}), (FAILED, {}))


def _names(session: Session, user: User, filters: ModelFilters) -> list[str]:
    return sorted(
        row.name for row in listing.list_items(session, user, filters=filters)
    )


class TestPrintOutcomeFilter:
    @pytest.mark.parametrize(("filters", "expected"), FILTERED)
    def test_shows_an_administrator_every_matching_model_once(
        self, db_session: Session, workshop: None, filters, expected
    ) -> None:
        admin = build_user(db_session, superuser=True)

        names = _names(db_session, admin, ModelFilters(**filters))

        assert names == sorted(expected)

    @pytest.mark.parametrize(("filters", "expected"), FILTERED)
    def test_hides_other_folders_from_a_restricted_reader(
        self,
        db_session: Session,
        workshop: None,
        shared: Collection,
        filters,
        expected,
    ) -> None:
        reader = build_user(db_session)
        grant_collection_role(db_session, reader, shared, CollectionRole.VIEW)

        names = _names(db_session, reader, ModelFilters(**filters))

        assert names == sorted(expected - {"private"})


class TestPrintOutcomeFacet:
    def test_counts_a_judged_print_as_its_verdict(
        self, db_session: Session, workshop: None
    ) -> None:
        admin = build_user(db_session, superuser=True)

        counted = facets.facets(db_session, admin, ModelFilters()).print_outcome

        assert {item.value: item.count for item in counted} == {
            "completed": 7,
            "failed": 6,
            "cancelled": 1,
        }


def _browse(session: Session, user: User) -> int:
    query = BrowseQuery(print_outcome=[COMPLETED], limit=20)
    return browse.page_items(session, user, query).total


def _facets(session: Session, user: User) -> int:
    result = facets.facets(session, user, ModelFilters(print_outcome=[COMPLETED]))
    return {item.value: item.count for item in result.print_outcome}["completed"]


def _tree(session: Session, user: User) -> int:
    page = outliner.collections(
        session, user, OutlinerQuery(print_outcome=[COMPLETED], limit=20)
    )
    return sum(item.subtree_entry_count for item in page.items)


class TestPrintOutcomeFilterWork:
    @pytest.mark.parametrize("statistics", [False, True], ids=["fresh", "analyzed"])
    @pytest.mark.parametrize("superuser", [True, False], ids=["admin", "reader"])
    @pytest.mark.parametrize(
        "read", [_browse, _facets, _tree], ids=["browse", "facets", "tree"]
    )
    def test_work_grows_with_the_library_instead_of_models_times_prints(
        self,
        db_session: Session,
        no_planner_statistics: None,
        read: Callable[[Session, User], int],
        superuser: bool,
        statistics: bool,
    ) -> None:
        root = build_collection(db_session, "Root", slug="root", path="root")
        user = build_user(db_session, superuser=superuser)
        grant_collection_role(db_session, user, root, CollectionRole.VIEW)
        printer = build_printer(db_session)
        instructions = []
        printed = 0
        for added in (200, 600):
            newest = db_session.exec(select(Model.id).order_by(col(Model.id).desc()))
            before = newest.first() or 0
            build_library_at_scale(db_session, collections=4, models=added, under=root)
            ids = db_session.exec(select(Model.id).where(col(Model.id) > before)).all()
            build_print_history_at_scale(
                db_session,
                model_ids=ids,
                printer_ids=[printer.id],
                prints=added,
                start=AUGUST,
                spacing=timedelta(minutes=1),
            )
            printed += sum(
                offset % 20 != 0 and offset % 50 != 1 for offset in range(added)
            )
            if statistics:
                db_session.connection().exec_driver_sql("ANALYZE")
                db_session.commit()
            with sqlite_work(db_session) as work:
                matched = read(db_session, user)
            instructions.append(work.instructions)
            assert matched == printed

        small, large = instructions
        assert large <= small * 6, instructions
