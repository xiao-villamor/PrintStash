"""Financial lot integrity against physical execution and manufacturing history."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier

import pytest
from sqlalchemy import Engine
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex, CreateTable
from sqlmodel import Session, SQLModel

from app.core.errors import OperationError
from app.db.models import (
    Model,
    MultipartBuild,
    MultipartBuildAttempt,
    MultipartBuildPart,
    PrintJob,
    PrintJobState,
    User,
)
from app.db.models.cost_lots import CostLot, CostLotAttempt
from app.db.models.production_attempts import ProductionAttempt
from app.db.models.shipments import ShipmentAction
from app.modules.printing.expenses import attempt_receipts, lots
from app.modules.printing.expenses.charges import AttemptCharge
from app.modules.printing.production_attempts import record
from app.modules.printing.unattributed import ensure_unattributed_artifact
from app.schemas.cost_lots import (
    LotAttemptLabel,
    LotClose,
    LotDraft,
    LotOutputConfirm,
    LotRead,
    LotVersion,
)
from tests.factories import build_user
from tests.factories.cost_attempts import recorded_attempt
from tests.factories.printers import build_printer
from tests.factories.printing_races import race_engine as race_engine
from tests.factories.shipment_lots import (
    advance,
    create_shipment,
    draft_for,
    persist_closed_lot,
)


def install_charge_boundary(
    monkeypatch: pytest.MonkeyPatch, charges: dict[int, AttemptCharge]
) -> None:
    def charge_for(session: Session, attempt_id: int) -> AttemptCharge:
        assert session.get(ProductionAttempt, attempt_id) is not None
        return charges[attempt_id]

    monkeypatch.setattr(attempt_receipts, "charge_for", charge_for)


@pytest.fixture
def charges(monkeypatch: pytest.MonkeyPatch) -> dict[int, AttemptCharge]:
    result: dict[int, AttemptCharge] = {}
    install_charge_boundary(monkeypatch, result)
    return result


@pytest.fixture
def admin(db_session: Session) -> User:
    return build_user(db_session, superuser=True)


def confirm(
    session: Session, actor: User, lot_id: int, *, produced: int, accepted: int
) -> LotRead:
    review = lots.preview(session, actor, lot_id)
    return lots.confirm_output(
        session,
        actor,
        lot_id,
        LotOutputConfirm(
            version=review.version,
            preview_hash=review.preview_hash,
            produced_units=produced,
            accepted_units=accepted,
        ),
        f"confirm-{review.version}",
    )


@pytest.fixture
def draft_with_charge(
    db_session: Session, admin: User, charges: dict[int, AttemptCharge]
) -> tuple[LotRead, int]:
    attempt = recorded_attempt(db_session)
    assert attempt.id is not None
    charges[attempt.id] = AttemptCharge(attempt.id, 1, "EUR", 3_000_000, False, (), {})
    db_session.commit()
    draft = LotDraft(reference="Trial", currency="EUR", attempt_ids=(attempt.id,))
    return lots.create(db_session, admin, draft, "create"), attempt.id


@pytest.fixture
def assembly(
    db_session: Session, admin: User, charges: dict[int, AttemptCharge]
) -> tuple[LotRead, list[MultipartBuildAttempt]]:
    build = MultipartBuild(
        name="Stand", composition_name="Stand", object_quantity=2, created_by=admin.id
    )
    db_session.add(build)
    db_session.flush()
    assert build.id is not None
    matched: list[MultipartBuildAttempt] = []
    attempt_ids: list[int] = []
    for name, quantity in [("Foot", 2), ("Top", 1)]:
        physical = recorded_attempt(db_session)
        assert physical.id is not None
        component = MultipartBuildPart(
            build_id=build.id,
            name=name,
            quantity=quantity,
            required_units=2 * quantity,
            choices_json="[]",
        )
        db_session.add(component)
        db_session.flush()
        assert component.id is not None
        attempt = MultipartBuildAttempt(
            part_id=component.id,
            job_id=physical.job_id,
            historical_job_id=physical.historical_job_id,
            model_id=physical.model_id,
            revision_id=physical.file_id,
            planned_units=2 * quantity + 1,
        )
        db_session.add(attempt)
        charges[physical.id] = AttemptCharge(
            physical.id, 1, "EUR", 1_000_000, False, (), {}
        )
        attempt_ids.append(physical.id)
        matched.append(attempt)
    db_session.commit()
    lot = lots.create(
        db_session,
        admin,
        LotDraft(
            reference="Stand",
            currency="EUR",
            build_id=build.id,
            attempt_ids=tuple(attempt_ids),
        ),
        "create",
    )
    return lot, matched


def _confirm_components(
    session: Session, components: list[MultipartBuildAttempt]
) -> None:
    from app.modules.printing import multipart_builds
    from app.schemas.multipart_builds import BuildConfirm

    for row in components:
        part = session.get(MultipartBuildPart, row.part_id)
        assert part is not None and row.id is not None
        build = session.get(MultipartBuild, part.build_id)
        assert build is not None and build.created_by is not None
        actor = session.get(User, build.created_by)
        assert actor is not None
        multipart_builds.confirm(
            session,
            actor,
            build,
            row.id,
            BuildConfirm(
                valid_units=row.planned_units,
                version=row.version,
                idempotency_key="test-confirm",
            ),
        )


class TestLots:
    def test_retry_costs_flow_into_one_receipt(
        self, db_session: Session, admin: User, charges: dict[int, AttemptCharge]
    ) -> None:
        failed = recorded_attempt(db_session, failed=True)
        job = db_session.get(PrintJob, failed.job_id)
        assert job is not None
        failed.is_current = False
        job.state = PrintJobState.COMPLETED
        retry = record(db_session, job, observed=True)
        assert retry is not None
        db_session.flush()
        assert failed.id is not None and retry.id is not None
        assert retry.ordinal == 2
        charges[failed.id] = AttemptCharge(
            failed.id, 2, "EUR", 3_000_000, False, (), {"material": "3.000000"}
        )
        charges[retry.id] = AttemptCharge(
            retry.id, 1, "EUR", 5_000_000, False, (), {"machine": "5.000000"}
        )
        db_session.commit()
        draft = LotDraft.model_validate(
            {
                "reference": "Retry",
                "currency": "EUR",
                "attempt_ids": [retry.id, failed.id],
                "lot_lines": [
                    {
                        "kind": "duration",
                        "label": "Assembly",
                        "category": "labor",
                        "minutes": "15",
                        "hourly_rate": "4",
                    }
                ],
                "piece_lines": [
                    {
                        "kind": "fixed",
                        "label": "Bag",
                        "category": "packaging",
                        "amount": "0.10",
                    }
                ],
            }
        )
        lot = lots.create(db_session, admin, draft, "create")
        lot = confirm(db_session, admin, lot.id, produced=5, accepted=4)
        review = lots.preview(db_session, admin, lot.id)
        result = lots.close(
            db_session,
            admin,
            lot.id,
            LotClose(version=lot.version, preview_hash=review.preview_hash),
            "close",
        )
        assert result.receipt is not None
        assert result.receipt.total == "9.400000"
        assert result.receipt.cost_per_unit == "2.350000"
        assert [attempt.version for attempt in result.receipt.attempts] == [2, 1]
        assert result.receipt.attempts[0].breakdown == {"material": "3.000000"}
        assert result.receipt.positions[0].end == 5
        stored_lot = db_session.get(CostLot, result.id)
        assert stored_lot is not None
        assert stored_lot.total_micros == 9_400_000
        stored_link = db_session.get(CostLotAttempt, (result.id, failed.id))
        assert stored_link is not None
        assert stored_link.total_micros == 3_000_000
        assert stored_link.receipt == result.receipt.attempts[0].model_dump(mode="json")

    def test_attempt_claim_is_exclusive(self, race_engine: Engine) -> None:
        with Session(race_engine) as session:
            admins = [build_user(session, superuser=True).id for _ in range(2)]
            attempt_id = recorded_attempt(session).id
            session.commit()
        assert attempt_id is not None
        draft = LotDraft(
            reference="One attempt", currency="EUR", attempt_ids=(attempt_id,)
        )
        ready = Barrier(2, timeout=10)

        def claim(actor_id: int | None) -> str:
            with Session(race_engine) as session:
                actor = session.get(User, actor_id)
                assert actor is not None
                ready.wait()
                try:
                    lots.create(session, actor, draft, "same-key")
                except OperationError as exc:
                    return exc.detail
                return "created"

        with ThreadPoolExecutor(max_workers=2) as pool:
            assert sorted(pool.map(claim, admins)) == [
                "cost_lot_attempt_assigned",
                "created",
            ]
        with Session(race_engine) as session:
            actor = session.get(User, admins[0])
            assert actor is not None
            assert len(lots.page(session, actor, 0, 50).items) == 1

    @pytest.mark.parametrize(
        ("technical_total", "subtotal", "expected"),
        [
            (None, "1.200000", "1.200000"),
            (None, None, None),
            (0, None, "0.000000"),
        ],
    )
    def test_missing_cost_preserves_partial(
        self,
        db_session: Session,
        admin: User,
        charges: dict[int, AttemptCharge],
        draft_with_charge: tuple[LotRead, int],
        technical_total: int | None,
        subtotal: str | None,
        expected: str | None,
    ) -> None:
        lot, attempt_id = draft_with_charge
        charges[attempt_id] = replace(
            charges[attempt_id],
            total_micros=technical_total,
            missing=("electricity",),
            breakdown={"subtotal": subtotal},
        )
        lot = confirm(db_session, admin, lot.id, produced=1, accepted=1)
        review = lots.preview(db_session, admin, lot.id)
        assert review.known_subtotal == expected
        assert review.total is None
        assert "electricity" in review.missing
        assert not review.positions
        with pytest.raises(OperationError, match="cost_lot_incomplete"):
            lots.close(
                db_session,
                admin,
                lot.id,
                LotClose(version=review.version, preview_hash=review.preview_hash),
                "close",
            )
        assert lots.get(db_session, admin, lot.id).receipt is None

    def test_estimated_cost_requires_consent(
        self,
        db_session: Session,
        admin: User,
        charges: dict[int, AttemptCharge],
        draft_with_charge: tuple[LotRead, int],
    ) -> None:
        lot, attempt_id = draft_with_charge
        charges[attempt_id] = replace(charges[attempt_id], estimated=True)
        lot = confirm(db_session, admin, lot.id, produced=1, accepted=1)
        review = lots.preview(db_session, admin, lot.id)
        command = LotClose(version=review.version, preview_hash=review.preview_hash)
        with pytest.raises(
            OperationError, match="cost_lot_estimates_require_acceptance"
        ):
            lots.close(db_session, admin, lot.id, command, "close")
        result = lots.close(
            db_session,
            admin,
            lot.id,
            command.model_copy(update={"accept_estimates": True}),
            "close",
        )
        assert result.receipt is not None
        assert result.receipt.estimated
        assert result.receipt.accepted_estimates

    def test_archived_draft_releases_attempt(
        self, db_session: Session, admin: User, draft_with_charge: tuple[LotRead, int]
    ) -> None:
        lot, attempt_id = draft_with_charge
        archived = lots.archive(
            db_session, admin, lot.id, LotVersion(version=lot.version), "archive"
        )
        second = lots.create(
            db_session,
            admin,
            LotDraft(
                reference="Replacement", currency="EUR", attempt_ids=(attempt_id,)
            ),
            "replace",
        )
        assert second.id != lot.id
        assert second.attempt_ids == archived.attempt_ids == (attempt_id,)
        assert archived.state == "archived"
        assert archived.receipt is None

    def test_build_requires_confirmed_components(
        self,
        db_session: Session,
        admin: User,
        assembly: tuple[LotRead, list[MultipartBuildAttempt]],
    ) -> None:
        lot, components = assembly
        review = lots.preview(db_session, admin, lot.id)
        assert review.evidence.assembly is not None
        assert review.evidence.assembly.max_complete_units == 0
        assert not review.positions
        with pytest.raises(
            OperationError, match="cost_lot_build_components_unconfirmed"
        ):
            confirm(db_session, admin, lot.id, produced=0, accepted=0)
        _confirm_components(db_session, components)
        review = lots.preview(db_session, admin, lot.id)
        assert review.evidence.assembly is not None
        assert (
            review.evidence.assembly.max_complete_units == 2
        )  # limited to the requested build
        assert review.evidence.assembly.components[0].valid_units == 5
        with pytest.raises(OperationError, match="cost_lot_build_output_exceeded"):
            confirm(db_session, admin, lot.id, produced=3, accepted=2)
        assert (
            confirm(db_session, admin, lot.id, produced=2, accepted=1).accepted_units
            == 1
        )

    def test_build_correction_requires_new_confirmation(
        self,
        db_session: Session,
        admin: User,
        assembly: tuple[LotRead, list[MultipartBuildAttempt]],
    ) -> None:
        lot, components = assembly
        _confirm_components(db_session, components)
        lot = confirm(db_session, admin, lot.id, produced=2, accepted=2)
        review = lots.preview(db_session, admin, lot.id)
        components[0].version += 1
        components[0].valid_units = 1
        db_session.commit()
        with pytest.raises(OperationError, match="cost_lot_preview_changed"):
            lots.close(
                db_session,
                admin,
                lot.id,
                LotClose(version=review.version, preview_hash=review.preview_hash),
                "stale",
            )
        refreshed = lots.preview(db_session, admin, lot.id)
        assert not refreshed.output_confirmed
        assert refreshed.accepted_units is None
        assert not refreshed.positions

    def test_postgresql_custody_ddl(
        self,
    ) -> None:
        dialect = postgresql.dialect()
        tables = SQLModel.metadata.tables
        assignment = str(
            CreateTable(tables["cost_lot_attempts"]).compile(dialect=dialect)
        )
        assert (
            "FOREIGN KEY(attempt_id) REFERENCES production_attempts (id)" in assignment
        )
        assert "total_micros BIGINT" in assignment
        for table, index, predicate in [
            (
                "cost_lot_attempts",
                "uq_cost_lot_attempts_active_attempt",
                "WHERE active",
            ),
            (
                "cost_lots",
                "uq_cost_lots_live_build",
                "WHERE build_id IS NOT NULL AND state <> 'archived'",
            ),
        ]:
            constraint = next(
                item for item in tables[table].indexes if item.name == index
            )
            ddl = str(CreateIndex(constraint).compile(dialect=dialect))
            assert ddl.startswith(f"CREATE UNIQUE INDEX {index}")
            assert predicate in ddl

    def test_changed_breakdown_invalidates_close(
        self,
        db_session: Session,
        admin: User,
        charges: dict[int, AttemptCharge],
        draft_with_charge: tuple[LotRead, int],
    ) -> None:
        lot, attempt_id = draft_with_charge
        lot = confirm(db_session, admin, lot.id, produced=1, accepted=1)
        review = lots.preview(db_session, admin, lot.id)
        charges[attempt_id] = replace(
            charges[attempt_id], breakdown={"material": "3.000000"}
        )
        current = lots.preview(db_session, admin, lot.id)
        assert current.total == review.total
        assert current.preview_hash != review.preview_hash
        with pytest.raises(OperationError, match="cost_lot_preview_changed"):
            lots.close(
                db_session,
                admin,
                lot.id,
                LotClose(version=review.version, preview_hash=review.preview_hash),
                "close",
            )

    def test_foreign_currency_cannot_contribute(
        self,
        db_session: Session,
        admin: User,
        charges: dict[int, AttemptCharge],
        draft_with_charge: tuple[LotRead, int],
    ) -> None:
        lot, attempt_id = draft_with_charge
        charges[attempt_id] = replace(charges[attempt_id], currency="USD")
        lot = confirm(db_session, admin, lot.id, produced=1, accepted=1)
        review = lots.preview(db_session, admin, lot.id)
        assert review.attempts[0].currency == "USD"
        assert review.attempts[0].total == "3.000000"
        assert "cost_lot_currency_mismatch" in review.missing
        assert review.known_subtotal is None
        assert review.total is None

    def test_closed_lot_retains_attempt(
        self,
        db_session: Session,
        admin: User,
        draft_with_charge: tuple[LotRead, int],
    ) -> None:
        lot, attempt_id = draft_with_charge
        lot = confirm(db_session, admin, lot.id, produced=1, accepted=1)
        review = lots.preview(db_session, admin, lot.id)
        closed = lots.close(
            db_session,
            admin,
            lot.id,
            LotClose(version=review.version, preview_hash=review.preview_hash),
            "close",
        )
        with pytest.raises(OperationError, match="cost_lot_not_draft"):
            lots.archive(
                db_session, admin, lot.id, LotVersion(version=closed.version), "archive"
            )
        draft = LotDraft(
            reference="Duplicate", currency="EUR", attempt_ids=(attempt_id,)
        )
        with pytest.raises(OperationError, match="cost_lot_attempt_assigned"):
            lots.create(db_session, admin, draft, "duplicate")
        assert lots.get(db_session, admin, lot.id) == closed


class TestLotReadLabels:
    """Reads name what the operator recognizes; receipts keep only identities."""

    def test_page_reports_each_lots_piece_cost_with_its_free_pieces(
        self, db_session: Session, admin: User, draft_with_charge: tuple[LotRead, int]
    ) -> None:
        draft, _ = draft_with_charge
        closed = persist_closed_lot(db_session, "EUR", 8, 64_910_000)
        loss = persist_closed_lot(db_session, "EUR", 0, 5_000_000)
        db_session.commit()
        shipment = create_shipment(db_session, admin, draft_for(closed, 2))
        advance(db_session, admin, ShipmentAction.RESERVE, shipment.id)

        items = {row.id: row for row in lots.page(db_session, admin, 0, 50).items}

        # The same half-up average the lot receipt freezes at closing.
        assert (items[closed].cost_per_unit, items[closed].available_units) == (
            "8.113750",
            6,
        )
        assert (items[loss].cost_per_unit, items[loss].available_units) == (None, 0)
        assert (items[draft.id].cost_per_unit, items[draft.id].available_units) == (
            None,
            None,
        )

    def test_piece_cost_matches_the_closed_receipt(
        self, db_session: Session, admin: User, draft_with_charge: tuple[LotRead, int]
    ) -> None:
        lot, _ = draft_with_charge
        lot = confirm(db_session, admin, lot.id, produced=3, accepted=3)
        review = lots.preview(db_session, admin, lot.id)
        closed = lots.close(
            db_session,
            admin,
            lot.id,
            LotClose(version=review.version, preview_hash=review.preview_hash),
            "close",
        )
        assert closed.receipt is not None
        assert closed.cost_per_unit == closed.receipt.cost_per_unit == "1.000000"
        assert closed.available_units == 3

    def test_detail_names_each_attempts_model_printer_file(
        self, db_session: Session, admin: User, draft_with_charge: tuple[LotRead, int]
    ) -> None:
        lot, attempt_id = draft_with_charge
        printer = build_printer(db_session, "Workshop SV08")
        attempt = db_session.get(ProductionAttempt, attempt_id)
        assert attempt is not None
        attempt.printer_id = printer.id
        db_session.add(attempt)
        db_session.commit()
        model = db_session.get(Model, attempt.model_id)
        assert model is not None

        labels = lots.get(db_session, admin, lot.id).attempt_labels

        assert labels == (
            LotAttemptLabel(
                attempt_id=attempt_id,
                model_name=model.name,
                printer_name=printer.name,
                file_name=attempt.remote_filename,
            ),
        )

    def test_candidates_name_their_model_without_a_printer(
        self, db_session: Session, admin: User, draft_with_charge: tuple[LotRead, int]
    ) -> None:
        other = recorded_attempt(db_session)
        db_session.commit()

        candidate = next(
            row
            for row in lots.candidates(db_session, admin, 0, 50, None, None).items
            if row.id == other.id
        )

        other_model = db_session.get(Model, other.model_id)
        assert other_model is not None
        assert (candidate.model_name, candidate.printer_name) == (
            other_model.name,
            None,
        )

    def test_external_print_has_no_library_model_name(
        self, db_session: Session, admin: User, draft_with_charge: tuple[LotRead, int]
    ) -> None:
        lot, attempt_id = draft_with_charge
        _, sentinel_model = ensure_unattributed_artifact(db_session)
        attempt = db_session.get(ProductionAttempt, attempt_id)
        assert attempt is not None
        attempt.model_id = sentinel_model
        db_session.add(attempt)
        db_session.commit()

        (label,) = lots.get(db_session, admin, lot.id).attempt_labels

        assert label.model_name is None
        assert label.file_name == attempt.remote_filename

    def test_renaming_a_model_keeps_the_preview_valid(
        self, db_session: Session, admin: User, draft_with_charge: tuple[LotRead, int]
    ) -> None:
        lot, attempt_id = draft_with_charge
        before = lots.preview(db_session, admin, lot.id).preview_hash
        attempt = db_session.get(ProductionAttempt, attempt_id)
        assert attempt is not None
        model = db_session.get(Model, attempt.model_id)
        assert model is not None
        model.name = "Renamed for the shop"
        db_session.add(model)
        db_session.commit()

        assert lots.preview(db_session, admin, lot.id).preview_hash == before
        (label,) = lots.get(db_session, admin, lot.id).attempt_labels
        assert label.model_name == "Renamed for the shop"
