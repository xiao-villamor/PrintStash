"""A slicer asks what worked for the parts on its plate."""

import pytest
from sqlalchemy import event

from app.db.models import (
    ApiKeyAccess,
    CollectionRole,
    FileRevisionStatus,
    FileType,
    PrintJobState,
    PrintVerdict,
)
from tests._statements import StatementLog
from tests.factories import build_design_version


def _ask(client, headers, **params):
    response = client.get("/api/v1/plate-history", headers=headers, params=params)
    assert response.status_code == 200, response.text
    return response.json()["parts"]


@pytest.fixture
def plugin(make_user, make_api_key) -> dict[str, str]:
    _, key = make_api_key(
        make_user("owner", superuser=True), access=ApiKeyAccess.LIBRARY_UPLOAD
    )
    return {"Authorization": f"Bearer {key}"}


@pytest.fixture
def bracket(make_model, make_file):
    model = make_model("Bracket")
    return model, make_file(model, file_type=FileType.STL, filename="bracket.stl")


@pytest.fixture
def slice_of(make_file):
    def build(model, **fields):
        return make_file(model, file_type=FileType.GCODE, **fields)

    return build


class TestMatching:
    def test_finds_a_part_by_its_file(self, client, plugin, bracket) -> None:
        model, source = bracket

        [part] = _ask(client, plugin, file_id=source.id)

        assert (part["match"], part["file_id"]) == ("matched", source.id)
        assert (part["model"]["id"], part["model"]["name"]) == (model.id, "Bracket")

    def test_finds_a_part_by_its_file_name(self, client, plugin, bracket) -> None:
        [part] = _ask(client, plugin, name="bracket.stl")

        assert (part["name"], part["model"]["id"]) == ("bracket.stl", bracket[0].id)

    def test_finds_a_part_of_a_kept_project_by_its_revision(
        self, client, plugin, bracket, slice_of
    ) -> None:
        revision = slice_of(bracket[0])

        [part] = _ask(client, plugin, file_id=revision.id)

        assert part["model"]["id"] == bracket[0].id

    def test_a_file_decides_between_models_with_the_same_name(
        self, client, plugin, bracket, make_model, make_file
    ) -> None:
        make_file(make_model("Other"), file_type=FileType.STL, filename="bracket.stl")

        by_file, by_name = _ask(
            client, plugin, file_id=bracket[1].id, name="bracket.stl"
        )

        assert by_file["model"]["id"] == bracket[0].id
        assert by_name == {
            "match": "ambiguous",
            "name": "bracket.stl",
            "file_id": None,
        }

    def test_says_what_it_does_not_know(self, client, plugin) -> None:
        parts = _ask(client, plugin, file_id=999, name="new.stl")

        assert [part["match"] for part in parts] == ["not_found", "not_found"]

    def test_never_names_a_model_someone_cannot_see(
        self, client, make_user, headers_for, bracket
    ) -> None:
        parts = _ask(
            client,
            headers_for(make_user("other")),
            file_id=bracket[1].id,
            name="bracket.stl",
        )

        assert {part["match"] for part in parts} == {"not_found"}

    def test_refuses_more_parts_than_it_can_answer(self, client, plugin) -> None:
        response = client.get(
            "/api/v1/plate-history",
            headers=plugin,
            params={"name": [f"{n}.stl" for n in range(21)]},
        )

        assert response.status_code == 422


class TestRevisions:
    def test_shows_what_is_known_about_a_revision(
        self, client, plugin, bracket, slice_of, make_print_job, make_revision_project
    ) -> None:
        revision = slice_of(
            bracket[0],
            status=FileRevisionStatus.KNOWN_GOOD,
            recommended=True,
            revision_label="Strong",
            revision_notes="Brim 5 mm",
            metadata={"layer_height_mm": 0.2, "material_type": "PETG"},
        )
        make_revision_project(revision)
        for state, times in (
            (PrintJobState.COMPLETED, 3),
            (PrintJobState.FAILED, 1),
        ):
            for _ in range(times):
                make_print_job(revision, state=state)

        [part] = _ask(client, plugin, name="bracket.stl")

        ended = {"completed": 3, "failed": 1, "cancelled": 0}
        [shown] = part["model"]["revisions"]
        assert part["model"]["prints"] == shown["prints"] == ended
        assert shown["revision_label"] == "Strong"
        assert shown["revision_notes"] == "Brim 5 mm"
        assert (shown["layer_height_mm"], shown["material_type"]) == (0.2, "PETG")
        assert shown["is_recommended"] is True
        assert shown["has_project"] is True

    def test_counts_a_print_as_the_person_judged_it(
        self, client, plugin, bracket, slice_of, make_print_job, make_print_review
    ) -> None:
        job = make_print_job(slice_of(bracket[0]), state=PrintJobState.COMPLETED)
        make_print_review(job, verdict=PrintVerdict.BAD)

        [part] = _ask(client, plugin, name="bracket.stl")

        assert part["model"]["prints"] == {
            "completed": 0,
            "failed": 1,
            "cancelled": 0,
        }

    def test_puts_the_most_useful_first(
        self, client, plugin, bracket, slice_of, make_print_job
    ) -> None:
        good, better, failed, chosen = (
            slice_of(bracket[0], version=version, revision_label=label, **fields)
            for version, label, fields in (
                (2, "good", {"status": FileRevisionStatus.KNOWN_GOOD}),
                (3, "better", {"status": FileRevisionStatus.KNOWN_GOOD}),
                (4, "failed", {"status": FileRevisionStatus.FAILED}),
                (5, "chosen", {"recommended": True}),
            )
        )
        make_print_job(better, state=PrintJobState.COMPLETED)

        [part] = _ask(client, plugin, name="bracket.stl")

        assert [row["file_id"] for row in part["model"]["revisions"]] == [
            chosen.id,
            better.id,
            good.id,
            failed.id,
        ]

    def test_lists_five_of_many(self, client, plugin, bracket, slice_of) -> None:
        for version in range(2, 10):
            slice_of(bracket[0], version=version)

        [part] = _ask(client, plugin, name="bracket.stl")

        assert len(part["model"]["revisions"]) == 5
        assert part["model"]["revision_count"] == 8

    def test_marks_the_revisions_of_another_design(
        self, client, plugin, bracket, slice_of, db_session
    ) -> None:
        current = slice_of(bracket[0], version=2)
        earlier = slice_of(
            bracket[0],
            version=3,
            recommended=True,
            design_version=build_design_version(db_session, bracket[0]),
        )

        [part] = _ask(client, plugin, name="bracket.stl")

        assert [
            (row["file_id"], row["same_design"]) for row in part["model"]["revisions"]
        ] == [(current.id, True), (earlier.id, False)]

    def test_keeps_print_results_for_administrators(
        self,
        client,
        make_user,
        make_collection,
        grant_role,
        headers_for,
        make_model,
        make_file,
        slice_of,
        make_print_job,
    ) -> None:
        folder = make_collection("Shared")
        viewer = make_user("viewer")
        grant_role(viewer, folder, CollectionRole.VIEW)
        model = make_model(collection=folder)
        make_file(model, file_type=FileType.STL, filename="shared.stl")
        make_print_job(slice_of(model), state=PrintJobState.FAILED)

        [part] = _ask(client, headers_for(viewer), name="shared.stl")

        assert part["model"]["prints"] is None
        assert [row["prints"] for row in part["model"]["revisions"]] == [None]


class TestCost:
    def test_asks_the_same_questions_for_twenty_parts(
        self,
        client,
        plugin,
        make_model,
        make_file,
        slice_of,
        sql_statements: StatementLog,
    ) -> None:
        for number in range(20):
            model = make_model(f"Part {number}")
            make_file(model, file_type=FileType.STL, filename=f"{number}.stl")
            slice_of(model)
        _ask(client, plugin, name="0.stl")
        with sql_statements.recording():
            _ask(client, plugin, name="0.stl")
        one = sql_statements.count

        with sql_statements.recording():
            parts = _ask(client, plugin, name=[f"{number}.stl" for number in range(20)])

        assert {part["match"] for part in parts} == {"matched"}
        assert sql_statements.count == one

    def test_looks_names_up_through_their_index(
        self, client, db_session, plugin, bracket
    ) -> None:
        emitted: list[tuple[str, object]] = []

        def before(_conn, _cursor, statement, parameters, _context, _many) -> None:
            if "original_filename IN" in statement:
                emitted.append((statement, parameters))

        engine = db_session.get_bind()
        event.listen(engine, "before_cursor_execute", before)
        try:
            _ask(client, plugin, name="bracket.stl")
        finally:
            event.remove(engine, "before_cursor_execute", before)

        [(statement, parameters)] = emitted
        steps = [
            row[3]
            for row in db_session.connection()
            .exec_driver_sql(f"EXPLAIN QUERY PLAN {statement}", parameters)
            .all()
        ]
        assert [step for step in steps if "ix_files_original_filename" in step]
        assert [step for step in steps if step.startswith("SCAN files")] == []
