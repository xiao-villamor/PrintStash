"""What a finished print actually cost, and what it consumed.

A completed job records numbers people plan with, so where each one comes from matters
more than the arithmetic. The rule is **measured beats estimated**: a printer that reports
what it really used wins over the slicer's guess, and a spool's own linked filament
profile wins over a fuzzy material-name match, because a fuzzy match on "PLA" will happily
price a print with somebody else's spool.

A revision is promoted to `known_good` only from an unset or `needs_test`
status. A human's failed verdict remains authoritative.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import pytest
from sqlmodel import Session

from app.db.models import (
    DerivativeKind,
    FilamentProfile,
    File,
    FileRevisionStatus,
    FileType,
    Metadata,
)
from app.modules.printing import print_results
from app.modules.work import events
from tests.factories import (
    build_file,
    build_model,
    build_print_job,
    print_job_config,
)
from tests.factories.stock_reservations import build_sliced_demand


def _seed_file(db_session: Session, *, sha: str) -> File:
    m = build_model(db_session, name="M", slug=f"m-{sha}", hash=sha * 64)
    f = build_file(
        db_session,
        m,
        path=f"/data/{sha}.gcode",
        filename=f"{sha}.gcode",
        file_type=FileType.GCODE,
        version=1,
        size_bytes=1,
        sha256=sha * 64,
    )
    return f


class TestPlateCost:
    @pytest.fixture
    def project(self, make_file, make_model, make_derivative):
        project = make_file(
            make_model(),
            filename="plates.3mf",
            file_type=FileType.THREE_MF,
            metadata={"filament_weight_g": 100, "filament_cost": 4},
        )
        make_derivative(
            project,
            DerivativeKind.METADATA,
            output_json=json.dumps(
                {
                    "plate_metadata": [
                        {
                            "number": 2,
                            "metadata": {"filament_weight_g": 25, "filament_cost": 1},
                        }
                    ]
                }
            ),
        )
        return project

    def test_prices_the_archived_plate(self, db_session, project, make_print_job):
        job = make_print_job(
            project,
            source="external",
            artifact_evidence="project_archived",
            external_plate_index=2,
        )

        result = print_results.resolve_completion_cost(db_session, job)

        assert result == (25, 1)

    def test_omits_an_unpublished_plate(self, db_session, project, make_print_job):
        job = make_print_job(project, plate_index=3, external_plate_index=2)

        result = print_results.resolve_completion_cost(db_session, job)

        assert result == (None, None)

    @pytest.mark.parametrize(
        ("weights", "expected"),
        [
            pytest.param({0: 10, 2: 15}, 25, id="two-filaments"),
            pytest.param({0: 10, 2: None}, None, id="missing-weight"),
            pytest.param({}, None, id="no-requirements"),
        ],
    )
    def test_totals_only_complete_plate_requirements(
        self,
        db_session,
        make_file,
        make_model,
        make_derivative,
        make_print_job,
        weights,
        expected,
    ):
        artifact = make_file(
            make_model(), filename="pair.gcode.3mf", file_type=FileType.GCODE
        )
        make_derivative(
            artifact,
            DerivativeKind.METADATA,
            output_json=json.dumps({"plate_metadata": [{"number": 2, "metadata": {}}]}),
        )
        build_sliced_demand(db_session, artifact, 2, weights)
        job = make_print_job(artifact, plate_index=2)

        result = print_results.resolve_completion_cost(db_session, job)

        assert result == (expected, None)

    def test_prefers_measured_plate_usage(self, db_session, project, make_print_job):
        job = make_print_job(project, plate_index=2, filament_used_g=10)

        result = print_results.resolve_completion_cost(db_session, job)

        assert result == (10, None)


class TestResolveCompletionCost:
    @pytest.mark.parametrize("grams", [0, 20], ids=["zero", "positive"])
    def test_prefers_local_weight(
        self, db_session, make_file, make_model, make_print_job, grams
    ):
        artifact = make_file(
            make_model(), filename="local.gcode", metadata={"filament_weight_g": grams}
        )
        job = make_print_job(artifact)

        result = print_results.resolve_completion_cost(
            db_session, job, reported_slicer_g=50
        )

        assert result == (grams, None)

    def test_measured_values_win_over_slicer_estimate(self, db_session: Session):
        db_session.add(
            FilamentProfile(
                name="Hatchbox PLA",
                material_type="PLA",
                material_brand="Hatchbox",
                cost_per_kg=20.0,
            )
        )
        db_session.commit()
        f = _seed_file(db_session, sha="1")
        db_session.add(
            Metadata(file_id=f.id, material_type="PLA", material_brand="Hatchbox")
        )
        db_session.commit()

        job = print_job_config(
            f, remote_filename="x", filament_used_g=50.0, actual_duration_s=600
        )
        grams, cost = print_results.resolve_completion_cost(db_session, job)
        assert (grams, cost) == (50.0, 1.0)

    def test_falls_back_to_slicer_estimate_grams(self, db_session: Session):
        db_session.add(
            FilamentProfile(
                name="Hatchbox PLA",
                material_type="PLA",
                material_brand="Hatchbox",
                cost_per_kg=20.0,
            )
        )
        db_session.commit()
        f = _seed_file(db_session, sha="2")
        db_session.add(
            Metadata(
                file_id=f.id,
                material_type="PLA",
                material_brand="Hatchbox",
                filament_weight_g=30.0,
            )
        )
        db_session.commit()

        job = print_job_config(f, remote_filename="x")
        grams, cost = print_results.resolve_completion_cost(db_session, job)
        assert (grams, cost) == (30.0, 0.6)

    def test_slicer_cost_used_when_no_profile_match(self, db_session: Session):
        f = _seed_file(db_session, sha="3")
        db_session.add(
            Metadata(
                file_id=f.id,
                material_type="ABS",
                filament_weight_g=10.0,
                filament_cost=3.5,
            )
        )
        db_session.commit()

        job = print_job_config(f, remote_filename="x")
        _, cost = print_results.resolve_completion_cost(db_session, job)
        assert cost == 3.5

    def test_spool_linked_profile_preferred_over_fuzzy_match(self, db_session: Session):
        db_session.add_all(
            [
                FilamentProfile(
                    name="Fuzzy PLA",
                    material_type="PLA",
                    material_brand="Hatchbox",
                    cost_per_kg=20.0,
                ),
                FilamentProfile(
                    name="Spool profile",
                    material_type="PLA",
                    material_brand="Other",
                    cost_per_kg=50.0,
                    spoolman_filament_id=7,
                ),
            ]
        )
        db_session.commit()
        f = _seed_file(db_session, sha="4")
        db_session.add(
            Metadata(file_id=f.id, material_type="PLA", material_brand="Hatchbox")
        )
        db_session.commit()

        job = print_job_config(
            f, remote_filename="x", filament_used_g=100.0, spool_filament_id=7
        )
        grams, cost = print_results.resolve_completion_cost(db_session, job)
        # 100g @ 50/kg via the exact spool profile, not the fuzzy 20/kg match.
        assert (grams, cost) == (100.0, 5.0)


class TestLinkedProfileForSpool:
    def test_finds_the_profile_a_spool_was_synced_from(
        self, db_session: Session
    ) -> None:
        profile = FilamentProfile(
            name="PETG", material_type="PETG", cost_per_kg=20.0, spoolman_filament_id=7
        )
        db_session.add(profile)
        db_session.commit()

        found = print_results.linked_profile_for_spool(db_session, 7)

        assert found is not None
        assert found.id == profile.id

    def test_finds_nothing_for_a_spool_with_no_synced_profile(
        self, db_session: Session
    ) -> None:
        assert print_results.linked_profile_for_spool(db_session, 999) is None

    def test_asks_nothing_when_the_job_names_no_filament(
        self, db_session: Session
    ) -> None:
        assert print_results.linked_profile_for_spool(db_session, None) is None


class TestMarkKnownGoodIfEligible:
    def test_requires_operator_verdict_for_experimental_revision(
        self, db_session, make_file, make_model
    ):
        from app.db.models import FileRevisionStatus

        row = make_file(
            make_model(),
            manual_promotion_only=True,
            status=FileRevisionStatus.NEEDS_TEST,
        )

        changed = print_results.mark_known_good_if_eligible(db_session, row.id)

        assert not changed
        db_session.refresh(row)
        assert row.revision_status == FileRevisionStatus.NEEDS_TEST

    def test_promotes_a_revision_that_has_never_been_judged(
        self, db_session: Session
    ) -> None:
        from app.db.models import FileRevisionStatus

        row = _seed_file(db_session, sha="a")

        assert print_results.mark_known_good_if_eligible(db_session, row.id) is True
        db_session.refresh(row)
        assert row.revision_status == FileRevisionStatus.KNOWN_GOOD

    def test_promotes_a_revision_that_was_awaiting_a_test(
        self, db_session: Session
    ) -> None:
        from app.db.models import FileRevisionStatus

        row = _seed_file(db_session, sha="b")
        row.revision_status = FileRevisionStatus.NEEDS_TEST
        db_session.add(row)
        db_session.commit()

        assert print_results.mark_known_good_if_eligible(db_session, row.id) is True

    def test_never_overwrites_a_humans_verdict(self, db_session: Session) -> None:
        from app.db.models import FileRevisionStatus

        row = _seed_file(db_session, sha="c")
        row.revision_status = FileRevisionStatus.FAILED
        db_session.add(row)
        db_session.commit()

        # One lucky print does not undo somebody marking this revision bad.
        assert print_results.mark_known_good_if_eligible(db_session, row.id) is False
        db_session.refresh(row)
        assert row.revision_status == FileRevisionStatus.FAILED

    def test_reports_a_revision_that_does_not_exist(self, db_session: Session) -> None:
        assert print_results.mark_known_good_if_eligible(db_session, 999_999) is False

    def test_reports_a_revision_that_is_in_the_trash(self, db_session: Session) -> None:
        from app.core.time import utcnow

        row = _seed_file(db_session, sha="d")
        row.deleted_at = utcnow()
        db_session.add(row)
        db_session.commit()

        assert print_results.mark_known_good_if_eligible(db_session, row.id) is False


class TestMaterialTypeForFile:
    def test_reports_the_material_the_slicer_recorded(
        self, db_session: Session
    ) -> None:
        row = _seed_file(db_session, sha="8")
        db_session.add(Metadata(file_id=row.id, material_type="PETG"))
        db_session.commit()

        assert print_results.material_type_for_file(db_session, row.id) == "PETG"

    def test_reports_nothing_for_a_file_with_no_metadata(
        self, db_session: Session
    ) -> None:
        row = _seed_file(db_session, sha="9")

        assert print_results.material_type_for_file(db_session, row.id) is None


class TestResolveCompletionCostWithoutMetadata:
    def test_reports_no_weight_when_neither_the_printer_nor_the_slicer_said(
        self, db_session: Session
    ) -> None:
        row = _seed_file(db_session, sha="A")
        job = build_print_job(db_session, row, remote_filename=row.original_filename)

        grams, cost = print_results.resolve_completion_cost(db_session, job)

        # No number is a better answer than a wrong one when planning spend.
        assert grams is None
        assert cost is None


class TestKnownGoodNotice:
    """An open Model page rereads the Model when a print marks its revision."""

    @pytest.fixture
    def notices(self) -> Iterator[list[tuple[str, dict[str, Any]]]]:
        sent: list[tuple[str, dict[str, Any]]] = []

        class Recorder:
            def publish_threadsafe(self, channel: str, payload: dict[str, Any]) -> None:
                sent.append((channel, payload))

        events.bind(Recorder())
        yield sent
        events.bind(None)

    def test_tells_the_viewers_of_the_model(
        self, db_session: Session, notices: list
    ) -> None:
        row = _seed_file(db_session, sha="e")

        print_results.mark_known_good_if_eligible(db_session, row.id)

        assert notices == [
            (f"model:{row.model_id}", {"type": "model", "model_id": row.model_id})
        ]

    def test_says_nothing_when_the_verdict_stays(
        self, db_session: Session, notices: list
    ) -> None:
        row = _seed_file(db_session, sha="f")
        row.revision_status = FileRevisionStatus.FAILED
        db_session.add(row)
        db_session.commit()

        print_results.mark_known_good_if_eligible(db_session, row.id)

        assert notices == []
