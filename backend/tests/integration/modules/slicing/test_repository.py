"""Private history follows the raw slice order across ties and hidden rows."""

import json
from datetime import timedelta

import pytest

from app.core.errors import ErrorKind, OperationError
from app.core.time import utcnow
from app.modules.slicing import service
from tests._statements import StatementLog
from tests.factories.slicing import slice_plan


@pytest.fixture
def history(make_user, make_model, make_file):
    owner = make_user(superuser=True)
    model = make_model()
    source = make_file(model, filename="cube.stl", size_bytes=684)
    return owner, model, source


class TestHistory:
    def test_identifies_the_selected_plate_in_a_sparse_project(
        self, db_session, history, make_slice_request
    ):
        owner, model, source = history
        data = slice_plan(
            model.id, source.design_version_id, source.id, source.sha256
        ).model_dump(mode="json")
        config = data["configuration"]
        config["plate_number"] = 12
        config["other_plates"] = [
            {
                "number": 3,
                "objects": config["objects"],
                "settings": {**config["settings"], "wall_loops": 7},
            },
        ]
        make_slice_request(owner, source, plan_json=json.dumps(data))

        page = service.list_for_model(db_session, owner, model.id)

        (entry,) = page.items
        assert (entry.plate_number, entry.plate_count) == (12, 2)
        assert entry.settings.model_dump(mode="json") == config["settings"]

    def test_reopens_a_legacy_snapshot_as_one_plate(
        self, db_session, history, make_slice_request
    ):
        owner, model, source = history
        data = slice_plan(
            model.id, source.design_version_id, source.id, source.sha256
        ).model_dump(mode="json")
        data["configuration"].pop("plate_number", None)
        data["configuration"].pop("other_plates", None)
        old = make_slice_request(owner, source, plan_json=json.dumps(data))

        state = service.get(db_session, owner, old.id)
        page = service.list_for_model(db_session, owner, model.id)

        assert state.plan.configuration.plate_number == 1
        assert state.plan.configuration.other_plates == ()
        (entry,) = page.items
        assert (entry.plate_number, entry.plate_count) == (1, 1)

    def test_breaks_creation_ties_across_pages(
        self, db_session, history, make_slice_request
    ):
        owner, model, source = history
        stamp = utcnow()
        low, high, middle = [
            make_slice_request(owner, source, id=key * 32, created_at=stamp)
            for key in ("1", "3", "2")
        ]

        first = service.list_for_model(db_session, owner, model.id, limit=2)
        make_slice_request(owner, source, created_at=stamp + timedelta(seconds=1))
        second = service.list_for_model(
            db_session, owner, model.id, limit=2, before=first.next_cursor
        )

        assert [item.id for item in first.items] == [high.id, middle.id]
        assert first.next_cursor == middle.id
        assert [item.id for item in second.items] == [low.id]
        assert second.next_cursor is None

    def test_advances_past_an_invisible_page(
        self, db_session, history, make_file, make_slice_request
    ):
        owner, model, source = history
        visible = make_slice_request(owner, source)
        changed = make_file(model, filename="changed.stl", size_bytes=134)
        hidden = make_slice_request(owner, changed)
        changed.sha256 = "f" * 64
        db_session.commit()

        first = service.list_for_model(db_session, owner, model.id, limit=1)
        second = service.list_for_model(
            db_session, owner, model.id, limit=1, before=first.next_cursor
        )

        assert not first.items
        assert first.next_cursor == hidden.id
        assert [item.id for item in second.items] == [visible.id]
        assert second.next_cursor is None

    @pytest.mark.parametrize("foreign", ["owner", "model"])
    def test_rejects_out_of_scope_cursors(
        self,
        db_session,
        history,
        make_user,
        make_model,
        make_file,
        make_slice_request,
        foreign,
    ):
        owner, model, source = history
        actor = make_user(superuser=True) if foreign == "owner" else owner
        if foreign == "model":
            source = make_file(make_model(), filename="other.stl", size_bytes=684)
        cursor = make_slice_request(actor, source).id

        with pytest.raises(OperationError, match="slicing_not_found") as exc:
            service.list_for_model(db_session, owner, model.id, before=cursor)

        assert exc.value.kind == ErrorKind.NOT_FOUND

    def test_bounds_the_queries_for_a_continuation(
        self, db_session, history, make_slice_request
    ):
        owner, model, source = history
        stamp = utcnow()
        cursor = make_slice_request(owner, source, created_at=stamp).id
        pages = []
        for count, limit in ((2, 2), (20, 2), (20, 20)):
            for _ in range(count):
                make_slice_request(
                    owner, source, created_at=stamp - timedelta(seconds=1)
                )
            model_id = model.id
            with StatementLog().recording() as log:
                page = service.list_for_model(
                    db_session, owner, model_id, limit=limit, before=cursor
                )
            assert len(page.items) == limit
            assert (page.next_cursor is not None) == (count == 20)
            pages.append((log.count, log.max_bound_parameters))
        assert pages[0] == pages[1] == pages[2]
