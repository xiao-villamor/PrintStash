"""What the files of one Pending Import become: separate Models or one Multipart Model.

Grouping is the caller's choice and the default keeps what every earlier client got.
The set is a second write after the files are already in the library, so each test
asserts both sides: the Models always arrive, and the set only ever adds to them. A
retry or a second import of the same page extends the set it finds, since a copy per
attempt is what a user would have to clean up by hand.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.db.models import InboxItem, InboxItemState, MultipartModel
from app.modules.ingestion.inbox import grouping
from tests.factories import build_multipart_model
from tests.factories.content import ascii_stl, gcode, png, zip_bytes
from tests.integration.api.v1.inbox.conftest import (
    CANONICAL_URL,
    Library,
)

BASE = ascii_stl(triangles=1)
LID = ascii_stl(triangles=2)
HINGE = ascii_stl(triangles=3)


def _models(item: dict[str, Any]) -> dict[str, int]:
    return {row["original_filename"]: row["model_id"] for row in item["results"]}


@pytest.fixture
def sets(db_session: Session) -> Callable[[], int]:
    def count() -> int:
        db_session.expire_all()
        return len(db_session.exec(select(MultipartModel)).all())

    return count


def _profiles(*names: str, grouping: str = "multipart") -> dict[str, Any]:
    return {
        "grouping": grouping,
        "schema_version": 3,
        "profiles": {
            name: {"id": name, "name": name, "origin": "provider"} for name in names
        },
    }


class TestGroupedCapture:
    def test_makes_each_file_a_part_of_one_multipart_model(
        self, library: Library
    ) -> None:
        item = library.capture(
            {"box_base.stl": BASE, "box_lid.stl": LID},
            grouping="multipart",
            tags=["storage"],
        )

        models = _models(item)
        made = library.group(item["resulting_multipart_model_id"])
        assert (item["state"], item["completion"], item["grouping"]) == (
            "completed",
            "complete",
            "multipart",
        )
        assert (made["name"], made["tags"]) == ("Hinged Box", ["storage"])
        assert library.composition(made["id"]) == {
            "box base": [models["box_base.stl"]],
            "box lid": [models["box_lid.stl"]],
        }

    @pytest.mark.parametrize("payload", [{}, {"grouping": "separate"}])
    def test_leaves_the_models_separate_unless_asked(
        self, library: Library, sets, payload: dict[str, str]
    ) -> None:
        item = library.capture({"base.stl": BASE, "lid.stl": LID}, **payload)

        assert len(set(_models(item).values())) == 2
        assert (item["grouping"], item["resulting_multipart_model_id"], sets()) == (
            "separate",
            None,
            0,
        )

    def test_offers_print_profiles_as_choices_of_one_part(
        self, library: Library
    ) -> None:
        files = {
            "fast.gcode": gcode(marker="fast"),
            "strong.gcode": gcode(marker="strong"),
            "stand.stl": BASE,
        }

        item = library.capture(
            files,
            **_profiles("fast.gcode", "strong.gcode"),
        )

        models = _models(item)
        assert library.composition(item["resulting_multipart_model_id"]) == {
            "Hinged Box": [models["fast.gcode"], models["strong.gcode"]],
            "stand": [models["stand.stl"]],
        }

    def test_makes_each_print_profile_a_part_when_they_are_different_pieces(
        self, library: Library
    ) -> None:
        item = library.capture(
            {
                "Keycaps.gcode": gcode(marker="keycaps"),
                "Clicker base.gcode": gcode(marker="base"),
                "stand.stl": BASE,
            },
            **_profiles("Keycaps.gcode", "Clicker base.gcode", grouping="parts"),
        )

        models = _models(item)
        assert item["grouping"] == "parts"
        assert library.composition(item["resulting_multipart_model_id"]) == {
            "Keycaps": [models["Keycaps.gcode"]],
            "Clicker base": [models["Clicker base.gcode"]],
            "stand": [models["stand.stl"]],
        }

    def test_groups_the_models_of_an_archive(self, library: Library) -> None:
        item = library.capture(
            {"all.zip": zip_bytes({"parts/base.stl": BASE, "parts/lid.stl": LID})},
            grouping="multipart",
        )

        assert set(library.composition(item["resulting_multipart_model_id"])) == {
            "base",
            "lid",
        }

    def test_numbers_parts_whose_files_share_a_name(self, library: Library) -> None:
        item = library.capture(
            {"all.zip": zip_bytes({"left/Arm.stl": BASE, "right/arm.stl": LID})},
            grouping="multipart",
        )

        assert set(library.composition(item["resulting_multipart_model_id"])) == {
            "Arm",
            "arm (2)",
        }

    def test_does_not_group_a_single_model(self, library: Library, sets) -> None:
        item = library.capture(
            {"base.stl": BASE, "copy.stl": BASE}, grouping="multipart"
        )

        assert len(set(_models(item).values())) == 1
        assert (item["completion"], item["resulting_multipart_model_id"], sets()) == (
            "complete",
            None,
            0,
        )

    def test_shows_the_captured_photo_on_the_set(self, library: Library) -> None:
        item = library.capture(
            {"base.stl": BASE, "lid.stl": LID},
            grouping="multipart",
            photo=png(width=64, height=64),
        )

        made = library.group(item["resulting_multipart_model_id"])
        assert (item["completion"], made["cover_image_uploaded"]) == ("complete", True)

    def test_numbers_a_title_another_set_already_uses(
        self, library: Library, db_session: Session
    ) -> None:
        build_multipart_model(
            db_session, name="Hinged Box", slug="hinged-box", trashed=True
        )

        item = library.capture({"base.stl": BASE, "lid.stl": LID}, grouping="multipart")

        made = library.group(item["resulting_multipart_model_id"])
        assert made["name"] == "Hinged Box (2)"

    def test_an_editor_groups_into_their_own_collection(
        self,
        client: TestClient,
        make_user,
        headers_for,
        work_engine,
        no_egress,
        make_collection,
        grant_role,
    ) -> None:
        editor = make_user()
        shelf = make_collection("Shelf")
        grant_role(editor, shelf, "edit")
        library = Library(client, headers_for(editor), work_engine.drain)

        item = library.capture(
            {"base.stl": BASE, "lid.stl": LID},
            grouping="multipart",
            collection_id=shelf.id,
        )

        made = library.group(item["resulting_multipart_model_id"])
        assert made["collection_id"] == shelf.id


class TestExistingSet:
    def test_a_second_import_of_the_page_extends_its_set(
        self, library: Library, sets
    ) -> None:
        first = library.capture(
            {"base.stl": BASE, "lid.stl": LID}, grouping="multipart"
        )

        second = library.capture(
            {"base.stl": BASE, "hinge.stl": HINGE},
            grouping="multipart",
            request_key="second",
            import_again=True,
        )

        kept = first["resulting_multipart_model_id"]
        assert (second["resulting_multipart_model_id"], sets()) == (kept, 1)
        assert library.composition(kept) == {
            "base": [_models(first)["base.stl"]],
            "lid": [_models(first)["lid.stl"]],
            "hinge": [_models(second)["hinge.stl"]],
        }

    def test_a_new_profile_joins_the_choices_of_its_design(
        self, library: Library
    ) -> None:
        fast, strong, quiet = (gcode(marker=m) for m in ("fast", "strong", "quiet"))
        first = library.capture(
            {"fast.gcode": fast, "strong.gcode": strong},
            **_profiles("fast.gcode", "strong.gcode"),
        )
        second = library.capture(
            {"fast.gcode": fast, "quiet.gcode": quiet},
            request_key="second",
            import_again=True,
            **_profiles("fast.gcode", "quiet.gcode"),
        )

        assert library.composition(second["resulting_multipart_model_id"]) == {
            "Hinged Box": [
                _models(first)["fast.gcode"],
                _models(first)["strong.gcode"],
                _models(second)["quiet.gcode"],
            ]
        }

    @pytest.mark.parametrize(
        ("grouping", "added"),
        [("parts", "Lid"), ("multipart", "Hinged Box")],
        ids=["another-piece", "an-alternative-of-no-piece-in-particular"],
    )
    def test_a_new_profile_does_not_join_a_set_of_different_pieces(
        self, library: Library, grouping: str, added: str
    ) -> None:
        keycaps, base = gcode(marker="keycaps"), gcode(marker="base")
        first = library.capture(
            {"Keycaps.gcode": keycaps, "Base.gcode": base},
            **_profiles("Keycaps.gcode", "Base.gcode", grouping="parts"),
        )

        second = library.capture(
            {
                "Keycaps.gcode": keycaps,
                "Base.gcode": base,
                "Lid.gcode": gcode(marker="lid"),
            },
            request_key="second",
            import_again=True,
            **_profiles("Keycaps.gcode", "Base.gcode", "Lid.gcode", grouping=grouping),
        )

        assert library.composition(second["resulting_multipart_model_id"]) == {
            "Keycaps": [_models(first)["Keycaps.gcode"]],
            "Base": [_models(first)["Base.gcode"]],
            added: [_models(second)["Lid.gcode"]],
        }

    def test_a_piece_is_added_beside_the_alternatives_of_a_set(
        self, library: Library
    ) -> None:
        fast, strong = gcode(marker="fast"), gcode(marker="strong")
        first = library.capture(
            {"fast.gcode": fast, "strong.gcode": strong},
            **_profiles("fast.gcode", "strong.gcode"),
        )

        second = library.capture(
            {"fast.gcode": fast, "Lid.gcode": gcode(marker="lid")},
            request_key="second",
            import_again=True,
            **_profiles("fast.gcode", "Lid.gcode", grouping="parts"),
        )

        assert library.composition(second["resulting_multipart_model_id"]) == {
            "Hinged Box": [
                _models(first)["fast.gcode"],
                _models(first)["strong.gcode"],
            ],
            "Lid": [_models(second)["Lid.gcode"]],
        }

    @pytest.mark.parametrize("again", ["parts", "multipart"])
    def test_importing_the_same_pieces_again_leaves_the_set_as_it_is(
        self, library: Library, sets, again: str
    ) -> None:
        files = {
            "Keycaps.gcode": gcode(marker="keycaps"),
            "Base.gcode": gcode(marker="base"),
        }
        first = library.capture(files, **_profiles(*files, grouping="parts"))
        made = first["resulting_multipart_model_id"]
        before = library.group(made)

        second = library.capture(
            files,
            request_key="second",
            import_again=True,
            **_profiles(*files, grouping=again),
        )

        assert (second["resulting_multipart_model_id"], sets()) == (made, 1)
        assert library.group(made) == before

    def test_extending_makes_an_open_editor_reload(self, library: Library) -> None:
        first = library.capture(
            {"base.stl": BASE, "lid.stl": LID}, grouping="multipart"
        )
        path = f"/api/v1/multipart-models/{first['resulting_multipart_model_id']}"
        opened = library.client.get(path, headers=library.headers).headers["etag"]
        library.capture(
            {"base.stl": BASE, "hinge.stl": HINGE},
            grouping="multipart",
            request_key="second",
            import_again=True,
        )

        stale = library.client.patch(
            path,
            headers={**library.headers, "If-Match": opened},
            json={"name": "Old editor"},
        )

        assert stale.status_code == 412, stale.text

    def test_a_set_in_the_trash_is_not_reused(self, library: Library) -> None:
        first = library.capture(
            {"base.stl": BASE, "lid.stl": LID}, grouping="multipart"
        )
        path = f"/api/v1/multipart-models/{first['resulting_multipart_model_id']}"
        opened = library.client.get(path, headers=library.headers).headers["etag"]
        removed = library.client.delete(
            path, headers={**library.headers, "If-Match": opened}
        )
        assert removed.status_code in {200, 204}, removed.text

        second = library.capture(
            {"base.stl": BASE, "lid.stl": LID},
            grouping="multipart",
            request_key="second",
            import_again=True,
        )

        assert (
            second["resulting_multipart_model_id"]
            != first["resulting_multipart_model_id"]
        )


class TestGroupingFailure:
    @pytest.fixture
    def retried_after_an_outage(
        self, library: Library, monkeypatch: pytest.MonkeyPatch
    ) -> Callable[..., tuple[dict[str, Any], dict[str, Any]]]:
        """Capture while sets cannot be saved, then retry once they can."""

        def unavailable(*_args: Any, **_kwargs: Any) -> MultipartModel:
            raise RuntimeError("set_unavailable")

        def run(
            files: dict[str, bytes], **payload: Any
        ) -> tuple[dict[str, Any], dict[str, Any]]:
            with monkeypatch.context() as outage:
                outage.setattr(
                    grouping.multipart_models,
                    "create_composition_in_transaction",
                    unavailable,
                )
                partial = library.capture(files, **payload)
            retried = library.client.post(
                f"/api/v1/inbox/{partial['id']}/retry", headers=library.headers
            )
            assert retried.status_code == 200, retried.text
            library.drain()
            return partial, library.item(partial["id"])

        return run

    def test_a_retry_groups_the_models_a_failure_kept(
        self, library: Library, retried_after_an_outage, sets
    ) -> None:
        partial, item = retried_after_an_outage(
            {"base.stl": BASE, "lid.stl": LID}, grouping="multipart"
        )

        assert (
            partial["state"],
            partial["completion"],
            partial["error_code"],
            partial["retryable"],
        ) == ("completed", "partial", "pending_import_grouping_failed", True)
        assert len(set(_models(partial).values())) == 2
        assert (item["completion"], item["error_code"], sets()) == ("complete", None, 1)
        assert _models(item) == _models(partial)
        assert len(library.composition(item["resulting_multipart_model_id"])) == 2

    def test_a_retry_still_makes_each_profile_a_part(
        self, library: Library, retried_after_an_outage
    ) -> None:
        files = {
            "Keycaps.gcode": gcode(marker="keycaps"),
            "Base.gcode": gcode(marker="base"),
        }

        partial, item = retried_after_an_outage(
            files, **_profiles(*files, grouping="parts")
        )

        assert partial["resulting_multipart_model_id"] is None
        assert library.composition(item["resulting_multipart_model_id"]) == {
            "Keycaps": [_models(partial)["Keycaps.gcode"]],
            "Base": [_models(partial)["Base.gcode"]],
        }


class TestChoosingTheGrouping:
    def test_the_reviewer_changes_it_before_importing(self, library: Library) -> None:
        files = {"base.stl": BASE, "lid.stl": LID}
        item_id = library.start(files)["id"]
        library.upload(item_id, files)

        changed = library.client.patch(
            f"/api/v1/inbox/{item_id}",
            headers=library.headers,
            json={"grouping": "multipart"},
        )

        assert changed.json()["grouping"] == "multipart"
        assert library.accept(item_id)["resulting_multipart_model_id"] is not None

    def test_the_reviewer_says_the_profiles_are_pieces(self, library: Library) -> None:
        files = {
            "Keycaps.gcode": gcode(marker="keycaps"),
            "Base.gcode": gcode(marker="base"),
        }
        item_id = library.start(files, **_profiles(*files))["id"]
        library.upload(item_id, files)

        changed = library.client.patch(
            f"/api/v1/inbox/{item_id}",
            headers=library.headers,
            json={"grouping": "parts"},
        )

        assert changed.json()["grouping"] == "parts"
        made = library.accept(item_id)["resulting_multipart_model_id"]
        assert set(library.composition(made)) == {"Keycaps", "Base"}

    @pytest.mark.parametrize("latest", ["separate", "parts"])
    def test_resuming_an_upload_takes_the_latest_choice(
        self, library: Library, latest: str
    ) -> None:
        files = {"base.stl": BASE, "lid.stl": LID}
        first = library.start(files, grouping="multipart")

        resumed = library.start(files, grouping=latest)
        unchanged = library.start(files)

        assert resumed["id"] == unchanged["id"] == first["id"]
        assert (resumed["grouping"], unchanged["grouping"]) == (latest, latest)

    @pytest.mark.parametrize("choice", ["multipart", "parts"])
    def test_refuses_to_group_a_provider_collection(
        self, library: Library, db_session: Session, make_item, choice: str
    ) -> None:
        item_id = library.start({"base.stl": BASE})["id"]
        row = db_session.get(InboxItem, item_id)
        assert row is not None
        row.manifest_json = '{"kind": "collection", "members": []}'
        row.state = InboxItemState.REVIEW
        db_session.add(row)
        db_session.commit()

        refused = library.client.patch(
            f"/api/v1/inbox/{item_id}",
            headers=library.headers,
            json={"grouping": choice},
        )

        assert (refused.status_code, refused.json()["detail"]) == (
            422,
            "pending_import_grouping_unsupported",
        )

    def test_refuses_an_unknown_grouping(self, library: Library) -> None:
        item_id = library.start({"base.stl": BASE})["id"]

        refused = library.client.patch(
            f"/api/v1/inbox/{item_id}",
            headers=library.headers,
            json={"grouping": "everything"},
        )

        assert refused.status_code == 422


class TestReportingProgress:
    def test_counts_the_files_already_added_while_the_import_runs(
        self, library: Library, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        item_id = library.start({"base.stl": BASE, "lid.stl": LID, "broken.zip": b""})[
            "id"
        ]
        library.upload(
            item_id, {"base.stl": BASE, "lid.stl": LID, "broken.zip": b"not a ZIP"}
        )
        seen: list[dict[str, Any]] = []

        def read_status(_flow: object) -> None:
            seen.append(
                library.client.get(
                    f"/api/v1/inbox/{item_id}/capture-status", headers=library.headers
                ).json()
            )

        monkeypatch.setattr(grouping, "group_imported", read_status)

        library.accept(item_id)

        assert [(row["state"], row["imported_files"]) for row in seen] == [
            ("importing", 2)
        ]


class TestReportingTheSet:
    def test_the_importer_learns_which_set_to_open(self, library: Library) -> None:
        item = library.capture({"base.stl": BASE, "lid.stl": LID}, grouping="multipart")
        made = item["resulting_multipart_model_id"]

        status = library.client.get(
            f"/api/v1/inbox/{item['id']}/capture-status", headers=library.headers
        ).json()
        history = library.client.get(
            "/api/v1/inbox/capture-source-status",
            headers=library.headers,
            params={"source_url": CANONICAL_URL},
        ).json()

        assert status["resulting_multipart_model_id"] == made
        assert [row["resulting_multipart_model_id"] for row in history] == [made]
        assert history[0]["updated_at"].endswith("Z")

    def test_the_receipt_says_where_the_models_went(self, library: Library) -> None:
        files = {"base.stl": BASE, "lid.stl": LID}
        item = library.start(files, on_ready="import")
        library.upload(item["id"], files)
        library.drain()
        expected = {"collection_name": "Hinged Box", "imported_models": 2}

        status = library.client.get(
            f"/api/v1/inbox/{item['id']}/capture-status", headers=library.headers
        ).json()
        [previous] = library.client.get(
            "/api/v1/inbox/capture-source-status",
            headers=library.headers,
            params={"source_url": CANONICAL_URL},
        ).json()

        assert {key: status[key] for key in expected} == expected
        assert {key: previous[key] for key in expected} == expected

    def test_upload_recovery_does_not_disclose_the_set(self, library: Library) -> None:
        item = library.capture({"base.stl": BASE, "lid.stl": LID}, grouping="multipart")

        recovery = library.client.get(
            f"/api/v1/inbox/{item['id']}/capture-upload", headers=library.headers
        ).json()

        assert recovery["item"]["resulting_multipart_model_id"] is None

    def test_the_server_advertises_grouping(self, library: Library) -> None:
        capabilities = library.client.get(
            "/api/v1/inbox/capture-capabilities", headers=library.headers
        ).json()

        assert capabilities["grouping"] is True
